"""Configured server, restricted runtime logins, real checkout and live terminal."""
import base64
from contextlib import contextmanager
from dataclasses import asdict
import json
import sys

from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict
import pytest
from sqlalchemy.engine import URL

from integrated_writes import observe_writes
from saintvision.server import create_app
from test_approvals import approval
from test_node_delivery import remote
from test_node_runtime import node_runtime
from test_server_container import business_login
from test_snapshots import storage
from test_workspace_api import workspace_http, prepare
from test_workspace_start import first
from test_workspace_terminal import ORIGIN, terminal, ticket

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(sys.platform != "linux", reason="Linux node")]


@contextmanager
def configured(a, tmp_path, monkeypatch, business_login, record_property, repos=()):
    key = tmp_path / "workspace-signer"
    key.write_bytes(a.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key.chmod(0o600)
    profile = asdict(a.profile)
    for field in ("images", "executables"):
        profile[field] = sorted(profile[field])
    config = tmp_path / "integrated.json"
    config.write_text(json.dumps(dict(
        business=True, allowedOrigins=[ORIGIN],
        identity=dict(tenant_id=a.e.tenant, issuer=a.jwt.issuer, audience=a.jwt.audience,
                      client_ids=["synthetic-web"], jwks_file=str(a.jwt.path)),
        workspace=dict(workingRoot=str(a.working.root), nodeId=a.e.node, resources=a.runtime.resources,
                       profile=profile, policyVersion=a.runtime.policy_version, signingKeyFile=str(key),
                       tls={k:str(v) for k,v in a.client_files.items()}, gitRepositories=list(repos)),
    )))
    config.chmod(0o600)
    role, password = business_login
    info = conninfo_to_dict(a.e.runtime)
    url = URL.create("postgresql+psycopg", username=role, password=password,
                     host=info["host"], port=int(info["port"]), database=info["dbname"])
    monkeypatch.setenv("INV_API_CONFIG", str(config))
    monkeypatch.setenv("INV_RUNTIME_DSN", a.e.runtime)
    monkeypatch.setenv("INV_RECOVERY_EPOCH", a.e.epoch)
    monkeypatch.setenv("INV_BUSINESS_DSN", url.render_as_string(hide_password=False))
    original = a.http
    with TestClient(create_app(), client=("127.0.0.1", 51811)) as client:
        observe_writes(client, record_property)
        a.http = client
        try:
            yield client
        finally:
            a.http = original


def edit_checkout(a):
    url = a.url + "/checkouts/" + a.checkout_id + "/files"
    original = a.http.get(url, headers=a.headers()).json()
    file, = original["snapshot"]["files"]
    assert file["path"] == "src/main.py"
    result = a.http.post(url, headers=a.headers(key="synthetic-edit"), json={
        "expectedRevision":original["revision"], "expectedSha256":original["sha256"],
        "changes":[dict(path=file["path"], expectedSha256=file["sha256"], executable=False,
                        dataBase64=base64.b64encode(b"print('synthetic')\n").decode())]})
    assert result.status_code == 200
    return result.json()


def test_configured_checkout_and_prepare(workspace_http, tmp_path, monkeypatch, business_login, record_property):
    a = workspace_http
    with configured(a, tmp_path, monkeypatch, business_login, record_property):
        edited = edit_checkout(a)
        prepared = prepare(a)
        assert prepared["workload"]["workspaceResume"]["inputSha256"] == edited["sha256"]


def test_configured_terminal_ticket(terminal, tmp_path, monkeypatch, business_login, record_property):
    with configured(terminal, tmp_path, monkeypatch, business_login, record_property):
        response = ticket(terminal)
        assert response.status_code == 201
        assert response.json()["sessionId"] and response.json()["ticket"]
