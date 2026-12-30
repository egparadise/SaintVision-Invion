"""The operator command that assigns a Node and sets result storage, on real PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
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


def reserved(a, amount=1):
    run = new_id("run")
    own(a, "INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)", (a.e.tenant, a.e.project, run))
    own(a, """INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
        VALUES(%s,%s,%s,%s,%s,%s,clock_timestamp()+interval '1 minute',%s)""",
        (a.e.tenant, a.e.project, run, a.e.resource, new_id("lse"), amount, a.e.epoch))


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


def test_quota_rechecks_uploads_after_confirmation_and_holds_uncollected_parts(op, tmp_path):
    from test_user_uploads import configure, begin as start_file, put
    from test_storage_part_intents import Bucket
    from inv.s3_object_store import S3Objects
    from inv.snapshots import SnapshotStore
    from hashlib import sha256

    e = op.e
    provider = S3Objects("test", "fixture", Bucket())
    api = configure(e, tmp_path, provider, 100)
    SnapshotStore(e.db, provider).begin(e.tenant, e.project, str(uuid4()), sha256(b"ab").hexdigest(), 2)
    target = op.target(quota=4)
    prior = op.check(target)
    assert prior["observed"]["usedBytes"] == 2 and prior["confirm"]
    url = api.root + "/uploads/" + start_file(api).json()["uploadId"]
    assert refused(op.apply, target, prior["confirm"]) == ["QUOTA_BELOW_USE"]
    assert state(op)[1:] == ([(100,)], 0)
    assert put(api, url).status_code == 200
    assert api.client.delete(url).status_code == 200
    assert op.check(target)["observed"]["usedBytes"] == 5
    uid = start_file(api, key="next").json()["uploadId"]
    assert put(api, api.root + "/uploads/" + uid).status_code == 200
    api.service.transition(api.user, e.project, uid)
    assert op.check(target)["observed"]["usedBytes"] == 8
    api.service.verify(api.user, e.project, uid)
    assert op.check(target)["observed"]["usedBytes"] == 8
    assert op.do(quota=8)["applied"] is True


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
    reserved(a)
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


def test_the_real_command_checks_then_applies(op):
    a = op
    script = str(Path(tool.__file__).resolve())
    wanted = ["--tenant", str(a.e.tenant), "--project", a.e.project, "--assign-node", a.e.node, "--quota-bytes", "1000",
              "--cpu-millis", "500", "--memory-bytes", "4096"]

    def command(*args):
        done = subprocess.run([sys.executable, script, *args], capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env={**os.environ, "INV_PROVISION_DSN": a.e.owner})
        assert a.e.owner not in done.stdout + done.stderr
        return done.returncode, json.loads(done.stdout or done.stderr)

    code, plan = command(*wanted, "--check")
    assert code == 1 and state(a) == ([], [], 0)
    code, answer = command(*wanted, "--apply", "--reason", REASON)
    assert code == 2 and [b["code"] for b in answer["refused"]] == ["CONFIRM"]
    code, answer = command(*wanted, "--apply", "--reason", REASON, "--confirm", plan["confirm"])
    assert code == 0 and answer["applied"] is True and state(a) == ([(a.e.node, True)], [(1000,)], 1)
    assert ceiling(a) == [(500, 4096, 1)]
    code, answer = command(*wanted, "--check")
    assert code == 0 and answer["changes"] == []
    assert command(*wanted[:4], "--cpu-millis", "500", "--check")[0] == 2
    assert command(*wanted[:4], "--quota-bytes", "0", "--check")[0] == 2


def ceiling(a):
    return own(a, "SELECT cpu_millis,memory_bytes,version FROM inv.project_resource_limits WHERE project_id=%s", (a.e.project,))


def test_ceilings_are_set_raised_and_never_below_what_is_reserved(op):
    a = op
    assert a.do(cpu=5, memory=100)["before"] == {"cpuMillis": None, "memoryBytes": None}
    assert a.do(cpu=5, memory=100)["applied"] is False and ceiling(a) == [(5, 100, 1)]
    reserved(a, amount=4)
    plan = a.check(a.target(cpu=3, memory=100))
    assert plan["observed"] == {"reservedCpuMillis": 4, "reservedMemoryBytes": 0} and plan["confirm"] is None
    assert refused(a.apply, a.target(cpu=3, memory=100)) == ["CEILING_BELOW_USE"] and ceiling(a) == [(5, 100, 1)]
    assert a.do(cpu=4, memory=200)["applied"] is True and ceiling(a) == [(4, 200, 2)]


def test_a_node_whose_connection_was_revoked_is_refused(op):
    a = op
    own(a, """INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,
        certificate_not_after,enabled) VALUES(%s,%s,%s,1,'https://node.invalid',%s,clock_timestamp()+interval '1 day',false)""",
        (a.e.tenant, a.e.node, a.e.epoch, "a" * 64))
    assert refused(a.apply, a.target(assign=a.e.node)) == ["NODE_CHANNEL_CLOSED"] and state(a) == ([], [], 0)


def test_an_account_that_cannot_write_the_audit_record_is_refused_before_any_change(op):
    a, t, role = op, op.target(quota=1000), "inv_provision_test_" + uuid4().hex[:12]
    own(a, f"CREATE ROLE {role} NOLOGIN; GRANT USAGE ON SCHEMA inv,public TO {role};"
           f" GRANT SELECT,INSERT,UPDATE ON ALL TABLES IN SCHEMA inv,public TO {role}")
    try:
        with psycopg.connect(a.e.owner, autocommit=True) as conn:
            conn.execute(f"SET ROLE {role}")
            assert [b["code"] for b in tool.inspect(conn, t)["blockers"]] == ["AUDIT_ROLE_MISSING", "ACCOUNT_CANNOT_SEE"]
            assert refused(tool.apply, conn, t, reason=REASON) == ["AUDIT_ROLE_MISSING", "ACCOUNT_CANNOT_SEE"]
            # The audit right alone is not enough: closed projects and withdrawn Nodes stay hidden.
            conn.execute(f"RESET ROLE; GRANT inv_app TO {role}; SET ROLE {role}")
            assert [b["code"] for b in tool.inspect(conn, t)["blockers"]] == ["ACCOUNT_CANNOT_SEE"]
            assert refused(tool.apply, conn, t, reason=REASON) == ["ACCOUNT_CANNOT_SEE"]
        assert state(a) == ([], [], 0)
    finally:
        own(a, f"DROP OWNED BY {role}; DROP ROLE {role}")


def test_combined_change_locks_storage_before_node(op, monkeypatch):
    op.do(quota=100)
    target = op.target(assign=op.e.node, quota=200)
    code = op.check(target)["confirm"]
    original = tool._node
    observed = []

    def verify_order(one, conn, t, lock):
        assert lock
        with psycopg.connect(op.e.owner, autocommit=True) as observer:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                observer.execute("SELECT 1 FROM inv.storage_budgets WHERE project_id=%s FOR UPDATE NOWAIT",
                                 (op.e.project,))
            assert observer.execute("SELECT 1 FROM inv.nodes WHERE node_id=%s FOR UPDATE NOWAIT",
                                    (op.e.node,)).fetchone()
        observed.append(True)
        return original(one, conn, t, lock)

    monkeypatch.setattr(tool, "_node", verify_order)
    assert op.apply(target, code)["applied"]
    assert observed == [True]
