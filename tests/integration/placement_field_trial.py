"""Hosted disposable trial only. Four Go Nodes with real mTLS and signed OIDC tokens."""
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

from inv.app import create_app
from inv.model_retry import ModelRetryStore
from inv.observation import NodeObservation
from inv.workspace_api import WorkspaceAPI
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
    return a


@pytest.mark.parametrize("size", [2, 50])
def test_reserve_and_cancel(business, first, tmp_path, request, monkeypatch, size):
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
    a = four_replica_fixture(first, tmp_path, cohort, business)
    for member in cohort[1:]:
        a.runtime.destinations[member.e.node] = member.runtime
    app = create_app(a.e.db, a.jwt.auth, workspace=WorkspaceAPI(a.e.db, a.working, a.runtime),
                     model_retry=ModelRetryStore(a.e.db, a.verifier))
    live = LiveServer(app)
    live.start()
    request.addfinalizer(live.stop)
    client = connector(a, live, tmp_path)
    for target in cohort:
        NodeObservation(a.e.db, a.client).poll_resources(target.node)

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
    start = load.now()
    raw, residue = load.wave(client, probe, m, size, tmp_path / "wave", threading.Event(),
                             client.expires_at, start.isoformat(), time.monotonic_ns())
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
    assert not raw["interruptions"], ([r["error"] for r in raw["requests"]], raw["interruptions"])
    nodes = {f"worker{i}": load.node_hash(node) for i, node in enumerate(inventory, 1)}
    assert before == load.usage(client, inventory)
    assert all(before[k] == v for k, v in raw["workers"].items())
    measured = verifier.placement(dict(raw, workers=before), (load.now() - start) // timedelta(microseconds=1),
                                  nodes, start)
    assert measured["requestP95Ms"] <= 2000
    assert measured["concurrency"] == size
    assert measured["determinismMismatchCount"] == measured["reservationOverflowCount"] == 0
    probe.idle()
    print("verified", size, "P95 ms", measured["requestP95Ms"], "overflow", measured["reservationOverflowCount"], "residue", len(residue))
