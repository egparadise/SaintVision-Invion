from __future__ import annotations

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
from pathlib import Path
import threading

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from tools.five_node_http_adapter import (
    ApiError, ApprovalError, ApprovedHttpAdapter, ConnectorError, validate_gateway_record,
)


class State:
    def __init__(self):
        self.runs_by_key = {}
        self.runs = {}
        self.cancel_keys = set()
        self.cancel_audit = []
        self.drop_next_create = False
        self.valid_token = "valid-token"
        self.received = []


class FakeServer:
    def __init__(self, state: State, port: int = 0):
        self.state = state
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, value):
                raw = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def authorized(self):
                if self.headers.get("Authorization") != "Bearer " + outer.state.valid_token:
                    self.reply(401, {"code": "AUTH"})
                    return False
                return True

            def do_POST(self):
                outer.state.received.append((self.command, self.path, self.headers.get("Idempotency-Key")))
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                if not self.authorized():
                    return
                key = self.headers.get("Idempotency-Key")
                if self.path == "/v1/projects/project/runs":
                    if key in outer.state.runs_by_key:
                        self.reply(201, outer.state.runs_by_key[key])
                        return
                    run_id = f"run_{len(outer.state.runs) + 1:026d}"
                    result = {"runId": run_id, "state": "draft", "version": 1}
                    outer.state.runs_by_key[key] = result
                    outer.state.runs[run_id] = dict(result, traceId="a" * 32)
                    if outer.state.drop_next_create:
                        outer.state.drop_next_create = False
                        self.connection.close()
                        return
                    self.reply(201, result)
                    return
                if "/model-retries" in self.path:
                    parent = self.path.split("/runs/")[1].split("/")[0]
                    outer.state.runs[parent]["assigned"] = True
                    self.reply(201, {"run": outer.state.runs[parent],
                                     "placement": {"nodeId": "synthetic-node", "snapshotId": "snapshot",
                                                   "policyVersion": "policy", "leases": []}})
                    return
                if self.path.endswith("/cancel"):
                    run_id = self.path.split("/runs/")[1].split("/")[0]
                    if key not in outer.state.cancel_keys:
                        outer.state.cancel_keys.add(key)
                        outer.state.cancel_audit.append({"runId": run_id, "key": key})
                    outer.state.runs[run_id].update(state="cancelled", version=body["expectedVersion"] + 1)
                    self.reply(200, outer.state.runs[run_id])
                    return
                self.reply(404, {"code": "NOT_FOUND"})

            def do_GET(self):
                outer.state.received.append((self.command, self.path, None))
                if not self.authorized():
                    return
                if self.path.endswith("/nodes"):
                    self.reply(200, {"items": [{"nodeId": "synthetic-node"}], "observedAt": "2026-01-01T00:00:00Z"})
                    return
                if "/runs/" in self.path:
                    run_id = self.path.split("/runs/")[1].split("/")[0]
                    run = outer.state.runs[run_id]
                    if self.path.endswith("/attempts"):
                        self.reply(200, {"items": [{"nodeId": "synthetic-node"}] if run.get("assigned") else []})
                    elif self.path.endswith("/result"):
                        self.reply(200, {"runId": run_id, "evidence": {"evidenceId": "evidence-1"},
                                         "traceId": run["traceId"]})
                    elif self.path.endswith("/logs"):
                        self.reply(200, {"items": [{"event": "cancelled"}]})
                    elif self.path.endswith("/artifacts"):
                        self.reply(200, {"items": []})
                    else:
                        self.reply(200, run)
                    return
                self.reply(404, {"code": "NOT_FOUND"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()


@pytest.fixture
def state():
    return State()


@pytest.fixture
def server(state):
    value = FakeServer(state)
    yield value
    value.stop()


def approval(tmp_path: Path, port: int, **changes) -> Path:
    payload = {"dataClass": "synthetic", "sourceSha": "a" * 40, "projectId": "project", "tenantId": "tenant",
               "approvedBy": "fake-owner", "approvedAt": "2020-01-01T00:00:00Z",
               "expiresAt": "2099-01-01T00:00:00Z",
               "allowedBaseUrls": [f"http://127.0.0.1:{port}"]} | changes
    key = Ed25519PrivateKey.generate()
    signed = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    document = {"schemaVersion": "five-node-live-load-approval:1", "payload": payload,
                "signature": base64.b64encode(key.sign(signed)).decode()}
    path = tmp_path / "approval.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "approval.pub").write_bytes(key.public_key().public_bytes_raw())
    return path


def adapter(server, tmp_path, tokens=None):
    values = iter(tokens or ["valid-token"])

    def token():
        return next(values, "valid-token")

    return ApprovedHttpAdapter(
        base_url=f"http://127.0.0.1:{server.port}", project_id="project", tenant_id="tenant",
        source_sha="a" * 40, approval_path=approval(tmp_path, server.port),
        approval_public_key=tmp_path / "approval.pub", token_provider=token,
        timeout=0.2, retry_delay=0.02,
    )


def test_allowlist_and_synthetic_approval_are_mandatory(server, tmp_path):
    path = approval(tmp_path, server.port + 1)
    with pytest.raises(ApprovalError, match="allowlist"):
        ApprovedHttpAdapter(base_url=f"http://127.0.0.1:{server.port}", project_id="project", tenant_id="tenant",
                            source_sha="a" * 40, approval_path=path,
                            approval_public_key=tmp_path / "approval.pub", token_provider=lambda: "valid-token")
    with pytest.raises(ApprovalError, match="loopback"):
        ApprovedHttpAdapter(base_url="http://192.0.2.1:80", project_id="project", tenant_id="tenant",
                            source_sha="a" * 40, approval_path=approval(tmp_path, server.port),
                            approval_public_key=tmp_path / "approval.pub", token_provider=lambda: "valid-token")


def test_http_approval_payload_cannot_be_changed_after_signature(server, tmp_path):
    path = approval(tmp_path, server.port)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["payload"]["projectId"] = "other-project"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ApprovalError, match="signature"):
        ApprovedHttpAdapter(base_url=f"http://127.0.0.1:{server.port}", project_id="project", tenant_id="tenant",
                            source_sha="a" * 40, approval_path=path,
                            approval_public_key=tmp_path / "approval.pub", token_provider=lambda: "valid-token")


def test_token_refresh_and_lost_response_reuse_the_same_create_key(server, state, tmp_path):
    state.drop_next_create = True
    client = adapter(server, tmp_path, tokens=["expired-token", "valid-token"])
    run = client.create_run(idempotency_key="create-one")
    assert run["runId"] == "run_" + "0" * 25 + "1"
    assert len(state.runs) == 1
    assert client.stats["tokenRefreshes"] == 1
    assert client.stats["lostResponses"] == 1
    create_keys = [key for method, path, key in state.received if method == "POST" and path.endswith("/runs")]
    assert create_keys == ["create-one"] * 3


def test_cancel_replay_has_one_audit_and_all_results_are_readable(server, state, tmp_path):
    client = adapter(server, tmp_path)
    run = client.create_run(idempotency_key="create")
    client.prepare_model_retry(run["runId"], {"cpuMillis": 100}, idempotency_key="place")
    assert client.attempts(run["runId"])["items"][0]["nodeId"] == "synthetic-node"
    first = client.cancel(run["runId"], 1, idempotency_key="cancel")
    second = client.cancel(run["runId"], 1, idempotency_key="cancel")
    assert first == second and len(state.cancel_audit) == 1
    assert client.result(run["runId"])["evidence"]["evidenceId"] == "evidence-1"
    assert client.logs(run["runId"])["items"]
    assert client.artifacts(run["runId"])["items"] == []
    assert client.nodes()["items"][0]["nodeId"] == "synthetic-node"


def test_restart_retry_does_not_change_the_create_key(server, state, tmp_path):
    client = adapter(server, tmp_path)
    port = server.port
    server.stop()
    with pytest.raises(ConnectorError, match="same idempotency key"):
        client.create_run(idempotency_key="restart-create")
    restarted = FakeServer(state, port)
    try:
        run = client.create_run(idempotency_key="restart-create")
        assert len(state.runs) == 1 and run["state"] == "draft"
        keys = [key for method, path, key in state.received if path.endswith("/runs") and method == "POST"]
        assert keys == ["restart-create"]
    finally:
        restarted.stop()


def test_gateway_shape_is_closed_and_synthetic():
    value = {"schema": "portal-gateway-access:1", "endedAtEpoch": "1.0", "requestSeconds": "0.1",
             "requestId": "r", "traceId": "t", "traceOrigin": "gateway", "upstreamTraceId": "t",
             "method": "POST", "path": "/v1/projects/project/runs", "status": "201",
             "upstreamStatus": "201", "upstreamSeconds": "0.1", "completion": "complete"}
    assert validate_gateway_record(deepcopy(value)) == value
    with pytest.raises(ConnectorError):
        validate_gateway_record(value | {"token": "not-allowed"})
