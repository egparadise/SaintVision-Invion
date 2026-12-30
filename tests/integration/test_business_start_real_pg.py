"""A linked project's first start, from the operator's account link to an approved request.

Nothing here writes a business Workload, Run or mapping with SQL: the project, members and
Workspace come from the product API and the links from tools/provision_account.py.  The Node
is a row that reports; its execution is covered by tests/integration/test_workspace_start.py.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
import pytest
from sqlalchemy.engine import URL

from inv.app import create_app
from inv.approvals import digest
from inv.business_surface import configured_business
from inv.ids import new_id
from inv.sandbox import SandboxProfile
from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
from inv.workspace_files import canonical
from jwt_support import jwt_fixture
from saintvision.ids import new_id as business_id

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import provision_account  # noqa: E402

pytestmark = pytest.mark.postgres
IMAGE, PROGRAM = "sha256:" + "a" * 64, "/usr/local/bin/python3"
OWNER = "inv_business_start_owner"
OBJECTIVE = "첫 학습 결과를 확인합니다"
CALL = "SELECT inv.record_business_start(%s,%s,%s,%s,%s,%s)"
PEOPLE = {"requester": "request", "alice": "approve", "bob": "approve"}


def own(a, query, params=()):
    with psycopg.connect(a.e.owner) as conn:
        cursor = conn.execute(query, params)
        return cursor.fetchall() if cursor.description else None


@pytest.fixture
def linked(env, tmp_path, monkeypatch):
    a = SimpleNamespace(e=env, jwt=jwt_fixture(tmp_path, env.tenant))
    a.users = {name: business_id("user") for name in PEOPLE}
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
                         " VALUES(%s,%s,%s,%s)", (env.tenant, user, a.jwt.subject(name), name))
        conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (env.node,))
        conn.execute("INSERT INTO inv.tenant_controls(tenant_id) VALUES(%s) ON CONFLICT DO NOTHING", (env.tenant,))
    info = conninfo_to_dict(env.runtime)
    monkeypatch.setenv("INV_BUSINESS_DSN", URL.create(
        "postgresql+psycopg", username=role, password=password, host=info["host"],
        port=int(info["port"]), database=info["dbname"]).render_as_string(hide_password=False))
    a.profile = SandboxProfile("restricted:start:1", frozenset({IMAGE}), frozenset({PROGRAM}))
    a.runtime = RestrictedWorkspaceRuntime(
        env.db, profile=a.profile, node=SimpleNamespace(node_id=env.node, tenant_id=env.tenant),
        resources={"cpu": env.resource, "memory": new_id("res")}, signing_key=None,
        policy_version="start:1", client=None)
    business = configured_business(env.db, a.jwt.auth)
    a.http = TestClient(
        create_app(env.db, a.jwt.auth, business=business, workspace=WorkspaceAPI(env.db, None, a.runtime)),
        raise_server_exceptions=False)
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
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
        (a.e.tenant, a.project, a.e.node))
    a.workspace = call(a, "POST", a.base + "/workspaces", {"name": "work"}, status=201).json()["workspaceId"]
    assert readiness(a)["blockedBy"] == ["workspace_not_ready"]
    call(a, "PUT", f"/v1/workspaces/{a.workspace}/status", {"status": "ready"}, status=200)


def readiness(a, actor="requester", workspace=None, status=200):
    return call(a, "GET", f"{a.base}/start-readiness?workspaceId={workspace or a.workspace}",
                actor=actor, status=status).json()


def new_request(a, **changes):
    """Everything the screen can fill in, using only values the server showed it."""
    shown = readiness(a)["profile"]
    run = call(a, "POST", a.base + "/runs", {}, status=201).json()
    raw = canonical({"format": "workspace-snapshot:1", "workspaceId": a.workspace, "directories": [], "files": []})
    body = {
        "startId": str(uuid4()), "stepId": "first", "expectedVersion": run["version"],
        "targetNodeId": shown["nodeId"], "snapshotBase64": base64.b64encode(raw).decode(), "objective": OBJECTIVE,
        "workload": {
            "apiVersion": "inv.saintvision.ai/v1alpha1", "kind": "Workload", "workloadId": new_id("wld"),
            "tenantId": str(a.e.tenant), "projectId": a.project, "workspaceId": a.workspace,
            "resources": {"cpuMillis": 1, "memoryBytes": 1, "gpuCount": 0, "minVramBytes": 0},
            "imageDigest": shown["imageDigests"][0], "command": [shown["commands"][0], "app.py"],
            "timeoutSeconds": shown["maxTimeoutSeconds"]}}
    body.update(changes)
    return run["runId"], {k: v for k, v in body.items() if v is not None}


def prepare(a, run, body, **kwargs):
    return call(a, "POST", f"{a.base}/runs/{run}/start/prepare", body, **kwargs)


def records(a):
    return tuple(own(a, f"SELECT count(*) FROM {t} WHERE tenant_id=%s", (a.e.tenant,))[0][0]
                 for t in ("public.workloads", "public.runs", "inv.business_runs", "inv.workspace_starts"))


NOTHING, ONE = (0, 0, 0, 0), (1, 1, 1, 1)


def test_a_person_requests_and_two_others_approve_without_prepared_rows(linked):
    a = linked
    view = readiness(a)
    assert view["canPrepare"] is True and view["blockedBy"] == [] and view["objectiveRequired"] is True
    assert view["scope"] == "prepare-request-only-not-execution-approval" and view["requiredApprovals"] == 2
    assert view["profile"] == {
        "name": "restricted:start:1", "nodeId": a.e.node, "imageDigests": [IMAGE], "commands": [PROGRAM],
        "maxCpuMillis": 1000, "maxMemoryBytes": 536870912, "maxTimeoutSeconds": 30, "renewable": False,
        "maxSnapshotBytes": 65536, "maxContentBytes": 32768}
    assert records(a) == NOTHING
    run, body = new_request(a)
    assert call(a, "GET", f"{a.base}/runs/{run}/start", status=404)
    prepared = prepare(a, run, body, status=201).json()
    assert records(a) == ONE
    assert prepared["run"]["state"] == "awaiting_approval" and OBJECTIVE not in str(prepared)
    assert own(a, """SELECT l.objective,l.spec,l.spec_sha256,l.kind,l.created_by_user_id,r.requested_by_user_id,
                     r.state,r.workspace_id,b.workspace_id,b.project_id
                     FROM inv.business_runs b JOIN public.runs r USING(tenant_id,run_id)
                     JOIN public.workloads l USING(tenant_id,workload_id) WHERE b.run_id=%s""", (run,)) == [
        (OBJECTIVE, body["workload"], digest(body["workload"]), "batch", a.users["requester"],
         a.users["requester"], "draft", a.workspace, a.workspace, a.project)]
    # A reloaded screen continues without the start ID, and enqueue still needs both votes.
    assert call(a, "GET", f"{a.base}/runs/{run}/start", status=200).json()["startId"] == body["startId"]
    row = prepared["approval"]
    enqueue = {"startId": body["startId"], "approvalId": row["approvalId"],
               "expectedVersion": prepared["run"]["version"]}
    a.runtime.observe = lambda: None  # The Node would answer; the missing votes must refuse.
    assert call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", enqueue).status_code == 403
    for actor in ("alice", "bob"):
        url = f"{a.base}/approvals/{row['approvalId']}"
        nonce = call(a, "POST", url + "/challenge", {}, actor, status=200).json()["nonce"]
        decided = call(a, "POST", url + "/decision", {
            "decision": "approve", "nonce": nonce, "actionDigest": row["actionDigest"]}, actor, status=200)
    assert decided.json()["status"] == "approved"


def test_one_request_repeated_or_racing_makes_one_set(linked):
    a = linked
    run, body = new_request(a)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: prepare(a, run, body, key="same"), range(4)))
    assert {r.status_code for r in answers} == {201} and len({r.text for r in answers}) == 1
    assert records(a) == ONE
    # Another key, another start or another objective never re-links the Run.
    for changes in ({}, {"startId": str(uuid4()), "objective": "다른 목적"}):
        assert prepare(a, run, body | changes, key=uuid4().hex).status_code == 409
    # The same Workload cannot be recorded for a second Run.
    second, other = new_request(a)
    other["workload"] = body["workload"]
    assert prepare(a, second, other).status_code == 409
    assert records(a) == ONE
    assert own(a, "SELECT objective FROM public.workloads WHERE tenant_id=%s", (a.e.tenant,)) == [(OBJECTIVE,)]


@pytest.mark.parametrize("fault", ["image", "program", "time", "version", "snapshot", "after"])
def test_a_refused_or_failed_preparation_leaves_no_record(linked, monkeypatch, fault):
    a = linked
    run, body = new_request(a)
    if fault == "image":
        body["workload"]["imageDigest"] = "sha256:" + "b" * 64
    elif fault == "program":
        body["workload"]["command"] = ["/bin/sh"]
    elif fault == "time":
        body["workload"]["timeoutSeconds"] = 31
    elif fault == "version":
        body["expectedVersion"] += 1
    elif fault == "snapshot":
        body["snapshotBase64"] = base64.b64encode(b"{}").decode()
    else:  # Everything was written; the last step of the transaction fails.
        monkeypatch.setattr("inv.workspace_start.event", lambda *_: (_ for _ in ()).throw(RuntimeError("late")))
    assert prepare(a, run, body, key="retry").status_code >= 400
    assert records(a) == NOTHING
    assert own(a, "SELECT state FROM inv.runs WHERE run_id=%s", (run,)) == [("draft",)]
    if fault == "after":
        monkeypatch.undo()
        prepare(a, run, body, key="retry", status=201)
        assert records(a) == ONE


@pytest.mark.parametrize("objective", [
    "", " 앞 공백", "뒤 공백 ", "두\n줄", "끝줄\n", "탭\t문자", "x" * 501, "\x7f", "a\x85b", "\ud800", 1])
def test_an_objective_is_one_plain_line(linked, objective):
    run, body = new_request(linked)
    body["objective"] = objective
    refused = prepare(linked, run, body)
    assert refused.status_code == 422
    assert not (isinstance(objective, str) and len(objective) > 5) or objective not in refused.text
    assert records(linked) == NOTHING


def test_an_objective_is_required_by_a_linked_project_and_refused_elsewhere(linked):
    a = linked
    run, body = new_request(a, objective=None)
    assert prepare(a, run, body).status_code == 404
    assert records(a) == NOTHING
    # A kernel-only project has nowhere to store one.
    kernel = a.e.project
    for name in PEOPLE:
        own(a, "INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)"
               " VALUES(%s,%s,%s,%s,%s)", (a.e.tenant, kernel, a.jwt.subject(name), name == "requester",
                                          name != "requester"))
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
        (a.e.tenant, kernel, a.e.node))
    a.project, a.base = kernel, "/v1/projects/" + kernel
    assert readiness(a)["objectiveRequired"] is False and readiness(a)["canPrepare"] is True
    run, body = new_request(a)
    assert prepare(a, run, body).status_code == 422
    body.pop("objective")
    prepare(a, run, body, status=201)
    assert records(a) == (0, 0, 0, 1)


LOST = {
    "member": "DELETE FROM public.project_members WHERE tenant_id=%(t)s AND user_id=%(u)s",
    "viewer": "UPDATE public.project_members SET role_code='viewer' WHERE tenant_id=%(t)s AND user_id=%(u)s",
    "user": "UPDATE public.users SET status='suspended' WHERE tenant_id=%(t)s AND user_id=%(u)s",
    "subject": "UPDATE inv.business_subjects SET enabled=false WHERE tenant_id=%(t)s AND user_id=%(u)s",
    "grant": "UPDATE inv.project_grants SET can_request=false,can_approve=true WHERE tenant_id=%(t)s"
             " AND project_id=%(p)s AND subject_id=%(s)s",
    "link": "UPDATE inv.business_projects SET enabled=false WHERE tenant_id=%(t)s AND project_id=%(p)s",
    "project": "UPDATE public.projects SET status='archived' WHERE tenant_id=%(t)s AND project_id=%(p)s",
    "workspace": "UPDATE public.workspaces SET status='suspended' WHERE tenant_id=%(t)s AND workspace_id=%(w)s",
}


def direct(a, run, body, *, subject="requester", tenant=None, project=None, role="inv_kernel", spec=None):
    """Call the function itself, without the checks prepare makes first."""
    spec = spec or body["workload"]
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(tenant or a.e.tenant) if tenant != "" else "",))
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        conn.execute(CALL, (a.jwt.subject(subject), project or a.project, run, OBJECTIVE, Jsonb(spec), digest(spec)))


@pytest.mark.parametrize("change", LOST)
def test_the_function_reads_the_current_scope_itself(linked, change):
    a = linked
    run, body = new_request(a)
    own(a, LOST[change], {"t": a.e.tenant, "u": a.users["requester"], "p": a.project, "w": a.workspace,
                          "s": a.jwt.subject("requester")})
    assert prepare(a, run, body).status_code == 403
    if change == "workspace":
        assert readiness(a)["blockedBy"] == ["workspace_not_ready"]
    else:
        readiness(a, status=403)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        direct(a, run, body)
    assert records(a) == NOTHING


def test_the_function_trusts_no_argument(linked):
    a = linked
    run, body = new_request(a)
    refused = [
        dict(subject="alice"), dict(subject="nobody"), dict(tenant=a.e.other), dict(tenant=""),
        dict(project=a.e.project), dict(role="inv_app"),
        dict(spec=body["workload"] | {"workspaceId": new_id("wsp")}),
        dict(spec=body["workload"] | {"projectId": a.e.project}),
        dict(spec=body["workload"] | {"tenantId": str(a.e.other)}),
        dict(spec=body["workload"] | {"workloadId": "wkl_" + "0" * 26}),
        dict(spec=body["workload"] | {"workspaceStart": {}}),
    ]
    for case in refused:
        with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidParameterValue)):
            direct(a, run, body, **case)
    with pytest.raises(psycopg.errors.CheckViolation):
        direct(a, new_id("run"), body)
    assert records(a) == NOTHING
    direct(a, run, body)
    assert records(a) == (1, 1, 1, 0)
    with pytest.raises(psycopg.errors.UniqueViolation):
        direct(a, run, body)


def test_the_role_can_only_add_these_rows(linked):
    a = linked
    assert own(a, "SELECT rolcanlogin,rolsuper,rolbypassrls,rolinherit,rolcreaterole,rolcreatedb,rolreplication"
                  " FROM pg_roles WHERE rolname=%s", (OWNER,)) == [(False,) * 7]
    assert own(a, "SELECT 1 FROM pg_auth_members WHERE roleid=%s::regrole OR member=%s::regrole", (OWNER, OWNER)) == []
    assert own(a, """SELECT p.proowner::regrole::text,p.prosecdef,p.proconfig,
        array(SELECT x.grantee::regrole::text FROM aclexplode(p.proacl) x WHERE x.grantee<>p.proowner)
        FROM pg_proc p WHERE p.oid='inv.record_business_start(text,text,text,text,jsonb,text)'::regprocedure""") == [
        (OWNER, True, ["search_path=pg_catalog, pg_temp"], ["inv_kernel"])]
    owned = own(a, "SELECT count(*) FROM pg_class WHERE relowner=%s::regrole", (OWNER,))
    assert owned == [(0,)]
    assert own(a, "SELECT has_schema_privilege(%s,'inv','CREATE'),has_schema_privilege(%s,'public','CREATE')",
               (OWNER, OWNER)) == [(False, False)]
    writes = own(a, """SELECT DISTINCT n.nspname||'.'||c.relname||':'||p FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN unnest(ARRAY['INSERT','UPDATE']) p
        WHERE n.nspname IN ('inv','public') AND c.relkind IN ('r','p')
          AND has_any_column_privilege(%s,c.oid,p)
        UNION SELECT n.nspname||'.'||c.relname||':'||p FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE']) p
        WHERE n.nspname IN ('inv','public') AND c.relkind IN ('r','p') AND has_table_privilege(%s,c.oid,p)""",
                 (OWNER, OWNER))
    assert {w for (w,) in writes} == {"public.workloads:INSERT", "public.runs:INSERT", "inv.business_runs:INSERT"}
    # The kernel still cannot write them without the function.
    for table in ("public.workloads", "public.runs", "inv.business_runs"):
        assert own(a, "SELECT has_any_column_privilege('inv_kernel',%s,'INSERT')", (table,)) == [(False,)]


def test_the_reading_names_what_would_refuse_and_who_may_see_it(linked):
    a = linked
    readiness(a, actor="alice", status=403)
    readiness(a, workspace=new_id("wsp"), status=404)
    readiness(a, workspace="../etc", status=422)
    changes = [
        ("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s", (a.e.tenant,), "execution_stopped"),
        ("UPDATE inv.nodes SET status='draining' WHERE node_id=%s", (a.e.node,), "node_draining"),
        ("UPDATE inv.nodes SET status='online',heartbeat_at=clock_timestamp()-interval '61 seconds' WHERE node_id=%s",
         (a.e.node,), "node_unavailable"),
        ("UPDATE inv.project_nodes SET enabled=false WHERE node_id=%s", (a.e.node,), "node_not_in_project"),
    ]
    try:
        for query, params, reason in changes:
            own(a, query, params)
            view = readiness(a)
            assert reason in view["blockedBy"] and view["canPrepare"] is False
    finally:
        own(a, "UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s", (a.e.tenant,))


def test_a_renewable_profile_also_waits_for_the_node_and_the_gate(linked):
    a = linked
    a.runtime.profile = replace(a.profile, renewable=True, max_timeout_seconds=3600)
    assert readiness(a)["blockedBy"] == ["long_runs_unsupported"]
    own(a, "INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)"
           " VALUES(%s,%s,2,2,'operator')", (a.e.tenant, a.e.node))
    assert readiness(a)["canPrepare"] is True and readiness(a)["profile"]["maxTimeoutSeconds"] == 3600
    own(a, "UPDATE inv.tenant_controls SET long_run_closed=true WHERE tenant_id=%s", (a.e.tenant,))
    assert readiness(a)["blockedBy"] == ["long_runs_closed"]
    own(a, "UPDATE inv.tenant_controls SET long_run_closed=false WHERE tenant_id=%s", (a.e.tenant,))
