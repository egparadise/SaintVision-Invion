"""No route from the ordinary app is inherited by the temporary server."""
from contextlib import contextmanager
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from inv import approval_only as limited
from inv import app
from inv.errors import DomainError
from jwt_support import jwt_fixture


def options(mode="single-operator", purpose="founding-succeed"):
    return dict(epoch=str(uuid4()), operation=str(uuid4()), kill=[1, str(uuid4())],
                approvalMode=mode, approvalModeVersion=int(mode == "single-operator"),
                predecessor=dict(operation=str(uuid4()), phase="prepared",
                                 digest="a"*64, checkpoint="b"*64),
                purpose=purpose, documentDigest="c"*64, planDigest="c"*64,
                newLeaf=purpose == "leaf-issuance")


class DB:
    approval_origin = "https://portal.invalid"
    receipt_key = object()

    def __init__(self, t):
        self.recovery_epoch = t["epoch"]
        self.mode = dict(mode=t["approvalMode"], version=t["approvalModeVersion"])
        self.gate = dict(version=t["kill"][0], approval_id=t["kill"][1], approval_mode=t["approvalMode"],
                         approval_mode_version=t["approvalModeVersion"])
        self.killed = self.matches = True

    @contextmanager
    def transaction(self, tenant):
        yield self

    def execute(self, sql, params=None):
        if sql.startswith("SET LOCAL ROLE"):
            assert sql == "SET LOCAL ROLE inv_kernel"
            return
        if "lock_approval_mode" in sql:
            row = self.mode
        elif "tenant_controls" in sql:
            return SimpleNamespace(fetchall=lambda: [self.gate] if self.killed else [])
        elif "approval_target_matches" in sql:
            row = {"ok": self.matches}
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)


@pytest.mark.parametrize("mode,purpose", [
    ("independent-two", "founding-succeed"), ("single-operator", "founding-succeed"),
    ("single-operator", "founding-cancel"), ("single-operator", "leaf-issuance")])
def test_factory_registers_exact_surface(tmp_path, monkeypatch, mode, purpose):
    user = jwt_fixture(tmp_path, str(uuid4()))
    t = options(mode, purpose)
    db = DB(t)
    config = tmp_path / "api.json"
    config.write_text(json.dumps({"identity": {}, "approvalOnly": t}))
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    monkeypatch.setenv("INV_RUNTIME_DSN", "unused")
    monkeypatch.setenv("INV_RECOVERY_EPOCH", t["epoch"])
    monkeypatch.setattr(limited, "AccessTokens", lambda: user.auth)
    monkeypatch.setattr(limited, "Database", lambda *a, **kw: db)
    monkeypatch.setattr(app, "create_app", lambda *a, **kw: pytest.fail("normal app constructed"))
    api = app.create_configured_app()
    expected = {("GET", "/healthz"), ("GET", "/v1/session"), ("GET", "/v1/operations/approval-mode")}
    path = "/v1/operations/single-documents/{document_id}"
    if mode == "single-operator":
        expected.update({("GET", path), ("POST", path+"/challenge"), ("POST", path+"/decision")})
        if purpose == "leaf-issuance":
            expected.add(("GET", path+"/use-receipt"))
    assert len(api.routes) == len(expected)
    assert {(method, route.path) for route in api.routes for method in route.methods} == expected
    assert not api.router.on_startup and not api.router.on_shutdown
    headers = {"Authorization": "Bearer "+user.token()}
    with TestClient(api) as client:
        assert client.get("/healthz").json()["approvalOnly"] is True
        assert client.get("/v1/session", headers=headers).status_code == 200
        for url in ("/docs", "/openapi.json", "/v1/projects", "/v1/nodes", "/readyz"):
            assert client.get(url, headers=headers).status_code == 404
        for url in ("/v1/projects/p/runs", "/v1/projects/p/dispatch", "/v1/operations/kill-switch",
                    "/v1/operations/approval-login", "/v1/nodes/heartbeat"):
            assert client.post(url, headers=headers, json={}).status_code == 404
        assert client.post("/v1/operations/approval-mode", headers=headers, json={}).status_code == 405
        db.matches = False
        assert client.get("/v1/session", headers=headers).status_code == 503
        with pytest.raises(RuntimeError):
            app.create_configured_app()
        db.matches, db.killed = True, False
        assert client.get("/healthz").status_code == 503
        with pytest.raises(RuntimeError):
            app.create_configured_app()
        db.killed = True
        db.mode["version"] += 1
        assert client.get("/healthz").status_code == 503
        db.mode["version"] -= 1
        db.recovery_epoch = str(uuid4())
        with pytest.raises(RuntimeError):
            app.create_configured_app()


@pytest.mark.parametrize("phase,purpose,fresh", [
    ("complete", "founding-succeed", True), ("switched", "founding-succeed", False),
    ("superseded", "founding-cancel", False), ("prepared", "founding-cancel", True),
    ("prepared", "node-departure", False), ("prepared", "node-withdrawal", False),
    ("prepared", "founding-begin", False), ("prepared", "leaf-issuance", False)])
def test_other_operations_never_open(phase, purpose, fresh):
    t = options(purpose=purpose)
    t["predecessor"]["phase"] = phase
    t["newLeaf"] = fresh
    with pytest.raises(DomainError):
        limited.target(t)


@pytest.mark.parametrize("change", ["tenant", "epoch", "kill", "operation", "predecessor",
                                    "approvalModeVersion", "planDigest", "purpose"])
def test_pinned_digest_alone_does_not_authorize_wrong_document(change):
    t = options()
    tenant = str(uuid4())
    doc = {k: t[k] for k in ("epoch", "operation", "kill", "predecessor", "planDigest",
                              "approvalMode", "approvalModeVersion")}
    doc.update(tenant=tenant, purpose=limited.PURPOSES[t["purpose"]])
    doc[change] = None
    raw = json.dumps(doc).encode()
    t["documentDigest"] = sha256(raw).hexdigest()
    row = dict(purpose=t["purpose"], sha256=t["documentDigest"], operation=t["operation"],
               approval_mode_version=t["approvalModeVersion"])
    with pytest.raises(DomainError):
        limited.Restricted(DB(t), tenant, t).document(row, raw)
