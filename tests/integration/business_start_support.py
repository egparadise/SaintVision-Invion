"""A project a person can start work in, made the way the product and its operator make it.

The project, members and Workspace come from the product API and the account links from
tools/provision_account.py.  No business Workload, Run or mapping is written here.
"""

import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

from inv.app import create_app
from inv.business_surface import configured_business
from inv.ids import new_id
from inv.workspace_files import canonical
from saintvision.ids import new_id as business_id

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import provision_account  # noqa: E402
import provision_project_execution  # noqa: E402

OBJECTIVE = "첫 학습 결과를 확인합니다"
PEOPLE = {"requester": "request", "alice": "approve", "bob": "approve"}


def own(a, query, params=()):
    with psycopg.connect(a.e.owner) as conn:
        cursor = conn.execute(query, params)
        return cursor.fetchall() if cursor.description else None


@contextmanager
def linked_project(env, jwt, monkeypatch, workspace, **app):
    """The configured application with one linked project, ready for its first request."""
    a = SimpleNamespace(e=env, jwt=jwt, users={name: business_id("user") for name in PEOPLE})
    role, password = "inv_start_test_" + uuid4().hex[:20], uuid4().hex
    with psycopg.connect(env.owner) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
            sql.Identifier(role), sql.Literal(password)))
        conn.execute(sql.SQL("GRANT inv_app TO {}").format(sql.Identifier(role)))
        # Accounts exist before anyone signs in; projects and members do not.
        conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'start test')",
                     (env.tenant, uuid4().hex))
        for name, user in a.users.items():
            conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name)"
                         " VALUES(%s,%s,%s,%s)", (env.tenant, user, jwt.subject(name), name))
        # Since 0082 only a linked account may create a project, and no operator tool links the first one.
        conn.execute("INSERT INTO inv.business_subjects(tenant_id,subject_id,user_id) VALUES(%s,%s,%s)",
                     (env.tenant, jwt.subject("requester"), a.users["requester"]))
    info = conninfo_to_dict(env.runtime)
    monkeypatch.setenv("INV_BUSINESS_DSN", URL.create(
        "postgresql+psycopg", username=role, password=password, host=info["host"],
        port=int(info["port"]), database=info["dbname"]).render_as_string(hide_password=False))
    business = configured_business(env.db, jwt.auth)
    # As the configured server does: a Workspace becomes ready only on real private storage.
    from inv.deployment_approval import DeploymentDecisions
    business.state.deployment_decision = DeploymentDecisions(env.db).decide
    business.state.working = workspace.working
    a.app = create_app(env.db, jwt.auth, business=business, workspace=workspace, **app)
    a.http = TestClient(a.app, raise_server_exceptions=False)
    try:
        with a.http:
            provision(a)
            yield a
    finally:
        business.state.engine.dispose()
        with psycopg.connect(env.owner) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def call(a, method, path, body=None, actor="requester", key=None, status=None):
    response = a.http.request(method, path, content=None if body is None else json.dumps(body), headers={
        "Authorization": "Bearer " + a.jwt.token(actor), "Idempotency-Key": key or uuid4().hex,
        "Content-Type": "application/json"})
    if status is not None:
        assert response.status_code == status, response.text
    return response


def provision(a):
    """What the product and its operator do before a person can ask for work."""
    a.project = call(a, "POST", "/v1/projects", {"code": "start-" + uuid4().hex[:8], "displayName": "Start"},
                     status=201).json()["projectId"]
    a.base = "/v1/projects/" + a.project
    for name in ("alice", "bob"):
        call(a, "PUT", f"{a.base}/members/{a.users[name]}", {"roleCode": "approver"}, status=200)
    with psycopg.connect(a.e.owner, autocommit=True) as conn:
        for name, grant in PEOPLE.items():
            assert provision_account.apply(
                conn, reason="synthetic start test", tenant=str(a.e.tenant), project=a.project,
                user=a.users[name], subject=a.jwt.subject(name), grant=grant)["linked"]
    created = call(a, "POST", a.base + "/workspaces", {"name": "work"}, status=201).json()
    assert created["status"] == "ready"
    a.workspace = created["workspaceId"]
    # Exercise the readiness gate explicitly after automatic provisioning.
    call(a, "PUT", f"/v1/workspaces/{a.workspace}/status", {"status": "suspended"}, status=200)
    view = readiness(a)
    assert view["blockedBy"] == ["workspace_not_ready", "node_not_in_project", "result_storage_unavailable"]
    assert view["operatorCommand"] == "provision_project_execution"
    execution(a, assign=a.e.node, quota=128 * 1024 * 1024, cpu=1000, memory=512 * 1024 * 1024)
    view = readiness(a)
    assert view["blockedBy"] == ["workspace_not_ready"] and "operatorCommand" not in view
    call(a, "PUT", f"/v1/workspaces/{a.workspace}/status", {"status": "ready"}, status=200)


def execution(a, project=None, **change):
    """The operator's two steps: read what would change, then apply exactly that."""
    wanted = provision_project_execution.target(str(a.e.tenant), project or a.project, **change)
    with psycopg.connect(a.e.owner, autocommit=True) as conn:
        plan = provision_project_execution.inspect(conn, wanted)
        return provision_project_execution.apply(
            conn, wanted, reason="synthetic start test", confirm=plan["confirm"])


def readiness(a, actor="requester", workspace=None, status=200):
    return call(a, "GET", f"{a.base}/start-readiness?workspaceId={workspace or a.workspace}",
                actor=actor, status=status).json()


def new_request(a, *, files=None, **changes):
    """Everything the screen can fill in, using only values the server showed it."""
    shown = readiness(a)["profile"]
    run = call(a, "POST", a.base + "/runs", {}, status=201).json()
    raw = canonical({"format": "workspace-snapshot:1", "workspaceId": a.workspace,
                     "directories": sorted({str(PurePosixPath(p).parent) for p in files or {}} - {"."}),
                     "files": [{"path": path, "executable": False, "sha256": hashlib.sha256(data).hexdigest(),
                                "sizeBytes": len(data), "dataBase64": base64.b64encode(data).decode()}
                               for path, data in sorted((files or {}).items())]})
    body = {
        "startId": str(uuid4()), "stepId": "first", "expectedVersion": run["version"],
        "targetNodeId": shown["nodeId"], "snapshotBase64": base64.b64encode(raw).decode(), "objective": OBJECTIVE,
        "workload": {
            "apiVersion": "inv.saintvision.ai/v1alpha1", "kind": "Workload", "workloadId": new_id("wld"),
            "tenantId": str(a.e.tenant), "projectId": a.project, "workspaceId": a.workspace,
            "resources": {"cpuMillis": 1, "memoryBytes": 1, "gpuCount": 0, "minVramBytes": 0},
            "imageDigest": shown["imageDigests"][0], "command": [shown["commands"][0]],
            "timeoutSeconds": shown["maxTimeoutSeconds"]}}
    body.update(changes)
    return run["runId"], {k: v for k, v in body.items() if v is not None}


def prepare(a, run, body, **kwargs):
    return call(a, "POST", f"{a.base}/runs/{run}/start/prepare", body, **kwargs)


def approve(a, row):
    for actor in ("alice", "bob"):
        url = f"{a.base}/approvals/{row['approvalId']}"
        nonce = call(a, "POST", url + "/challenge", {}, actor, status=200).json()["nonce"]
        decided = call(a, "POST", url + "/decision", {
            "decision": "approve", "nonce": nonce, "actionDigest": row["actionDigest"]}, actor, status=200)
    assert decided.json()["status"] == "approved"
