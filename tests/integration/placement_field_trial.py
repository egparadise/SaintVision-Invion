"""Disposable signed four-node correctness test. Record latency, warn above 2 s.
Only the physical five-node AC-11 gate decides field latency. This test never
exports field evidence and never changes the driver's interruption record.
"""
import base64
import os
import subprocess
import sys

import psycopg
from model_import_trial import business, prepare  # noqa: F401
from copy import copy
from datetime import timedelta
import json
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from inv.observation import NodeObservation
from tools import placement_load as load
from tools import ac11_field_input as verifier
from tools.five_node_http_adapter import APPROVAL_SCHEMA
from test_five_node_http_adapter_live import LiveServer, SOURCE
import test_model_node as model
from test_model_node import (first, remote, storage, node_runtime, inputs, model_extra,
                             approval, model_node)  # noqa: F401
from test_placement_load import setup

pytestmark = pytest.mark.postgres


def connector(a, live, tmp_path):
    key = Ed25519PrivateKey.generate()
    payload = dict(dataClass="synthetic", sourceSha=SOURCE, projectId=a.e.project,
                   tenantId=a.e.tenant, approvedBy="trial", allowedBaseUrls=[live.origin],
                   approvedAt=(load.now() - timedelta(minutes=1)).isoformat(),
                   expiresAt=(load.now() + timedelta(minutes=5)).isoformat())
    path, pub = tmp_path / "http.json", tmp_path / "http.pub"
    path.write_text(json.dumps(dict(schemaVersion=APPROVAL_SCHEMA, payload=payload, signature=base64.b64encode(
        key.sign(load.plan._canonical(payload))).decode())))
    pub.write_bytes(key.public_key().public_bytes_raw())
    return load.ApprovedHttpAdapter(base_url=live.origin, project_id=a.e.project, tenant_id=a.e.tenant,
                                    source_sha=SOURCE, approval_path=path, approval_public_key=pub,
                                    token_provider=lambda: a.jwt.token("importer"))


def four_replica_fixture(first, tmp_path, cohort, business):
    """Provision isolated offers, then run the operator CLI against signed Go replicas."""
    a = first
    with psycopg.connect(a.e.owner) as conn:
        for worker in cohort:
            conn.execute(
                """UPDATE inv.resources SET capacity = CASE kind WHEN 'cpu' THEN 1600 ELSE 2147483648 END,
                   offered = CASE kind WHEN 'cpu' THEN 1600 ELSE 2147483648 END
                   WHERE tenant_id=%s AND node_id=%s AND kind IN ('cpu','memory')""",
                (a.e.tenant, worker.e.node),
            )
    config = prepare(a, cohort, tmp_path)
    command = [sys.executable, "tools/register_model_replicas.py", "--config", str(config),
               "--project", a.e.project, "--model", a.body["modelId"], "--version", a.body["version"],
               "--key", "trial-registration"]

    def invoke(*options):
        for member in cohort:
            NodeObservation(a.e.db, a.client).poll(member.node)
        reply = subprocess.run(
            [*command, *options], input=a.jwt.token("importer") + "\n", capture_output=True, text=True,
            env=dict(os.environ, INV_BUSINESS_DSN=business, INV_RUNTIME_DSN=a.e.runtime,
                     INV_RECOVERY_EPOCH=a.e.epoch),
        )
        if reply.returncode:
            pytest.fail("Replica registration or read-only check failed")
        return json.loads(reply.stdout)

    receipt = invoke()
    assert receipt["verified"] is True and receipt["nodeIds"] == sorted(w.e.node for w in cohort)
    assert receipt["modelId"] == a.body["modelId"] and receipt["version"] == "1.0.0"
    assert invoke("--check") == receipt
    assert a.e.runs.get(a.e.tenant, receipt["sourceRunId"])["state"] == "succeeded"
    print("Registration and read-only check verified four signed replicas")
    return config


