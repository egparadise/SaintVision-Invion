"""Promises that inv.execution_sessions keeps by itself (0075, ADR-101)."""

from uuid import uuid4

import psycopg
from psycopg import errors
import pytest

from inv.long_run_gate import LongRunGate
from db_integrity import suspended_triggers
from test_approvals import approval  # noqa: F401 -- fixture
from test_dispatch_queue import queued
from test_slo_observations_real_pg import alembic
from test_tool_admission import gateway  # noqa: F401 -- fixture

pytestmark = pytest.mark.postgres
FIRST = """renewal_key_id='0123456789abcdef',last_sequence=1,last_issued_at=clock_timestamp(),
 last_not_after=clock_timestamp()+interval '45 seconds',first_not_after=clock_timestamp()+interval '45 seconds',
 total_not_after=start_before+interval '100 seconds',next_renew_at=clock_timestamp()+interval '10 seconds'"""
NEXT = """last_sequence=last_sequence+1,last_issued_at=clock_timestamp(),
 last_not_after=clock_timestamp()+interval '46 seconds'"""
ACK = "acked_sequence=1,acked_at=clock_timestamp(),node_state='running'"


def forget_sessions(env):
    """0075 refuses to downgrade over any session or gate audit, and later tests downgrade this shared database."""
    with psycopg.connect(env.owner) as conn, suspended_triggers(conn, "inv.execution_sessions", "session_guard"):
        conn.execute("DELETE FROM inv.execution_sessions WHERE tenant_id=%s", (env.tenant,))
        conn.execute("DELETE FROM inv.long_run_gate_audit WHERE tenant_id=%s", (env.tenant,))
        conn.execute("DELETE FROM inv.node_execution_limits WHERE tenant_id=%s", (env.tenant,))


@pytest.fixture
def session(gateway):  # noqa: F811
    a = gateway
    queued(a)
    a.command_id = a.command["commandId"]
    with a.e.db.transaction(a.e.tenant) as conn:
        conn.execute(
            """INSERT INTO inv.execution_sessions(tenant_id,project_id,run_id,node_id,command_id,instance_id,
              permit_digest,start_before,timeout_seconds,lease_window_seconds)
            SELECT tenant_id,project_id,run_id,node_id,command_id,%s,%s,not_after,90,50
              FROM inv.tool_claims WHERE command_id=%s""",
            (uuid4(), "a" * 64, a.command_id),
        )
    yield a
    forget_sessions(a.e)


def change(a, assignment, *, tenant=None):
    # One instant for every clock_timestamp() of the statement, as the store passes it.
    with a.e.db.transaction(tenant or a.e.tenant) as conn:
        now = conn.execute("SELECT clock_timestamp()::text AS now").fetchone()["now"]
        return conn.execute(
            f"UPDATE inv.execution_sessions SET {assignment.replace('clock_timestamp()', '%(now)s::timestamptz')} "
            "WHERE command_id=%(command)s",
            {"now": now, "command": a.command_id},
        ).rowcount


def refused(a, assignment, error=errors.CheckViolation):
    with pytest.raises(error):
        change(a, assignment)


def test_renewals_count_up_by_one_after_the_first_was_confirmed(session):
    a = session
    change(a, FIRST)
    refused(a, NEXT)  # sequence 1 is not confirmed yet
    change(a, ACK)
    change(a, NEXT)
    refused(a, NEXT.replace("last_sequence+1", "last_sequence+2"))
    refused(a, "last_not_after=last_not_after+interval '1 second'")
    refused(a, "acked_sequence=0,acked_at=NULL")


@pytest.mark.parametrize(
    "broken",
    [
        ("interval '45 seconds'", "interval '51 seconds'"),  # window
        ("interval '100 seconds'", "interval '121 seconds'"),  # 90 approved + 30 to prepare
        ("interval '100 seconds'", "interval '-1 day'"),
        ("last_issued_at=clock_timestamp()", "last_issued_at=clock_timestamp()+interval '1 minute'"),
        ("last_sequence=1", "last_sequence=2"),
        ("renewal_key_id='0123456789abcdef',", ""),
    ],
)
def test_the_first_renewal_stays_inside_the_admission(session, broken):
    refused(session, FIRST.replace(*broken))
    assert change(session, FIRST) == 1


