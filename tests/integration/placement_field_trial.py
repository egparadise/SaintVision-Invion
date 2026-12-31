"""Hosted disposable trial only. Four Go Nodes, two model replicas, with real mTLS and signed OIDC tokens."""
import base64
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


def test_reserve_and_cancel(requester, first, tmp_path, request, monkeypatch):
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
    # Reuse the two-node product fixture without introducing a test route.
    extra = model.model_extra.__wrapped__(first, SimpleNamespace(param=True))
    b = next(extra)
    request.addfinalizer(extra.close)
    a = model.model_node.__wrapped__(first, tmp_path, b, SimpleNamespace(param="http"))
    a.runtime.destinations[b.e.node] = b.runtime
    app = create_app(a.e.db, a.jwt.auth, workspace=WorkspaceAPI(a.e.db, a.working, a.runtime),
                     model_retry=ModelRetryStore(a.e.db, a.verifier))
    live = LiveServer(app)
    live.start()
    request.addfinalizer(live.stop)
    client = connector(a, live, tmp_path)
    # Two more live workers have no model replica. Observe their actual
    # capacity for the four-role reader, without making them model targets.
    cohort = [a, b]
    for slot in (3, 4):
        parent = copy(first)
        parent.path = first.path / f"other-{slot}"
        parent.path.mkdir(mode=0o700)
        idle = model.model_extra.__wrapped__(parent, SimpleNamespace(param=True))
        cohort.append(next(idle))
        request.addfinalizer(idle.close)
    for target in cohort:
        NodeObservation(a.e.db, a.client).poll_resources(target.node)

    class TrialProbe(load.FieldProbe):
        def __init__(self):
            self.tenant, self.project, self.dsn = a.e.tenant, a.e.project, a.e.owner
            self.workers = [a.e.node, b.e.node]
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
    workload = dict(a.workload, resources=dict(load.RESOURCES, minVramBytes=0))
    workload.pop("targetNodeId", None)
    m["placement"].update(tenantId=a.e.tenant, projectId=a.e.project,
                          model=dict(modelId=a.body["modelId"], modelVersion=a.body["version"],
                                     workload=workload))
    inventory = [target.e.node for target in cohort]
    before = load.usage(client, inventory)
    start = load.now()
    raw, residue = load.wave(client, probe, m, 2, tmp_path / "wave", threading.Event(),
                             client.expires_at, start.isoformat(), time.monotonic_ns())
    print("server classes", diagnostics, "client classes", [r["error"] for r in raw["requests"]],
          "stops", raw["interruptions"], "residue", residue)
    assert not residue, residue
    assert not raw["interruptions"], ([r["error"] for r in raw["requests"]], raw["interruptions"])
    nodes = {f"worker{i}": load.node_hash(node) for i, node in enumerate(inventory, 1)}
    assert before == load.usage(client, inventory)
    assert all(before[k] == v for k, v in raw["workers"].items())
    measured = verifier.placement(dict(raw, workers=before), (load.now() - start) // timedelta(microseconds=1),
                                  nodes, start)
    assert measured["concurrency"] == 2
    assert measured["determinismMismatchCount"] == measured["reservationOverflowCount"] == 0
    probe.idle()
