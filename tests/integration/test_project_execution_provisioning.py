"""The operator command that assigns a Node and sets result storage, on real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest

from business_start_support import own, provision_project_execution as tool
from inv.ids import new_id
from test_snapshots import begin, storage  # noqa: F401

pytestmark = pytest.mark.postgres
REASON = "synthetic operator change"


@pytest.fixture
def op(env):
    a = SimpleNamespace(e=env)
    a.target = lambda **change: tool.target(str(env.tenant), env.project, **change)

    def use(function, *args, **kwargs):
        with psycopg.connect(env.owner, autocommit=True) as conn:
            return function(conn, *args, **kwargs)

    a.check = lambda t: use(tool.inspect, t)
    a.apply = lambda t, confirm=None, reason=REASON: use(tool.apply, t, reason=reason, confirm=confirm)
    a.do = lambda **change: a.apply(a.target(**change), a.check(a.target(**change))["confirm"])
    return a


def state(a):
    return (own(a, "SELECT node_id,enabled FROM inv.project_nodes WHERE project_id=%s", (a.e.project,)),
            own(a, "SELECT quota_bytes FROM inv.storage_budgets WHERE project_id=%s", (a.e.project,)),
            own(a, "SELECT count(*) FROM public.audit_events WHERE action=%s AND target_id=%s",
                (tool.ACTION, a.e.project))[0][0])


def refused(function, *args, **kwargs):
    with pytest.raises(tool.Refused) as error:
        function(*args, **kwargs)
    return [b["code"] for b in error.value.blockers]


def test_check_shows_the_change_and_only_its_code_applies_it_once(op):
    a, t = op, op.target(assign=op.e.node, quota=1000)
    before = state(a)
    plan = a.check(t)
    assert plan["before"] == {"nodeAssigned": False, "quotaBytes": None}
    assert plan["after"] == {"nodeAssigned": True, "quotaBytes": 1000} and plan["blockers"] == []
    assert plan["changes"] == ["nodeAssigned", "quotaBytes"] and state(a) == before == ([], [], 0)
    assert refused(a.apply, t) == refused(a.apply, t, "0" * 16) == ["CONFIRM"]
    assert refused(a.apply, t, plan["confirm"], reason="two\nlines") == ["INPUT"]
    assert state(a) == before
    done = a.apply(t, plan["confirm"])
    assert done["applied"] is True and state(a) == ([(a.e.node, True)], [(1000,)], 1)
    again = a.apply(t, plan["confirm"])
    assert again["applied"] is False and again["changes"] == [] and again["auditId"] is None
    assert state(a) == ([(a.e.node, True)], [(1000,)], 1)
    row = own(a, """SELECT event_id,tenant_id,actor_type,actor_id=session_user,outcome,target_type,target_id,detail
        FROM public.audit_events WHERE action=%s AND target_id=%s""", (tool.ACTION, a.e.project))[0]
    assert row == (done["auditId"], UUID(str(a.e.tenant)), "system", True, "allow",
                   "project", a.e.project, {"nodeId": a.e.node, "before": plan["before"], "after": plan["after"],
                                            "reason": REASON})


def test_a_code_from_an_older_state_is_refused(op):
    a, t = op, op.target(quota=5000)
    old = a.check(t)["confirm"]
    a.do(quota=2000)
    assert refused(a.apply, t, old) == ["CONFIRM"] and state(a)[1] == [(2000,)]
    # A code belongs to one request as well as to one state.
    assert refused(a.apply, t, a.check(a.target(quota=6000))["confirm"]) == ["CONFIRM"]


def test_storage_never_shrinks_below_what_is_used(op, storage):  # noqa: F811
    a = op
    begin(a.e, storage, b"x" * 700)
    plan = a.check(a.target(quota=699))
    assert plan["observed"]["usedBytes"] == 700 and plan["confirm"] is None
    assert [b["code"] for b in plan["blockers"]] == ["QUOTA_BELOW_USE"]
    assert refused(a.apply, a.target(quota=699)) == ["QUOTA_BELOW_USE"]
    assert a.do(quota=700)["applied"] is True and state(a)[1] == [(700,)]


def test_a_node_is_released_and_assigned_again(op):
    a = op
    a.do(assign=a.e.node)
    assert a.do(unassign=a.e.node)["applied"] is True and state(a)[0] == [(a.e.node, False)]
    assert a.do(unassign=a.e.node)["applied"] is False
    assert a.do(assign=a.e.node)["applied"] is True and state(a)[0] == [(a.e.node, True)]
    assert state(a)[2] == 3


def test_a_node_still_reserved_for_a_run_is_not_released(op):
    a = op
    a.do(assign=a.e.node)
    run = new_id("run")
    own(a, "INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)", (a.e.tenant, a.e.project, run))
    own(a, """INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
        VALUES(%s,%s,%s,%s,%s,1,clock_timestamp()+interval '1 minute',%s)""",
        (a.e.tenant, a.e.project, run, a.e.resource, new_id("lse"), a.e.epoch))
    assert refused(a.apply, a.target(unassign=a.e.node)) == ["NODE_BUSY"] and state(a)[0] == [(a.e.node, True)]


@pytest.mark.parametrize("change,code", [
    ("UPDATE inv.nodes SET status='offline' WHERE node_id=%s", "NODE_STOPPED"),
    ("UPDATE inv.nodes SET status='draining' WHERE node_id=%s", "NODE_STOPPED"),
    ("UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s", "NODE_STOPPED"),
    ("UPDATE inv.nodes SET recovery_epoch=gen_random_uuid() WHERE node_id=%s", "NODE_NOT_READMITTED"),
    ("""CREATE SCHEMA sv_transition; CREATE TABLE sv_transition.membership_withdrawals(tenant uuid,removed_node text);
        INSERT INTO sv_transition.membership_withdrawals SELECT tenant_id,node_id FROM inv.nodes""", "NODE_WITHDRAWN"),
])
def test_a_stopped_or_withdrawn_node_is_refused(op, change, code):
    a = op
    own(a, change, (a.e.node,) if "%s" in change else None)
    try:
        assert refused(a.apply, a.target(assign=a.e.node)) == [code] and state(a) == ([], [], 0)
    finally:
        # The tests of this file share one database.
        own(a, "DROP SCHEMA IF EXISTS sv_transition CASCADE")


def test_another_tenant_or_unlinked_project_is_refused(op):
    a, tenant, project, node = op, uuid4(), new_id("prj"), new_id("nod")
    own(a, "INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'other')", (tenant,))
    own(a, "INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant, project))
    own(a, "INSERT INTO inv.nodes(tenant_id,node_id,status) VALUES(%s,%s,'online')", (tenant, node))
    assert refused(a.apply, a.target(assign=node)) == ["NODE_NOT_FOUND"]
    for name in (project, new_id("prj")):
        assert refused(a.apply, tool.target(str(a.e.tenant), name, quota=10)) == ["PROJECT_NOT_FOUND"]
    assert state(a) == ([], [], 0)


def test_no_change_survives_a_failed_audit_record(op):
    a, t = op, op.target(assign=op.e.node, quota=1000)
    plan = a.check(t)
    own(a, "REVOKE INSERT ON public.audit_events FROM inv_app")
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            a.apply(t, plan["confirm"])
    finally:
        own(a, "GRANT INSERT ON public.audit_events TO inv_app")
    assert state(a) == ([], [], 0)


def test_two_operators_applying_together_make_one_change(op):
    a, t = op, op.target(assign=op.e.node, quota=1000)
    code = a.check(t)["confirm"]
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: a.apply(t, code)["applied"], range(2)))
    assert sorted(answers) == [False, True] and state(a) == ([(a.e.node, True)], [(1000,)], 1)


def test_the_command_line_checks_then_applies(op, monkeypatch, capsys):
    a = op
    monkeypatch.setenv("INV_PROVISION_DSN", a.e.owner)
    base = ["--tenant", str(a.e.tenant), "--project", a.e.project, "--assign-node", a.e.node, "--quota-bytes", "1000"]
    assert tool.main([*base, "--check"]) == 1
    code = json.loads(capsys.readouterr().out)["confirm"]
    assert tool.main([*base, "--apply", "--reason", REASON]) == 2
    assert "CONFIRM" in capsys.readouterr().err
    assert tool.main([*base, "--apply", "--reason", REASON, "--confirm", code]) == 0
    assert tool.main([*base, "--check"]) == 0
    assert tool.main([*base[:4], "--quota-bytes", "0", "--check"]) == 2
    assert a.e.owner not in "".join(capsys.readouterr())