def test_identity_total_and_outcome_never_change(session):
    a = session
    change(a, FIRST)
    change(a, ACK + ",container_id='" + "b" * 64 + "'")
    for assignment in (
        "total_not_after=total_not_after+interval '1 second'",
        "renewal_key_id='fedcba9876543210'",
        "container_id='" + "c" * 64 + "'",
        "node_state='stopped'",  # no physical receipt
    ):
        refused(a, assignment)
    refused(a, "timeout_seconds=93600", errors.InsufficientPrivilege)
    refused(a, "instance_id=gen_random_uuid()", errors.InsufficientPrivilege)
    change(a, "ended_reason='authority_lost'")
    refused(a, "ended_reason='settled'")
    refused(a, NEXT)
    with a.e.db.transaction(a.e.tenant) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute("DELETE FROM inv.execution_sessions")


def test_a_late_first_confirmation_cannot_revive_the_admission(session):
    a = session
    change(a, FIRST)
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.execution_sessions", "session_guard"):
        conn.execute(
            """UPDATE inv.execution_sessions SET last_issued_at=now()-interval '50 seconds',
            first_not_after=now()-interval '1 second',last_not_after=now()-interval '1 second'"""
        )
    refused(a, ACK)
    refused(a, NEXT)
    change(a, "node_state='running',observed_at=clock_timestamp()")  # what was seen may still be recorded


def test_no_renewal_after_the_delivery_ended_or_admission_closed(session):
    a = session
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.execution_sessions", "session_guard"):
        conn.execute("UPDATE inv.execution_sessions SET start_before=now()-interval '1 second'")
    refused(a, FIRST)


def test_another_tenant_and_the_runtime_role_cannot_widen_anything(session):
    a = session
    assert change(a, FIRST, tenant=a.e.other) == 0
    with a.e.db.transaction(a.e.tenant) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            "INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by) "
            "SELECT tenant_id,node_id,2,64,'worker' FROM inv.nodes"
        )


def test_operator_limits_are_bounded_and_the_redeploy_gate_starts_open(session):
    a = session
    with psycopg.connect(a.e.owner) as conn:
        for protocol, count in ((2, 65), (1, 2), (3, 1), (2, 0)):
            with pytest.raises(errors.CheckViolation), conn.transaction():
                conn.execute(
                    "INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by) "
                    "SELECT tenant_id,node_id,%s,%s,'operator' FROM inv.nodes",
                    (protocol, count),
                )
    with a.e.db.transaction(a.e.tenant) as conn:
        assert conn.execute("SELECT long_run_closed FROM inv.tenant_controls").fetchone() == {
            "long_run_closed": False
        }


def structure(env):
    with psycopg.connect(env.owner) as conn:
        return conn.execute(
            """SELECT to_regclass('inv.execution_sessions') IS NOT NULL,
            to_regclass('inv.node_execution_limits') IS NOT NULL,
            to_regclass('inv.long_run_gate_audit') IS NOT NULL,
            to_regprocedure('inv.guard_execution_session()') IS NOT NULL,
            (SELECT count(*) FROM information_schema.columns WHERE table_schema='inv'
              AND table_name='tenant_controls' AND column_name LIKE 'long\\_run\\_%')"""
        ).fetchone()


# Its own database: later revisions refuse to downgrade over other tests' rows.
@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="session")
def test_downgrade_removes_only_empty_structures_and_refuses_over_a_session(session):
    a = session
    whole = structure(a.e)
    assert whole == (True, True, True, True, 5)
    with pytest.raises(AssertionError, match="Alembic failed"):
        alembic(a.e, "downgrade", "0074_device_withdrawal")
    assert structure(a.e) == whole
    with a.e.db.transaction(a.e.tenant) as conn:
        assert conn.execute("SELECT count(*) AS n FROM inv.execution_sessions").fetchone()["n"] == 1
    forget_sessions(a.e)
    LongRunGate(a.e.db).close(a.e.tenant, "operator")
    with pytest.raises(AssertionError, match="Alembic failed"):
        alembic(a.e, "downgrade", "0074_device_withdrawal")
    assert structure(a.e) == whole
    with a.e.db.transaction(a.e.tenant) as conn:
        assert conn.execute("SELECT count(*) AS n FROM inv.long_run_gate_audit").fetchone()["n"] == 1
    forget_sessions(a.e)
    try:
        alembic(a.e, "downgrade", "0074_device_withdrawal")
        assert structure(a.e) == (False, False, False, False, 0)
    finally:
        alembic(a.e, "upgrade", "head")
    assert structure(a.e) == whole
