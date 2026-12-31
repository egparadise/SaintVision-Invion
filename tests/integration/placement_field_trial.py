"""Hosted disposable trial only. Four Go Nodes with real mTLS and signed OIDC tokens."""
import base64
import hashlib
from uuid import uuid4

import psycopg
from inv.ids import new_id
from inv.leases import Allocation
from inv.model_commit import ModelManifestStore
from inv.model_manifest import ConfiguredModelVerifier, RootBinding
from saintvision.storage.readroot import ReadRoot
from model_support import model_body
from test_model_runtime import actors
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


@pytest.fixture
def requester(first, monkeypatch):
    original = model.register_owner

    def register(*args):
        return original(*args, subject=first.jwt.subject("load-owner"))

    monkeypatch.setattr(model, "register_owner", register)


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
                                    token_provider=lambda: a.jwt.token("load-owner"))


def four_replica_fixture(first, tmp_path, cohort):
    """Same isolated model-import fixture as test_model_node, with four distinct verified roots."""
    a = first
    a.root = tmp_path / "model-source"
    a.root.mkdir(mode=0o700)
    weights = b"[2,1]"
    (a.root / "data.bin").write_bytes(weights)
    a.contribution = new_id("stc")
    a.principal, a.user = model.register_owner(a.e, a.contribution, a.root)
    with psycopg.connect(a.e.owner) as c:
        location = c.execute(
            "UPDATE public.data_locations SET byte_size=%s,checksum_sha256=%s WHERE contribution_id=%s RETURNING location_id",
            (len(weights), hashlib.sha256(weights).hexdigest(), a.contribution),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO inv.project_resource_limits(tenant_id,project_id,cpu_millis,memory_bytes) VALUES(%s,%s,5000,6710886400)",
            (a.e.tenant, a.e.project),
        )
        # Bootstrap the disposable inventory before starting the HTTP server.
        # No reservation, observation, run or approval is inserted by the driver.
        for n in cohort:
            c.execute(
                """UPDATE inv.resources SET capacity = CASE kind WHEN 'cpu' THEN 1600 ELSE 2147483648 END,
                   offered = CASE kind WHEN 'cpu' THEN 1600 ELSE 2147483648 END
                   WHERE tenant_id=%s AND node_id=%s AND kind IN ('cpu','memory')""",
                (a.e.tenant, n.e.node),
            )
    a.body = model_body(a.e.node, [location], [weights])
    a.body["format"] = "json-linear-v1"
    roots = [RootBinding(a.e.node, a.contribution, 1, ReadRoot(a.root))]
    import_allocations = [Allocation(a.e.resource, 1)]
    for slot, b in enumerate(cohort[1:], 2):
        second_root = b.path / "model-source"
        second_root.mkdir(mode=0o700)
        (second_root / "data.bin").write_bytes(weights)
        contribution, location = new_id("stc"), new_id("dtl")
        with psycopg.connect(a.e.owner) as c:
            c.execute(
                "INSERT INTO public.nodes(node_id,tenant_id,hostname,os_type,os_version,agent_version,status,enrolled_at,heartbeat_sequence,version) VALUES(%s,%s,%s,'linux','test','test','active',now(),0,1)",
                (b.e.node, a.e.tenant, f"worker-{slot}"),
            )
            c.execute(
                "INSERT INTO public.storage_contributions(contribution_id,tenant_id,node_id,declared_path,normalized_path,mode,status,registered_by_user_id) VALUES(%s,%s,%s,%s,%s,'read_only','active',%s)",
                (contribution, a.e.tenant, b.e.node, str(second_root), str(second_root), a.user),
            )
            c.execute(
                "INSERT INTO public.data_locations(location_id,tenant_id,contribution_id,uri,kind,relative_path,byte_size,checksum_sha256) VALUES(%s,%s,%s,%s,'dataset','data.bin',%s,%s)",
                (
                    location,
                    a.e.tenant,
                    contribution,
                    f"file:worker-{slot}/data.bin",
                    len(weights),
                    hashlib.sha256(weights).hexdigest(),
                ),
            )
        roots.append(RootBinding(b.e.node, contribution, 1, ReadRoot(second_root)))
        a.body["replicas"].append(
            {
                "shardIndex": 0,
                "locationId": location,
                "locationVersion": 1,
                "nodeId": b.e.node,
                "state": "verified",
            }
        )
        import_allocations.append(Allocation(b.e.resource, 1))
        NodeObservation(a.e.db, a.client).poll(b.node)
    a.verifier = ConfiguredModelVerifier(roots)
    NodeObservation(a.e.db, a.client).poll(a.node)
    # Import worker fixture owns this logical lease; it has no Node process claim.
    imported = a.e.runs.create(a.e.tenant, a.e.project)
    for state in ("validated", "planned"):
        imported = a.e.runs.transition(
            a.e.tenant, imported["runId"], state, expected_version=imported["version"]
        )
    import_leases = a.e.leases.reserve(
        a.e.tenant,
        a.e.project,
        imported["runId"],
        sorted(import_allocations),
        key="import",
        ttl_seconds=300,
    )
    proofs = {lease["leaseId"]: lease["fencingToken"] for lease in import_leases}
    for state in ("scheduled", "running"):
        imported = a.e.runs.transition(
            a.e.tenant,
            imported["runId"],
            state,
            expected_version=imported["version"],
            proofs=proofs,
        )
    ModelManifestStore(a.e.db, a.verifier).commit(
        a.principal, a.e.project, imported["runId"], a.body, proofs, key="model-import"
    )
    for lease in import_leases:
        a.e.leases.release(
            a.e.tenant,
            lease["leaseId"],
            lease["fencingToken"],
            authenticated_node_id=(
                next(n.e.node for n in cohort if n.e.resource == lease["resourceId"])
            ),
            stop_receipt=str(uuid4()),
        )
    a.workload["command"] = [
        "/usr/local/bin/python3",
        "-B",
        "-c",
        "import json,pathlib; w=json.loads(pathlib.Path('model/0000.bin').read_text()); result=w[0]*3+w[1]; pathlib.Path('outputs').mkdir(); pathlib.Path('outputs/prediction.json').write_text(json.dumps({'prediction':result})); print(result)",
    ]
    actors(a, a)
    return a