def production_app(a, cohort, config, tmp_path, monkeypatch):
    """Build the product's actual verifier from operator settings, including four mTLS destinations."""
    from dataclasses import asdict
    from cryptography.hazmat.primitives import serialization
    from inv.app import create_configured_app

    settings = json.loads(config.read_text())
    def destination(worker):
        signing = worker.path / "trial-queue-key.pem"
        signing.write_bytes(worker.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        signing.chmod(0o600)
        profile = asdict(worker.profile)
        for field in ("images", "executables"):
            profile[field] = sorted(profile[field])
        return dict(workingRoot=str(tmp_path / "working"), nodeId=worker.e.node,
                    resources=worker.runtime.resources, profile=profile,
                    signingKeyFile=str(signing), policyVersion=worker.runtime.policy_version,
                    tls=settings["workspace"]["tls"])

    workspace = destination(a)
    workspace["destinations"] = [destination(worker) for worker in cohort[1:]]
    settings["workspace"] = workspace
    config.write_text(json.dumps(settings))
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    monkeypatch.setenv("INV_RUNTIME_DSN", a.e.runtime)
    monkeypatch.setenv("INV_RECOVERY_EPOCH", str(a.e.epoch))
    return create_configured_app()


def wait_for_room(observe, size, limit=60, clock=time.monotonic, sleep=time.sleep):
    """Return once a round that ended within the limit shows room for the wave.

    A round that ends at or after the limit fails even when it shows enough room,
    and no round starts once the limit has passed.
    """
    deadline, room = clock() + limit, None
    while clock() < deadline:
        room = observe()
        if clock() >= deadline:
            break
        if sum(room) >= size:
            return
        sleep(1)
    pytest.fail(f"No room for {size} reservations was measured within {limit} s: last room {room}")


def observe_room(a, cohort, size):
    """Measure how many requests of the wave fit on each Node now.

    All four Nodes measure the same runner. A busy moment leaves less than they
    offer, and the product then refuses what does not fit. This runs before the
    first request. It repeats no request and changes no measured value.
    """
    for target in cohort:
        NodeObservation(a.e.db, a.client).poll_resources(target.node)
    with psycopg.connect(a.e.owner) as conn:
        rows = conn.execute(
            """SELECT (s.snapshot->>'cpuCapacityMillis')::bigint - (s.snapshot->>'cpuBusyMillis')::bigint,
                      (s.snapshot->>'memoryAvailableBytes')::bigint, c.offered, m.offered
               FROM inv.node_resource_snapshots s
               JOIN inv.resources c ON c.tenant_id=s.tenant_id AND c.node_id=s.node_id AND c.kind='cpu'
               JOIN inv.resources m ON m.tenant_id=s.tenant_id AND m.node_id=s.node_id AND m.kind='memory'
               WHERE s.tenant_id=%s AND s.node_id=ANY(%s) ORDER BY s.node_id""",
            (a.e.tenant, [target.e.node for target in cohort])).fetchall()
    assert len(rows) == len(cohort)
    room = [int(min(min(cpu, cpu_offer) // load.RESOURCES["cpuMillis"],
                    min(memory, memory_offer) // load.RESOURCES["memoryBytes"]))
            for cpu, memory, cpu_offer, memory_offer in rows]
    print("measured free CPU millis", [int(r[0]) for r in rows], "room by worker", room,
          "needed", size, flush=True)
    return room


@pytest.mark.parametrize("took,rooms,rounds,passes", [
    (1, [[11, 11, 11, 7], [16, 16, 16, 16]], 2, True),
    (61, [[16, 16, 16, 16]], 1, False),
    (60, [[16, 16, 16, 16]], 1, False),
    (1, [[11, 11, 11, 7]], 30, False),
    (59, [[11, 11, 11, 7], [16, 16, 16, 16]], 1, False),
], ids=["room-in-time", "room-too-late", "room-at-limit", "never-room", "limit-passed-while-waiting"])
def test_wait_for_room_keeps_its_limit(took, rooms, rounds, passes):
    now, seen = [0], []

    def observe():
        now[0] += took
        seen.append(rooms[min(len(seen), len(rooms) - 1)])
        return seen[-1]

    def wait():
        wait_for_room(observe, 50, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))

    if passes:
        wait()
    else:
        with pytest.raises(pytest.fail.Exception, match="within 60 s"):
            wait()
    assert len(seen) == rounds


def trace_reservations(monkeypatch, cohort):
    """Measure real calls. No synthetic proof, transaction, or reply is substituted."""
    from collections import Counter, defaultdict
    from functools import wraps
    from inv import model_replica
    from inv.model_runs import ModelRuns
    from inv.node_transport import NodeTLSClient

    stages = defaultdict(list)
    verified, reads = Counter(), Counter()
    labels = {w.e.node: i for i, w in enumerate(cohort, 1)}
    verify = model_replica.verify_sample
    sample = NodeTLSClient.storage_sample

    def counted(client, channel, challenge):
        tick = time.monotonic_ns()
        reply = sample(client, channel, challenge)
        stages["signed_read"].append(time.monotonic_ns() - tick)
        reads[labels[channel.node_id]] += 1
        return reply

    def observed(challenge, *args, **kwargs):
        result = verify(challenge, *args, **kwargs)
        if result.sample_healthy and result.sampled == result.examined == 1:
            verified[labels[challenge.channel.node_id]] += 1
        return result

    monkeypatch.setattr(NodeTLSClient, "storage_sample", counted)
    monkeypatch.setattr(model_replica, "verify_sample", observed)

    def timed(name, call):
        @wraps(call)
        def wrapped(*args, **kwargs):
            tick = time.monotonic_ns()
            try:
                return call(*args, **kwargs)
            finally:
                stages[name].append(time.monotonic_ns() - tick)
        return wrapped

    for name in ("_preflight", "_read", "_commit"):
        monkeypatch.setattr(ModelRuns, name, timed(name, getattr(ModelRuns, name)))

    def report():
        for name, samples in sorted(stages.items()):
            values = sorted(samples)
            print("phase ms", name, "calls", len(values), "P95",
                  values[(95*len(values)-1)//100]/1e6, "total", round(sum(values)/1e6, 3))
        print("signed reads by worker", sorted(reads.items()), "healthy verified", sorted(verified.items()))
        assert set(verified) == set(labels.values()) and verified == reads
    return report


@pytest.mark.parametrize("size", [2, 50])
def test_signed_reservation_integrity_report_latency(business, first, tmp_path, request, monkeypatch, size):
    import inv.app as server

    original = server.problem
    diagnostics = []

    def observed(error, trace_id=None):
        # Keep only source locations and product error classes, never the body or IDs.
        stack = [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)
                 if Path(f.filename).parent.name == "inv"]
        diagnostics.append((error.status, error.code, stack[-4:]))
        return original(error, trace_id)

    monkeypatch.setattr(server, "problem", observed)
    cohort = [first]
    for slot in (2, 3, 4):
        parent = copy(first)
        parent.path = first.path / f"other-{slot}"
        parent.path.mkdir(mode=0o700)
        extra = model.model_extra.__wrapped__(parent, SimpleNamespace(param=True))
        cohort.append(next(extra))
        request.addfinalizer(extra.close)
    a = first
    setup_start = time.monotonic()
    config = four_replica_fixture(first, tmp_path, cohort, business)
    print("setup and registration ms", round((time.monotonic()-setup_start)*1000, 3))
    app = production_app(a, cohort, config, tmp_path, monkeypatch)
    live = LiveServer(app)
    live.start()
    request.addfinalizer(live.stop)
    client = connector(a, live, tmp_path)
    wait_for_room(lambda: observe_room(a, cohort, size), size)

    class TrialProbe(load.FieldProbe):
        def __init__(self):
            self.tenant, self.project, self.dsn = a.e.tenant, a.e.project, a.e.owner
            self.workers = [n.e.node for n in cohort]
            self.backup = {"disposable": True}

        def health(self):
            assert all(node.daemon.poll() is None for node in cohort)

        def idle(self):
            with self.reader() as conn:
                assert not conn.execute(
                    "SELECT 1 FROM inv.resource_leases WHERE tenant_id=%s AND released_at IS NULL",
                    (self.tenant,)).fetchone()

    probe = TrialProbe()
    m = setup()
    m["sourceSha"] = SOURCE
    m["rungs"] = [size]
    workload = dict(a.workload, resources=dict(load.RESOURCES, minVramBytes=0))
    workload.pop("targetNodeId", None)
    m["placement"].update(tenantId=a.e.tenant, projectId=a.e.project,
                          model=dict(modelId=a.body["modelId"], modelVersion=a.body["version"],
                                     workload=workload))
    inventory = [target.e.node for target in cohort]
    before = load.usage(client, inventory)
    report = trace_reservations(monkeypatch, cohort)
    start = load.now()
    raw, residue = load.wave(client, probe, m, size, tmp_path / "wave", threading.Event(),
                             client.expires_at, start.isoformat(), time.monotonic_ns())
    end = load.now()
    print("server classes", diagnostics, "client classes", [r["error"] for r in raw["requests"]],
          "stops", raw["interruptions"], "residue", residue)
    from collections import Counter
    durations = sorted(r["endUs"] - r["startUs"] for r in raw["requests"] if r["startUs"] is not None)
    print("reservation observations", size, Counter(r["status"] for r in raw["requests"]),
          "all-request P95 us", durations[(95 * size - 1) // 100] if len(durations) == size else None,
          "distribution", Counter(r["decision"] for r in raw["requests"]), flush=True)
    # Keep every unsuccessful request visible even if cleanup subsequently
    # recovered a committed response. No replay or new reservation is allowed.
    keys = load.request_keys(m, "wave", size)
    with probe.reader() as conn:
        ledger = conn.execute(
            """SELECT i.key, r.run_id, r.state, count(l.lease_id) AS leases,
                      count(l.lease_id) FILTER (WHERE l.released_at IS NULL) AS held
               FROM inv.idempotency i
               LEFT JOIN inv.runs r ON r.tenant_id=i.tenant_id AND r.project_id=i.project_id
                 AND r.run_id=i.response->'run'->>'runId'
               LEFT JOIN inv.resource_leases l ON l.tenant_id=r.tenant_id AND l.run_id=r.run_id
               WHERE i.tenant_id=%s AND i.project_id=%s AND i.operation='model.run.prepare'
                 AND i.key=ANY(%s) AND i.response IS NOT NULL
               GROUP BY i.key, r.run_id, r.state""",
            (probe.tenant, probe.project, keys),
        ).fetchall()
        outstanding = conn.execute(
            """SELECT count(*) AS held FROM inv.resource_leases
               WHERE tenant_id=%s AND released_at IS NULL""", (probe.tenant,)
        ).fetchone()["held"]
    saved = {item["key"]: item for item in ledger}
    missing = [i for i, key in enumerate(keys) if key not in saved]
    restored = [i for i, key in enumerate(keys)
                if key in saved and raw["requests"][i]["status"] != "success"]
    cancelled = sum(item["state"] == "cancelled" and item["leases"] > 0 and not item["held"]
                    for item in ledger)
    distinct = len({item["run_id"] for item in ledger if item["run_id"]})
    print("server ledger", len(saved), "distinct runs", distinct, "cancelled and released", cancelled,
          "held leases", outstanding, "no saved response indices", missing,
          "recovered response indices", restored, "unconfirmed", len(residue), flush=True)
    assert len(saved) == distinct == size
    assert not outstanding and cancelled == size and not missing and not restored
    assert not residue, residue
    report()
    assert len(durations) == size and all(r["status"] == "success" for r in raw["requests"])
    p95 = durations[(95 * size - 1) // 100] / 1000
    print("wave including cleanup ms", (end-start)//timedelta(microseconds=1)/1000)
    if p95 > 2000:
        # The existing driver retains this stop in measurements.json. Only
        # this disposable test may continue its independent correctness checks.
        assert [event["reason"] for event in raw["interruptions"]] == ["P95 exceeded"]
        print(f"::warning::Disposable P95 {p95} ms exceeds 2000 ms. Physical gate would fail.")
    else:
        assert not raw["interruptions"]
    nodes = {f"worker{i}": load.node_hash(node) for i, node in enumerate(inventory, 1)}
    assert before == load.usage(client, inventory)
    assert all(before[k] == v for k, v in raw["workers"].items())
    measured = verifier.placement(dict(raw, workers=before, interruptions=[]), (end - start) // timedelta(microseconds=1),
                                  nodes, start)
    assert measured["requestP95Ms"] == p95
    assert measured["concurrency"] == size
    assert measured["determinismMismatchCount"] == measured["reservationOverflowCount"] == 0
    probe.idle()
    print("verified", size, "P95 ms", measured["requestP95Ms"], "overflow", measured["reservationOverflowCount"], "residue", len(residue))
