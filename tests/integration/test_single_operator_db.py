"""0091 on real PostgreSQL with the product's own role: the default is unchanged, one
designated operator is a recorded exception, and nothing can be used twice or without work."""

import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from inv.ids import new_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import single_operator_db as single  # noqa: E402

pytestmark = pytest.mark.postgres
OPERATOR = "owner"
CLIENT = single.CLIENT


@pytest.fixture
def s(env):
    """A tenant with one designated operator, still in the default mode."""
    person = str(uuid4())
    with psycopg.connect(env.owner, autocommit=True) as owner, psycopg.connect(env.runtime, autocommit=True) as app:
        for conn in (owner, app):
            single.tenant_scope(conn, env.tenant)
        owner.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
            VALUES(%s,%s,%s,true,true,true,true)""", (env.tenant, OPERATOR, person))
        owner.execute("""INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
            VALUES(%s,%s,%s,true,true)""", (env.tenant, env.project, OPERATOR))
        yield SimpleNamespace(e=env, t=env.tenant, person=person, owner=owner, app=app)


def enable(s):
    return single.enable_single(s.owner, s.t, OPERATOR, s.person)


def restore(s):
    version = s.owner.execute("SELECT approval_mode_version FROM inv.tenant_controls WHERE tenant_id=%s", (s.t,)).fetchone()[0]
    return single.change_mode(s.owner, s.t, "independent-two", version)


def refused(code, conn, query, params=()):
    with pytest.raises(psycopg.Error) as caught:
        conn.execute(query, params)
    assert caught.value.sqlstate == code, (caught.value.sqlstate, str(caught.value))


def run_row(s, *, required=1, expires="30 minutes", status="pending", columns="", values=""):
    run = s.e.runs.create(s.t, s.e.project)["runId"]
    approval = new_id("apr")
    s.app.execute(f"""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,
        policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,status,expires_at{columns})
        VALUES(%s,%s,%s,%s,%s,%s,'d','v',%s,1,%s,%s,clock_timestamp()+%s::interval{values})""",
        (s.t, s.e.project, run, approval, OPERATOR, "d" * 64, s.e.epoch, required, status, expires))
    return approval


def containment_row(s, operation, *, minutes=5):
    approval, node = str(uuid4()), None if operation in ("kill", "clear") else s.e.node
    s.app.execute("""INSERT INTO inv.containment_approvals(tenant_id,approval_id,key,requester_id,requester_person_id,operation,
        node_id,expected_version,gate_version,recovery_epoch,reason_code,content_digest,request_hash,quarantine_evidence,created_at,expires_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,0,0,%s,'incident',%s,%s,%s,statement_timestamp(),statement_timestamp()+make_interval(mins=>%s))""",
        (s.t, approval, approval, OPERATOR, s.person, operation, node, s.e.epoch, "e" * 64, "f" * 64,
         "{}" if operation == "quarantine" else None, minutes))
    return approval


def opened(s, kind, ref):
    return s.app.execute("SELECT * FROM inv.open_single_request(%s,%s,%s)", (s.t, kind, ref)).fetchone()


def approve(s, request):
    single.pass_wait(s.owner, s.t, request)
    single.approve_single(s.app, s.t, request)


def challenge(s, request, *, subject=OPERATOR, client=CLIENT):
    hashed = single.nonce_hash()
    s.app.execute("SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (s.t, request, subject, client, hashed))
    return hashed


DECIDE = "SELECT * FROM inv.decide_single_request(%s,%s,%s,%s,%s,%s,%s,clock_timestamp()+%s::interval,%s)"


def decision(s, request, hashed, *, digest="d" * 64, subject=OPERATOR, client=CLIENT, shift="0", amr=("pwd", "otp")):
    return s.t, request, "approve", digest, subject, client, hashed, shift, list(amr)


def dispatch(s, approval):
    command = str(uuid4())
    with s.app.transaction():
        s.app.execute("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)",
                      (s.t, approval, command))
        s.app.execute("UPDATE inv.approval_requests SET status='dispatched' WHERE approval_id=%s", (approval,))
    return command


# --- the default stays ------------------------------------------------------------------

def test_existing_rows_keep_two_people_and_new_rows_take_the_current_mode(s):
    approval = run_row(s, required=2)
    row = s.app.execute("SELECT approval_mode,approval_mode_version FROM inv.approval_requests WHERE approval_id=%s",
                        (approval,)).fetchone()
    assert row == ("independent-two", 0)
    refused("SA083", s.app, "SELECT * FROM inv.open_single_request(%s,'run',%s)", (s.t, approval))
    refused("23514", s.app, "UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    with pytest.raises(psycopg.Error) as caught:
        run_row(s, columns=",approval_mode,approval_mode_version", values=",'single-operator',1")
    assert caught.value.sqlstate == "SA083"
    # Two-person containment still lasts at most five minutes, reopening included.
    with pytest.raises(psycopg.errors.CheckViolation):
        containment_row(s, "clear", minutes=20)


def test_a_mode_change_makes_an_unused_two_person_approval_unusable(s):
    approval = run_row(s, required=2, expires="1 second")
    for voter in ("alice", "bob"):
        s.app.execute("INSERT INTO inv.approval_nonces VALUES(%s,%s,%s,%s,clock_timestamp()+interval '1 minute',NULL)",
                      (s.t, approval, voter, "1" * 64))
        s.app.execute("INSERT INTO inv.approval_votes(tenant_id,approval_id,actor_id,decision,nonce_hash) VALUES(%s,%s,%s,'approve',%s)",
                      (s.t, approval, voter, "1" * 64))
    s.app.execute("UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    s.owner.execute("SELECT pg_sleep(1.1)")
    enable(s)
    with pytest.raises(psycopg.Error) as caught:
        dispatch(s, approval)
    assert caught.value.sqlstate == "SA083"


# --- who can change the mode ------------------------------------------------------------

def test_the_product_role_cannot_change_the_mode_or_write_any_record(s):
    enable(s)
    denied = "42501"
    refused(denied, s.app, "UPDATE inv.tenant_controls SET approval_mode='independent-two'")
    refused(denied, s.app, "UPDATE inv.tenant_controls SET approval_mode_version=9")
    refused(denied, s.app, "SELECT inv.close_admission(%s,'x','x')", (s.t,))
    refused(denied, s.app, "SELECT inv.record_bootstrap_closure(%s,%s,%s,'x')", (s.t, "a" * 64, "a" * 64))
    refused(denied, s.app, "SELECT inv.change_approval_mode(%s,'independent-two',1,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'x','x')", (s.t,))
    refused(denied, s.app, "SELECT inv.consume_single(%s,'run','x','x')", (s.t,))
    refused(denied, s.app, "SELECT * FROM inv.register_single_document(%s,'leaf-issuance',%s,'{}')", (s.t, str(uuid4())))
    refused(denied, s.app, "SELECT * FROM inv.consume_single_document(%s,'leaf-issuance',%s,'x','x')", (s.t, str(uuid4())))
    tables = [r[0] for r in s.owner.execute("""SELECT relname FROM pg_class WHERE relnamespace='inv'::regnamespace AND relkind='r'
        AND (relname LIKE 'single\\_%' OR relname IN ('approval_mode_changes','login_measurements','containment_suggestions',
             'admission_closures','bootstrap_closures')) ORDER BY 1""")]
    assert len(tables) == 11
    for table in tables:
        refused(denied, s.app, f"INSERT INTO inv.{table} SELECT * FROM inv.{table}")
        refused(denied, s.app, f"DELETE FROM inv.{table}")
        refused("23514", s.owner, f"TRUNCATE inv.{table} CASCADE")
    refused("23514", s.owner, "UPDATE inv.approval_mode_changes SET reason='other'")
    refused("23514", s.owner, "DELETE FROM inv.approval_mode_changes")


def test_enabling_needs_every_precondition(s):
    one = dict(subject=OPERATOR, person=s.person)
    def enabling(code, previous=0, **change):
        with pytest.raises(psycopg.Error) as caught:
            single.change_mode(s.owner, s.t, "single-operator", previous, **{**one, **good, **change})
        assert caught.value.sqlstate == code, str(caught.value)
    measurement, result = single.measure_login(s.owner, s.t, OPERATOR)
    good = dict(measurement=measurement, result=result)
    enabling("SA084")  # the first certificate path is still open
    s.owner.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'x')", (s.t, "b" * 64, "c" * 64))
    refused("SA084", s.owner, "SELECT inv.record_bootstrap_closure(%s,%s,%s,'x')", (s.t, "b" * 64, "d" * 64))
    enabling("SA083", previous=1)
    enabling("SA084", person=str(uuid4()))
    enabling("SA084", subject="stranger")
    enabling("SA084", result="0" * 64)
    failed = single.measure_login(s.owner, s.t, OPERATOR, amr=("pwd",))
    enabling("SA084", measurement=failed[0], result=failed[1])
    approval = run_row(s, required=2)
    enabling("SA084")  # an unused approval is still open
    s.app.execute("UPDATE inv.approval_requests SET status='expired' WHERE approval_id=%s", (approval,))
    assert single.change_mode(s.owner, s.t, "single-operator", 0, **one, **good) == 1
    assert restore(s) == 2
    enabling("SA084", previous=2)  # measured before the last change
    assert enable(s) == 3


def test_a_login_measurement_works_in_the_default_mode_and_approves_nothing(s):
    hashed = single.nonce_hash()
    measurement = s.app.execute("SELECT measurement_id FROM inv.start_login_measurement(%s,%s,%s,%s)",
                                (s.t, OPERATOR, CLIENT, hashed)).fetchone()[0]
    finish = "SELECT passed FROM inv.finish_login_measurement(%s,%s,%s,%s,%s,clock_timestamp(),ARRAY['pwd','otp'])"
    refused("SA084", s.app, finish, (s.t, measurement, OPERATOR, CLIENT, "0" * 64))
    refused("SA084", s.app, finish, (s.t, measurement, "other", CLIENT, hashed))
    refused("SA084", s.app, finish, (s.t, measurement, OPERATOR, "sv-portal", hashed))
    assert s.app.execute(finish, (s.t, measurement, OPERATOR, CLIENT, hashed)).fetchone()[0] is True
    refused("SA084", s.app, finish, (s.t, measurement, OPERATOR, CLIENT, hashed))
    assert s.app.execute("SELECT mode,version FROM inv.lock_approval_mode(%s)", (s.t,)).fetchone() == ("independent-two", 0)
    enable(s)
    request = opened(s, "run", run_row(s))[0]
    single.pass_wait(s.owner, s.t, request)
    challenge(s, request)
    refused("SA082", s.app, DECIDE, decision(s, request, hashed))


# --- waiting, login and decision --------------------------------------------------------

def test_a_run_is_approved_once_by_its_own_login_and_used_once(s):
    enable(s)
    approval = run_row(s)
    request, risk, *_ = opened(s, "run", approval)
    assert risk == "normal" and opened(s, "run", approval)[0] == request
    refused("SA081", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)",
            (s.t, request, OPERATOR, CLIENT, single.nonce_hash()))
    single.pass_wait(s.owner, s.t, request)
    first = challenge(s, request)
    second = challenge(s, request)
    for code, change in [("SA082", dict(hashed=first)), ("SA082", dict(shift="-10 minutes")), ("SA082", dict(shift="1 minute")),
                         ("SA082", dict(amr=("pwd",))), ("SA082", dict(amr=("mfa",))), ("SA082", dict(amr=("pwd", "sms"))),
                         ("SA082", dict(client="sv-portal")), ("SA084", dict(subject="alice")), ("SA084", dict(digest="0" * 64))]:
        refused(code, s.app, DECIDE, decision(s, request, **{"hashed": second, **change}))
    refused("SA084", s.app, "UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    s.app.execute(DECIDE, decision(s, request, second))
    refused("SA084", s.app, DECIDE, decision(s, request, second))
    s.app.execute("UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    command = dispatch(s, approval)
    proof = s.app.execute("SELECT decision,use_ref,used_now,digest FROM inv.single_use_proof(%s,'run',%s)", (s.t, approval)).fetchone()
    assert proof == ("approve", command, False, "d" * 64)
    assert s.app.execute("SELECT state,count(*) FROM inv.single_challenges GROUP BY 1 ORDER BY 1").fetchall() == [("replaced", 1), ("used", 1)]
    assert s.app.execute("SELECT self_requested FROM inv.single_decisions").fetchone()[0] is True


def test_one_login_cannot_approve_another_request_and_old_logins_do_not_count(s):
    enable(s)
    one, two = (opened(s, "run", run_row(s))[0] for _ in range(2))
    for request in (one, two):
        single.pass_wait(s.owner, s.t, request)
    auth = s.app.execute("SELECT date_trunc('second',clock_timestamp())").fetchone()[0]
    hashed = challenge(s, one)
    refused("SA082", s.app, DECIDE, decision(s, two, hashed))
    # A login in the same second as the challenge is older than it: seconds are all a token has.
    refused("SA082", s.app, "SELECT * FROM inv.decide_single_request(%s,%s,'approve',%s,%s,%s,%s,%s,ARRAY['pwd','otp'])",
            (s.t, one, "d" * 64, OPERATOR, CLIENT, hashed, auth))
    later = challenge(s, two)  # one open challenge per operator
    refused("SA082", s.app, DECIDE, decision(s, one, hashed))
    s.app.execute(DECIDE, decision(s, two, later))


def test_an_open_but_expired_challenge_or_request_is_refused(s):
    enable(s)
    request = opened(s, "run", run_row(s))[0]
    single.pass_wait(s.owner, s.t, request)
    hashed = challenge(s, request)
    s.owner.execute("SET session_replication_role=replica")
    s.owner.execute("UPDATE inv.single_challenges SET issued_at=issued_at-interval '1 second',expires_at=clock_timestamp()")
    s.owner.execute("SET session_replication_role=origin")
    refused("SA082", s.app, DECIDE, decision(s, request, hashed))
    hashed = challenge(s, request)
    s.owner.execute("SET session_replication_role=replica")
    s.owner.execute("UPDATE inv.single_requests SET expires_at=clock_timestamp() WHERE request_id=%s", (request,))
    s.owner.execute("SET session_replication_role=origin")
    refused("SA084", s.app, DECIDE, decision(s, request, hashed))


def test_two_simultaneous_decisions_or_uses_count_once(s):
    enable(s)
    approval = run_row(s)
    request = opened(s, "run", approval)[0]
    single.pass_wait(s.owner, s.t, request)
    hashed = challenge(s, request)
    def attempt(action):
        with psycopg.connect(s.e.runtime) as conn:
            single.tenant_scope(conn, s.t)
            try:
                action(conn)
                return "ok"
            except psycopg.Error as error:
                return error.sqlstate
    def both(action):
        with ThreadPoolExecutor(2) as pool:
            return sorted(pool.map(attempt, [action] * 2))
    assert both(lambda c: c.execute(DECIDE, decision(s, request, hashed)))[1] == "ok"
    assert s.app.execute("SELECT count(*) FROM inv.single_decisions").fetchone()[0] == 1
    s.app.execute("UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    def use(conn):
        conn.execute("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)", (s.t, approval, str(uuid4())))
        conn.execute("UPDATE inv.approval_requests SET status='dispatched' WHERE approval_id=%s", (approval,))
    assert both(use)[1] == "ok"
    assert s.app.execute("SELECT count(*) FROM inv.single_uses").fetchone()[0] == 1


def test_votes_and_single_decisions_never_mix(s):
    enable(s)
    approval, kill = run_row(s), containment_row(s, "kill")
    opened(s, "run", approval)
    s.app.execute("INSERT INTO inv.approval_nonces VALUES(%s,%s,'alice',%s,clock_timestamp()+interval '1 minute',NULL)",
                  (s.t, approval, "1" * 64))
    refused("SA084", s.app, "INSERT INTO inv.approval_votes(tenant_id,approval_id,actor_id,decision,nonce_hash) VALUES(%s,%s,'alice','approve',%s)",
            (s.t, approval, "1" * 64))
    refused("SA084", s.app, """INSERT INTO inv.containment_votes(tenant_id,approval_id,actor_id,person_id,key,decision,request_hash)
        VALUES(%s,%s,'alice',%s,'k','approve','h')""", (s.t, kill, str(uuid4())))
    for change in (dict(required=2), dict(status="approved"), dict(status="dispatched")):
        with pytest.raises(psycopg.Error) as caught:
            run_row(s, **change)
        assert caught.value.sqlstate == "SA084"
    with pytest.raises(psycopg.Error) as caught:
        opened(s, "run", run_row(s, expires="2 minutes"))
    assert caught.value.sqlstate == "SA084"


@pytest.mark.parametrize("revoke", [
    "UPDATE inv.project_grants SET can_approve=false WHERE subject_id='owner'",
    "UPDATE inv.project_grants SET enabled=false WHERE subject_id='owner'",
    "UPDATE inv.operator_grants SET enabled=false WHERE subject_id='owner'",
])
def test_a_permission_taken_back_after_approval_stops_the_run(s, revoke):
    enable(s)
    approval = run_row(s)
    approve(s, opened(s, "run", approval)[0])
    s.app.execute("UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    s.owner.execute(revoke)
    with pytest.raises(psycopg.Error) as caught:
        dispatch(s, approval)
    assert caught.value.sqlstate == "SA084"


def git_row(s):
    """A real table row whose checkout parent is not part of this rule."""
    operation = str(uuid4())
    run = s.e.runs.create(s.t, s.e.project)["runId"]
    s.owner.execute("ALTER TABLE inv.git_operations DROP CONSTRAINT IF EXISTS git_operations_tenant_id_checkout_id_fkey")
    s.app.execute("""INSERT INTO inv.git_operations(tenant_id,operation_id,project_id,run_id,checkout_id,key,requester_id,
        requester_person_id,recovery_epoch,gate_version,request_hash,content_digest,remote_scope,payload,snapshot,created_at,expires_at)
        SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,0,'h',%s,%s,'{}','x',t,t+interval '5 minutes' FROM clock_timestamp() t""",
        (s.t, operation, s.e.project, run, str(uuid4()), operation, OPERATOR, s.person, s.e.epoch, "d" * 64,
         hashlib.sha256(operation.encode()).hexdigest()))
    return operation


@pytest.fixture
def git(s):
    yield lambda: git_row(s)
    with s.owner.transaction():
        s.owner.execute("SET LOCAL session_replication_role=replica")
        s.owner.execute("DELETE FROM inv.git_operations WHERE tenant_id=%s", (s.t,))
    s.owner.execute("""ALTER TABLE inv.git_operations ADD CONSTRAINT git_operations_tenant_id_checkout_id_fkey
        FOREIGN KEY(tenant_id,checkout_id) REFERENCES inv.workspace_checkouts""")


def test_git_needs_both_permissions_and_keeps_its_result_after_a_mode_change(s, git):
    enable(s)
    send = "UPDATE inv.git_operations SET phase='dispatched' WHERE operation_id=%s"
    for table, column in (("operator_grants", "can_approve"), ("project_grants", "can_approve")):
        operation = git()
        approve(s, opened(s, "git", operation)[0])
        s.owner.execute(f"UPDATE inv.{table} SET {column}=false WHERE subject_id=%s AND tenant_id=%s", (OPERATOR, s.t))
        refused("SA084", s.app, send, (operation,))
        s.owner.execute(f"UPDATE inv.{table} SET {column}=true WHERE subject_id=%s AND tenant_id=%s", (OPERATOR, s.t))
    pushed, pulled, unapproved = git(), git(), git()
    for operation in (pushed, pulled):
        approve(s, opened(s, "git", operation)[0])
    done = "UPDATE inv.git_operations SET phase='completed',result='{}' WHERE operation_id=%s"
    refused("SA084", s.app, done, (unapproved,))
    s.app.execute(done, (pulled,))
    s.app.execute(send, (pushed,))
    restore(s)
    s.app.execute(done, (pushed,))
    assert s.app.execute("SELECT count(*) FROM inv.single_uses").fetchone()[0] == 2


# --- containment ------------------------------------------------------------------------

def consume(s, approval, operation):
    request = str(uuid4())
    s.app.execute("""INSERT INTO inv.containment_requests(tenant_id,operation,key,request_id,subject_id,node_id,reason_code,request_hash)
        VALUES(%s,%s,%s,%s,%s,%s,'incident',%s)""",
        (s.t, operation, request, request, OPERATOR, None if operation in ("kill", "clear") else s.e.node, "f" * 64))
    s.app.execute("UPDATE inv.containment_approvals SET status='consumed',consumed_request_id=%s WHERE approval_id=%s", (request, approval))
    return request


PROTECT = "SELECT * FROM inv.decide_single_request(%s,%s,'protective',%s,%s,NULL,NULL,NULL,NULL)"


@pytest.mark.parametrize("operation", ["kill", "drain", "quarantine"])
def test_protection_applies_at_once_without_a_new_login(s, operation):
    enable(s)
    approval = containment_row(s, operation)
    with s.app.transaction():
        request, risk, *_ = opened(s, "containment", approval)
        assert risk == "protective"
        s.app.execute(PROTECT, (s.t, request, "e" * 64, OPERATOR))
        s.app.execute("UPDATE inv.containment_approvals SET status='approved' WHERE approval_id=%s", (approval,))
        used = consume(s, approval, operation)
        proof = s.app.execute("SELECT decision,use_ref,used_now FROM inv.single_use_proof(%s,'containment',%s)", (s.t, approval)).fetchone()
        assert proof == ("protective", used, True)
    refused("SA084", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (s.t, request, OPERATOR, CLIENT, single.nonce_hash()))


@pytest.mark.parametrize("operation", ["clear", "resume"])
def test_reopening_waits_ten_minutes_and_cannot_pass_as_protection(s, operation):
    enable(s)
    with pytest.raises(psycopg.Error):
        opened(s, "containment", containment_row(s, operation, minutes=5))
    approval = containment_row(s, operation, minutes=20)
    request, risk, _, not_before, _ = opened(s, "containment", approval)
    assert risk == "high"
    assert s.app.execute("SELECT %s-clock_timestamp()>interval '9 minutes 50 seconds'", (not_before,)).fetchone()[0]
    refused("SA084", s.app, PROTECT, (s.t, request, "e" * 64, OPERATOR))
    refused("SA081", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (s.t, request, OPERATOR, CLIENT, single.nonce_hash()))
    s.owner.execute("UPDATE inv.operator_grants SET can_resume=false WHERE tenant_id=%s", (s.t,))
    single.pass_wait(s.owner, s.t, request)
    refused("SA084", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (s.t, request, OPERATOR, CLIENT, single.nonce_hash()))
    s.owner.execute("UPDATE inv.operator_grants SET can_resume=true WHERE tenant_id=%s", (s.t,))
    approve(s, request)
    s.app.execute("UPDATE inv.containment_approvals SET status='approved' WHERE approval_id=%s", (approval,))
    consume(s, approval, operation)


def test_an_automated_suggestion_changes_nothing(s):
    identity = str(uuid4())
    query = "SELECT suggestion_id,created_at FROM inv.suggest_containment(%s,%s,%s,'kill',NULL,%s)"
    before = s.app.execute("SELECT kill_switch,version FROM inv.tenant_controls").fetchone()
    first = s.app.execute(query, (s.t, identity, OPERATOR, "incident")).fetchone()
    assert s.app.execute(query, (s.t, identity, OPERATOR, "incident")).fetchone() == first
    refused("SA084", s.app, query, (s.t, identity, OPERATOR, "maintenance"))
    refused("SA084", s.app, query, (s.t, str(uuid4()), "nobody", "incident"))
    assert s.app.execute("SELECT kill_switch,version FROM inv.tenant_controls").fetchone() == before


def test_close_admission_only_closes_and_only_outside_the_healthy_default(s):
    close = "SELECT inv.close_admission(%s,'lost phone','installer')"
    refused("SA084", s.owner, close, (s.t,))
    enable(s)
    assert s.owner.execute(close, (s.t,)).fetchone()[0] == 1
    assert s.owner.execute(close, (s.t,)).fetchone()[0] == 1
    assert s.app.execute("SELECT kill_switch,version FROM inv.tenant_controls").fetchone() == (True, 1)
    assert s.app.execute("SELECT count(*) FROM inv.containment_approvals").fetchone()[0] == 0


def test_a_broken_history_refuses_new_approvals_and_keeps_the_block(s):
    enable(s)
    approval = run_row(s)
    request = opened(s, "run", approval)[0]
    s.owner.execute("SELECT inv.close_admission(%s,'x','installer')", (s.t,))
    s.owner.execute("SET session_replication_role=replica")
    s.owner.execute("UPDATE inv.tenant_controls SET approval_mode='independent-two' WHERE tenant_id=%s", (s.t,))
    s.owner.execute("SET session_replication_role=origin")
    with pytest.raises(psycopg.Error) as caught:
        containment_row(s, "kill")
    assert caught.value.sqlstate == "SA085"
    refused("SA085", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)", (s.t, request, OPERATOR, CLIENT, single.nonce_hash()))
    with pytest.raises(psycopg.Error) as caught:
        restore(s)
    assert caught.value.sqlstate == "SA085"
    assert s.app.execute("SELECT kill_switch FROM inv.tenant_controls").fetchone()[0] is True
    s.owner.execute("SELECT inv.close_admission(%s,'x','installer')", (s.t,))


# --- the common lock --------------------------------------------------------------------

@pytest.mark.parametrize("first", ["change", "use"])
def test_a_mode_change_and_a_use_take_turns(s, first):
    enable(s)
    approval = run_row(s)
    approve(s, opened(s, "run", approval)[0])
    s.app.execute("UPDATE inv.approval_requests SET status='approved' WHERE approval_id=%s", (approval,))
    def use(conn):
        conn.execute("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)", (s.t, approval, str(uuid4())))
        conn.execute("UPDATE inv.approval_requests SET status='dispatched' WHERE approval_id=%s", (approval,))
    def change(conn):
        single.change_mode(conn, s.t, "independent-two", 1)
    steps = {"use": (s.e.runtime, use), "change": (s.e.owner, change)}
    second = "use" if first == "change" else "change"
    with psycopg.connect(steps[first][0]) as holder, ThreadPoolExecutor(1) as pool:
        single.tenant_scope(holder, s.t)
        steps[first][1](holder)
        def waiting():
            with psycopg.connect(steps[second][0]) as conn:
                single.tenant_scope(conn, s.t)
                steps[second][1](conn)
        pending = pool.submit(waiting)
        for _ in range(100):  # the second one really waits for the first one's row lock
            if s.owner.execute("""SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                    AND wait_event_type='Lock'""").fetchone()[0]:
                break
            s.owner.execute("SELECT pg_sleep(0.05)")
        else:
            pytest.fail("the second transaction never waited")
        holder.commit()
        if first == "change":
            with pytest.raises(psycopg.Error) as caught:
                pending.result(timeout=20)
            assert caught.value.sqlstate == "SA083"
        else:
            pending.result(timeout=20)
    used = s.app.execute("SELECT count(*) FROM inv.single_uses").fetchone()[0]
    assert used == (0 if first == "change" else 1)


# --- documents --------------------------------------------------------------------------

def document(s, purpose, operation, version=1, **extra):
    field = "authorization" if purpose.startswith("node-") else "operation"
    return json.dumps({"tenant": s.t, field: operation, "approvalMode": "single-operator", "approvalModeVersion": version,
                       **extra}, sort_keys=True, separators=(",", ":")).encode()


REGISTER = "SELECT request_id,sha256 FROM inv.register_single_document(%s,%s,%s,%s)"
CONSUME = "SELECT * FROM inv.consume_single_document(%s,%s,%s,%s,%s)"


def departure(conn, s, operation, approval, signatures="{}"):
    conn.execute("""INSERT INTO inv.renewal_departures(authorization_id,tenant,epoch,batch_sha,original_commit,removed_node,
        revoked_version,generation,previous_sha,approval,signatures,approval_sha,applied_at)
        VALUES(%s,%s,%s,%s,%s,%s,2,1,NULL,%s,%s,%s,clock_timestamp())""",
        (operation, s.t, s.e.epoch, "1" * 64, "2" * 64, s.e.node, approval, signatures, hashlib.sha256(approval).hexdigest()))


def test_a_document_is_approved_used_once_and_tied_to_its_work(s):
    operation = str(uuid4())
    raw = document(s, "node-departure", operation)
    refused("SA083", s.owner, REGISTER, (s.t, "node-departure", operation, raw))
    enable(s)
    refused("SA083", s.owner, REGISTER, (s.t, "node-departure", operation, document(s, "node-departure", operation, 2)))
    for written in (b"1.0", b"1e0"):
        same_number = raw.replace(b'"approvalModeVersion":1', b'"approvalModeVersion":' + written)
        assert same_number != raw
        refused("SA083", s.owner, REGISTER, (s.t, "node-departure", operation, same_number))
    refused("SA084", s.owner, REGISTER, (s.t, "node-departure", operation, raw.replace(b'Version":1', b'Version":"1"')))
    refused("SA084", s.owner, REGISTER, (s.t, "node-departure", str(uuid4()), raw))
    refused("SA084", s.owner, REGISTER, (s.t, "founding-begin", operation, raw))
    request, sha = s.owner.execute(REGISTER, (s.t, "node-departure", operation, raw)).fetchone()
    assert sha == hashlib.sha256(raw).hexdigest()
    refused("SA084", s.owner, CONSUME, (s.t, "node-departure", operation, sha, operation))
    approve(s, request)
    for wrong in (sha, str(uuid4())):
        refused("SA084", s.owner, CONSUME, (s.t, "node-departure", operation, sha, wrong))
    refused("SA084", s.owner, CONSUME, (s.t, "node-departure", operation, "0" * 64, operation))
    refused("SA084", s.owner, CONSUME, (s.t, "node-withdrawal", operation, sha, operation))
    refused("SA084", s.owner, CONSUME, (s.t, "node-departure", operation, sha, operation))  # used without its work row
    with pytest.raises(psycopg.Error) as caught, s.owner.transaction():
        departure(s.owner, s, operation, raw)  # work without a use
    assert caught.value.sqlstate == "SA084"
    with pytest.raises(psycopg.Error) as caught, s.owner.transaction():
        s.owner.execute(CONSUME, (s.t, "node-departure", operation, sha, operation))
        departure(s.owner, s, operation, raw, signatures='{"requester":"x"}')
    assert caught.value.sqlstate == "SA084"
    with s.owner.transaction():
        s.owner.execute(CONSUME, (s.t, "node-departure", operation, sha, operation))
        departure(s.owner, s, operation, raw)
    assert s.owner.execute("SELECT work_table FROM inv.single_document_works").fetchone()[0] == "inv.renewal_departures"
    refused("SA084", s.owner, CONSUME, (s.t, "node-departure", operation, sha, operation))


def test_an_issuance_plan_is_used_without_a_work_row_but_only_once(s):
    enable(s)
    operation = str(uuid4())
    raw = document(s, "leaf-issuance", operation)
    request, sha = s.owner.execute(REGISTER, (s.t, "leaf-issuance", operation, raw)).fetchone()
    approve(s, request)
    for wrong in (operation, "0" * 64, sha.upper(), "", None):
        refused("SA084", s.owner, CONSUME, (s.t, "leaf-issuance", operation, sha, wrong))
    s.owner.execute(CONSUME, (s.t, "leaf-issuance", operation, sha, sha))
    refused("SA084", s.owner, CONSUME, (s.t, "leaf-issuance", operation, sha, sha))
    restore(s)  # the proof is history: it stays readable
    assert s.owner.execute("SELECT approval_mode_version,use_ref FROM inv.single_use_proof(%s,'document',%s)",
                           (s.t, "leaf-issuance/" + operation)).fetchone() == (1, sha)


def test_two_person_departure_documents_work_only_in_the_default_mode(s):
    for approval in (b"{}", b'{"approvalModeVersion":0}'):
        with s.owner.transaction(force_rollback=True):
            departure(s.owner, s, str(uuid4()), approval)
    for approval in (b'{"approvalModeVersion":0.0}', b'{"approvalModeVersion":"0"}', b'{"approvalModeVersion":null}'):
        with pytest.raises(psycopg.Error) as caught, s.owner.transaction():
            departure(s.owner, s, str(uuid4()), approval)
        assert caught.value.sqlstate == "SA083"
    enable(s)
    with pytest.raises(psycopg.Error) as caught, s.owner.transaction():
        departure(s.owner, s, str(uuid4()), b"{}")
    assert caught.value.sqlstate == "SA083"


def test_another_tenant_sees_and_decides_nothing(s):
    enable(s)
    approval = run_row(s)
    request = opened(s, "run", approval)[0]
    single.tenant_scope(s.app, s.e.other)
    refused("SA084", s.app, "SELECT * FROM inv.lock_approval_mode(%s)", (s.t,))
    refused("SA084", s.app, "SELECT * FROM inv.single_use_proof(%s,'run',%s)", (s.t, approval))
    refused("SA084", s.app, "SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)",
            (s.e.other, request, OPERATOR, CLIENT, single.nonce_hash()))
    assert s.app.execute("SELECT count(*) FROM inv.single_requests").fetchone()[0] == 0


# --- folder offers ----------------------------------------------------------------------

@pytest.fixture
def folder(s):
    """A catalogue node and its person, with one folder still waiting to be activated."""
    user, node = new_id("usr"), s.e.node
    s.owner.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'synthetic') ON CONFLICT DO NOTHING",
                    (s.t, "t" + s.t[:8]))
    s.owner.execute("""INSERT INTO public.users(user_id,tenant_id,external_subject,email,display_name,status)
        VALUES(%s,%s,%s,%s,'synthetic','active')""", (user, s.t, user, user + "@example.invalid"))
    s.owner.execute("""INSERT INTO public.nodes(node_id,tenant_id,hostname,os_type,os_version,agent_version,status,enrolled_at,
        heartbeat_sequence,version) VALUES(%s,%s,%s,'linux','test','test','active',now(),0,1)""", (node, s.t, node))
    def offer(conn, status="pending"):
        key = new_id("stc")
        conn.execute("""INSERT INTO public.storage_contributions(contribution_id,tenant_id,node_id,declared_path,normalized_path,
            mode,status,registered_by_user_id) VALUES(%s,%s,%s,%s,%s,'read_only',%s,%s)""",
            (key, s.t, node, "/" + key, "/" + key, status, user))
        return key
    with psycopg.connect(s.e.owner, autocommit=True) as web:
        web.execute("SET ROLE inv_app")
        single.tenant_scope(web, s.t)
        web.execute("SELECT set_config('inv.user_id',%s,false)", (user,))
        yield SimpleNamespace(web=web, offer=offer)


ACTIVATE = "UPDATE public.storage_contributions SET status='active' WHERE contribution_id=%s"


def test_offering_a_folder_needs_two_people_but_reading_and_withdrawing_do_not(s, folder):
    active, waiting = folder.offer(folder.web), folder.offer(folder.web)
    folder.web.execute(ACTIVATE, (active,))
    enable(s)
    with pytest.raises(psycopg.Error) as caught:
        folder.offer(folder.web)
    assert caught.value.sqlstate == "SA084"
    refused("SA084", folder.web, ACTIVATE, (waiting,))
    assert folder.web.execute("SELECT count(*) FROM public.storage_contributions").fetchone()[0] == 2
    folder.web.execute("UPDATE public.storage_contributions SET available_bytes=1 WHERE contribution_id=%s", (active,))
    for key in (active, waiting):
        folder.web.execute("UPDATE public.storage_contributions SET status='revoked',revoked_at=now() WHERE contribution_id=%s", (key,))
    restore(s)
    folder.web.execute(ACTIVATE, (folder.offer(folder.web),))


def test_a_tenant_without_an_execution_kernel_still_offers_and_activates(s):
    """No mode row exists for such a tenant, so the guard must not read one."""
    tenant, user, node, key = str(uuid4()), new_id("usr"), new_id("nod"), new_id("stc")
    s.owner.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,%s,'synthetic')", (tenant, "t" + tenant[:8]))
    s.owner.execute("""INSERT INTO public.users(user_id,tenant_id,external_subject,email,display_name,status)
        VALUES(%s,%s,%s,%s,'synthetic','active')""", (user, tenant, user, user + "@example.invalid"))
    s.owner.execute("""INSERT INTO public.nodes(node_id,tenant_id,hostname,os_type,os_version,agent_version,status,enrolled_at,
        heartbeat_sequence,version) VALUES(%s,%s,%s,'linux','test','test','active',now(),0,1)""", (node, tenant, node))
    assert s.owner.execute("SELECT count(*) FROM inv.tenants WHERE tenant_id=%s", (tenant,)).fetchone()[0] == 0
    with psycopg.connect(s.e.owner, autocommit=True) as web:
        web.execute("SET ROLE inv_app")
        single.tenant_scope(web, tenant)
        web.execute("SELECT set_config('inv.user_id',%s,false)", (user,))
        web.execute("""INSERT INTO public.storage_contributions(contribution_id,tenant_id,node_id,declared_path,normalized_path,
            mode,status,registered_by_user_id) VALUES(%s,%s,%s,'/a','/a','read_only','pending',%s)""", (key, tenant, node, user))
        assert web.execute(ACTIVATE, (key,)).rowcount == 1


def wait_for_a_lock(s):
    for _ in range(100):
        if s.owner.execute("""SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                AND wait_event_type='Lock'""").fetchone()[0]:
            return
        s.owner.execute("SELECT pg_sleep(0.05)")
    pytest.fail("nothing ever waited")


def test_a_late_activation_after_the_caller_gave_up_meets_the_new_mode(s, folder):
    waiting = folder.offer(folder.web)
    with psycopg.connect(s.e.owner) as caller:
        single.tenant_scope(caller, s.t)
        caller.execute("SELECT * FROM inv.lock_approval_mode(%s)", (s.t,))
        with folder.web.transaction():  # the server's own transaction is already running
            folder.web.execute("SELECT 1 FROM public.storage_contributions WHERE contribution_id=%s FOR UPDATE", (waiting,))
            caller.rollback()  # the caller timed out and let go of the mode
            enable(s)
            with pytest.raises(psycopg.Error) as caught, folder.web.transaction():
                folder.web.execute(ACTIVATE, (waiting,))
            assert caught.value.sqlstate == "SA084"
    assert folder.web.execute("SELECT status FROM public.storage_contributions WHERE contribution_id=%s", (waiting,)).fetchone()[0] == "pending"


@pytest.mark.parametrize("first", ["change", "activate"])
def test_a_mode_change_and_an_activation_take_turns(s, folder, first):
    enable(s)
    restore(s)
    waiting = folder.offer(folder.web)
    measurement, result = single.measure_login(s.owner, s.t, OPERATOR)
    def change(conn):
        single.change_mode(conn, s.t, "single-operator", 2, subject=OPERATOR, person=s.person, measurement=measurement, result=result)
    with psycopg.connect(s.e.owner) as changer, ThreadPoolExecutor(1) as pool:
        if first == "change":
            change(changer)
            late = pool.submit(folder.web.execute, ACTIVATE, (waiting,))
            wait_for_a_lock(s)
            changer.commit()
            with pytest.raises(psycopg.Error) as caught:
                late.result(timeout=20)
            assert caught.value.sqlstate == "SA084"
        else:
            with psycopg.connect(s.e.owner) as caller:
                single.tenant_scope(caller, s.t)
                caller.execute("SELECT * FROM inv.lock_approval_mode(%s)", (s.t,))
                late = pool.submit(change, changer)
                wait_for_a_lock(s)
                # The caller's request goes through while the change waits for the caller.
                folder.web.execute("SET statement_timeout='5s'")
                folder.web.execute(ACTIVATE, (waiting,))
                caller.rollback()
            late.result(timeout=20)
            changer.commit()
    status = folder.web.execute("SELECT status FROM public.storage_contributions WHERE contribution_id=%s", (waiting,)).fetchone()[0]
    assert status == ("pending" if first == "change" else "active")
