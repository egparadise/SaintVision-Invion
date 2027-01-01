"""A linked project's first start, from the operator's account link to an approved request.

business_start_support makes the project without writing any business Run record.  The Node
is a row that reports; its real execution is in test_business_start_node.py.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sys
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
import pytest

from business_start_support import (
    OBJECTIVE, PEOPLE, approve, call, linked_project, new_request, own, prepare, readiness)
from inv.approvals import digest
from inv.ids import new_id
from inv.sandbox import SandboxProfile
from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
from inv.workspace_files import WorkingGenerations
from jwt_support import jwt_fixture

pytestmark = [pytest.mark.postgres,
              pytest.mark.skipif(sys.platform != "linux", reason="A Workspace becomes ready only on Linux storage")]
IMAGE, PROGRAM = "sha256:" + "a" * 64, "/usr/local/bin/python3"
OWNER = "inv_business_start_owner"
CALL = "SELECT inv.record_business_start(%s,%s,%s,%s,%s,%s)"


@pytest.fixture
def linked(env, tmp_path, monkeypatch):
    own(SimpleNamespace(e=env), "UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (env.node,))
    profile = SandboxProfile("restricted:start:1", frozenset({IMAGE}), frozenset({PROGRAM}), max_timeout_seconds=15)
    runtime = RestrictedWorkspaceRuntime(
        env.db, profile=profile, node=SimpleNamespace(node_id=env.node, tenant_id=env.tenant),
        resources={"cpu": env.resource, "memory": new_id("res")}, signing_key=None,
        policy_version="start:1", client=None)
    working = tmp_path / "working"
    working.mkdir(mode=0o700)
    with linked_project(env, jwt_fixture(tmp_path, env.tenant, issuer=f"https://synthetic-idp.invalid/{env.tenant}"), monkeypatch,
                        WorkspaceAPI(env.db, WorkingGenerations(working), runtime)) as a:
        a.profile, a.runtime = profile, runtime
        yield a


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
        "maxCpuMillis": 1000, "maxMemoryBytes": 536870912, "maxTimeoutSeconds": 15, "renewable": False,
        "terminalAvailable": False, "terminalBlockedBy": ["terminal_disabled", "renewable_required"],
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
    approve(a, row)


def test_one_request_repeated_or_racing_makes_one_set(linked):
    a = linked
    run, body = new_request(a)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: prepare(a, run, body, key="same"), range(4)))
    assert {r.status_code for r in answers} == {201}
    assert all(r.json() == answers[0].json() for r in answers)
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
    "", " 앞 공백", "뒤 공백 ", "두\n줄", "끝줄\n", "탭\t문자", "x" * 501, "\x7f", "a\x85b", "a\u2028b", "a\u2029b", "a\u202eb", "a\u2066b", "\ud800", 1])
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
    # This older project was never given room for results; nothing else stands in the way.
    assert readiness(a)["objectiveRequired"] is False
    assert readiness(a)["blockedBy"] == ["result_storage_unavailable"]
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
        ("UPDATE inv.storage_budgets SET quota_bytes=0 WHERE project_id=%s", (a.project,), "result_storage_unavailable"),
        ("UPDATE inv.project_resource_limits SET cpu_millis=0,version=version+1 WHERE project_id=%s", (a.project,),
         "resource_ceiling_reached"),
        ("DELETE FROM inv.storage_budgets WHERE project_id=%s", (a.project,), "result_storage_unavailable"),
    ]
    try:
        for query, params, reason in changes:
            own(a, query, params)
            view = readiness(a)
            assert reason in view["blockedBy"] and view["canPrepare"] is False
    finally:
        own(a, "UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s", (a.e.tenant,))


def test_a_node_that_only_reports_is_never_started(linked):
    """The screen does not judge this; both the reading and the request refuse it, and nothing is recorded."""
    a, other = linked, new_id("nod")
    # Online and reporting now, but not one of the project's execution Nodes.
    own(a, "INSERT INTO inv.nodes SELECT (jsonb_populate_record(n,jsonb_build_object("
           "'node_id',%s::text,'heartbeat_at',clock_timestamp()))).* FROM inv.nodes n WHERE node_id=%s", (other, a.e.node))
    run, body = new_request(a, targetNodeId=other)
    assert prepare(a, run, body, status=403).json()["code"] == "AUTH-0011"
    own(a, "UPDATE inv.project_nodes SET enabled=false WHERE node_id=%s", (a.e.node,))
    view = readiness(a)
    assert view["canPrepare"] is False and view["blockedBy"] == ["node_not_in_project"]
    run, body = new_request(a)
    assert prepare(a, run, body, status=403).json()["code"] == "AUTH-0030"
    assert records(a) == NOTHING
    assert own(a, "SELECT count(*) FROM inv.approval_requests r JOIN inv.runs u USING(tenant_id,run_id)"
                  " WHERE u.project_id=%s", (a.project,)) == [(0,)]


def test_short_start_limit_before_approval(linked):
    a = linked
    for maximum, requested in ((30, 10), (15, 16), (15, 22)):
        a.runtime.profile = replace(a.profile, max_timeout_seconds=maximum)
        view = readiness(a)
        assert view["profile"]["maxTimeoutSeconds"] == 15
        assert view["canPrepare"] is (maximum == 15)
        assert view["blockedBy"] == (["short_profile_timeout_exceeded"] if maximum > 15 else [])
        run, body = new_request(a)
        body["workload"]["timeoutSeconds"] = requested
        prepare(a, run, body, status=403)
        assert records(a) == NOTHING
        assert own(a, "SELECT count(*) FROM inv.approval_requests WHERE run_id=%s", (run,)) == [(0,)]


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

@pytest.mark.parametrize("allowed,renewable,reason", [
    (True, False, "renewable_required"), (False, True, "terminal_disabled"),
])
def test_terminal_profile_is_checked_before_approval(linked, allowed, renewable, reason):
    a = linked
    a.runtime.profile = replace(a.profile, allow_terminal=allowed, renewable=renewable)
    profile = readiness(a)["profile"]
    assert not profile["terminalAvailable"] and profile["terminalBlockedBy"] == [reason]
    run, body = new_request(a)
    body["workload"]["terminal"] = dict(
        sessionId=str(uuid4()), rows=24, columns=80, maxInputBytes=4096, maxOutputBytes=8192
    )
    response = prepare(a, run, body, status=403)
    assert "SANDBOX-0002" in response.text
    assert records(a) == NOTHING
    assert own(a, "SELECT count(*) FROM inv.approval_requests WHERE run_id=%s", (run,)) == [(0,)]
    a.runtime.profile = replace(a.profile, allow_terminal=True, renewable=True)
    profile = readiness(a)["profile"]
    assert profile["terminalAvailable"] and not profile["terminalBlockedBy"]


def test_project_member_role_lifecycle(linked):
    a = linked
    url = f"{a.base}/members/{a.users['alice']}"
    run, body = new_request(a)
    prepared = prepare(a, run, body, status=201).json()
    call(a, "PUT", url, {"roleCode":"operator"}, status=200)
    call(a, "POST", a.base + "/runs", {}, actor="alice", status=403)
    call(a, "DELETE", url, status=200)
    call(a, "GET", a.base + "/approvals", actor="alice", status=403)
    call(a, "PUT", url, {"roleCode":"approver"}, status=200)
    call(a, "GET", a.base + "/approvals", actor="alice", status=403)
    assert prepared["run"]["state"] == "awaiting_approval"


def test_remove_waits_for_readers_without_holding_project(linked):
    """An old reader can still finish. A new one cannot jump the writer."""
    from inv.business_auth import kernel_grant, permission
    from time import monotonic, sleep

    a = linked
    subject = a.jwt.subject("alice")
    target = a.base + "/members/" + a.users["alice"]
    key = uuid4().hex
    with ThreadPoolExecutor(1) as pool:
        with a.e.db.transaction(a.e.tenant) as reader:
            assert kernel_grant(reader, a.project, subject)["enabled"]
            call(a, "GET", a.base + "/approvals", actor="alice", status=200)
            pid = reader.execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
            future = pool.submit(call, a, "DELETE", target, key=key)
            end = monotonic() + 3
            while not own(a, """SELECT 1 FROM pg_locks
                WHERE locktype='advisory' AND NOT granted AND %s=ANY(pg_blocking_pids(pid))""", (pid,)):
                assert not future.done() and monotonic() < end
                sleep(.01)
            r = call(a, "GET", a.base + "/approvals", actor="alice", status=503)
            assert r.json()["retryable"]
            call(a, "GET", a.base + "/approvals", actor="bob", status=200)
            assert permission(reader, a.project, subject)["can_approve"]
        assert future.result(timeout=5).status_code == 200
    call(a, "DELETE", target, key=key, status=200)
    call(a, "GET", a.base + "/approvals", actor="alice", status=403)
    assert own(a, "SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.member.removed'",
               (a.e.tenant,)) == [(1,)]


def test_remove_timeout_rolls_back_and_same_key_can_commit(linked):
    from inv.business_auth import kernel_grant

    a = linked
    target = a.base + "/members/" + a.users["alice"]
    key = uuid4().hex
    with a.e.db.transaction(a.e.tenant) as reader:
        assert kernel_grant(reader, a.project, a.jwt.subject("alice"))["enabled"]
        response = call(a, "DELETE", target, key=key, status=503)
        assert response.json()["code"] == "SYS-0001" and response.json()["retryable"]
    assert own(a, "SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.member.removed'",
               (a.e.tenant,)) == [(0,)]
    call(a, "GET", a.base + "/approvals", actor="alice", status=200)
    call(a, "DELETE", target, key=key, status=200)
    call(a, "GET", a.base + "/approvals", actor="alice", status=403)