@pytest.mark.parametrize("size", [2, 50])
def test_reserve_and_cancel(requester, first, tmp_path, request, monkeypatch, size):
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
    a = four_replica_fixture(first, tmp_path, cohort)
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
    instrument(a, monkeypatch, request, diagnostics)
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
    assert not residue, residue
    assert not raw["interruptions"], ([r["error"] for r in raw["requests"]], raw["interruptions"])
    nodes = {f"worker{i}": load.node_hash(node) for i, node in enumerate(inventory, 1)}
    assert before == load.usage(client, inventory)
    assert all(before[k] == v for k, v in raw["workers"].items())
    measured = verifier.placement(dict(raw, workers=before), (load.now() - start) // timedelta(microseconds=1),
                                  nodes, start)
    assert measured["concurrency"] == size
    assert measured["determinismMismatchCount"] == measured["reservationOverflowCount"] == 0
    probe.idle()

def instrument(a, monkeypatch, request, diagnostics):
    from inv.capacity import project_capacity
    from inv.model_runs import ModelRuns, ResourceObservations
    from inv.model_runtime import ModelRuntimeStore
    from inv.placement import PlacementStore
    from inv.approvals import ApprovalStore
    import inv.db as database
    import inspect
    from functools import wraps
    from collections import defaultdict, Counter
    costs = defaultdict(list)

    def record(cls, name):
        original_fn = getattr(cls, name)
        @wraps(original_fn)
        def wrapper(*args, **kwargs):
            then = time.perf_counter()
            try:
                result = original_fn(*args, **kwargs)
                return result
            finally:
                costs[getattr(cls,'__name__','db')+'.'+name].append((time.perf_counter()-then)*1000)
        @wraps(original_fn)
        async def waiting(*args, **kwargs):
            then = time.perf_counter()
            try:
                return await original_fn(*args, **kwargs)
            finally:
                costs[getattr(cls,'__name__','db')+'.'+name].append((time.perf_counter()-then)*1000)
        monkeypatch.setattr(cls, name, waiting if inspect.iscoroutinefunction(original_fn) else wrapper)
    with a.e.db.transaction(a.e.tenant) as conn:
        cap = project_capacity(conn, a.e.project, a.e.db.recovery_epoch)
        spare = [n["spare"] for n in cap["nodes"]]
        print("MEASURED", spare, "slots", sum(min(n["cpuMillis"]//100,n["memoryBytes"]//134217728) for n in spare))
    for cls,name in [(database.psycopg,"connect"),(ModelRuns,"_preflight"),(ModelRuns,"_commit"),
                     (ResourceObservations,"measure"),(ResourceObservations,"_probe"),
                     (ModelRuns,"_admit"),(ModelRuns,"prepare"),(PlacementStore,"reserve"),
                     (ModelRuntimeStore,"prepare"),(ApprovalStore,"request")]:
        record(cls,name)
    metrics = []
    a.e.db.placement_metric_sink = metrics.append
    def report():
        for row in metrics:
            costs[row["mode"]].append(row.get("lockHoldMs", row.get("waitMs", 0)))
        for name, values in costs.items():
            vals = sorted(values)
            print("PHASE",name,len(vals),"mean,p50,p95,max,total ms", *(round(x,1) for x in (sum(vals)/len(vals),vals[len(vals)//2],vals[int(.95*len(vals))],max(vals),sum(vals))))
        print("SERVER",Counter((status,code,str(stack)) for status,code,stack in diagnostics))
    request.addfinalizer(report)


@pytest.mark.parametrize("model_node", ["http"], indirect=True)
def test_single(model_node, request, monkeypatch):
    instrument(model_node, monkeypatch, request, [])
    model.test_concurrent_model_preparation(model_node, monkeypatch, "fifty")
