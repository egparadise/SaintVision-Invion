"""0072 against real PostgreSQL: correlation, stop clock, reader isolation, rollback."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
import pytest

from inv.ids import new_id
from inv.node_execution import NodeReceiptStore
from inv.reservations import reclaim_unclaimed
from inv.runs import event, lock_run
from inv.tracing import bound_trace, current_trace_id
from test_approvals import approval  # noqa: F401 -- fixture
from test_control_api import api  # noqa: F401 -- fixture
from test_tool_admission import claim, gateway  # noqa: F401 -- fixture

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
TRACE = "1234567890abcdef1234567890abcdef"
VIEWS = ("slo_runs", "slo_run_events", "slo_executions", "slo_cancellations")


@contextmanager
def reader_login(env, tenant, *, name=None):
    """An operator-provisioned LOGIN whose name fixes the only tenant it may read."""
    name = name or "inv_slo_" + tenant.replace("-", "")
    password = uuid4().hex
    role = sql.Identifier(name)
    with psycopg.connect(env.owner, autocommit=True) as owner:
        owner.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
            role, sql.Literal(password)))
        try:
            owner.execute(sql.SQL("GRANT inv_slo_reader TO {}").format(role))
            owner.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role))
            yield make_conninfo(env.owner, user=name, password=password)
        finally:
            owner.execute(sql.SQL("DROP ROLE {}").format(role))


def read(dsn, query, *, tenant=None, params=()):
    with psycopg.connect(dsn) as conn:
        if tenant is not None:
            conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (tenant,))
        return conn.execute(query, params).fetchall()


def column(env, table, name, run_id):
    with psycopg.connect(env.owner) as conn:
        return [row[0] for row in conn.execute(
            sql.SQL("SELECT {} FROM inv.{} WHERE run_id=%s").format(
                sql.Identifier(name), sql.Identifier(table)), (run_id,)).fetchall()]


def other_tenant_run(env):
    project = new_id("prj")
    with psycopg.connect(env.owner) as conn:
        conn.execute("INSERT INTO inv.projects VALUES (%s,%s)", (env.other, project))
        conn.execute(
            "INSERT INTO inv.tenant_controls(tenant_id) VALUES (%s) ON CONFLICT DO NOTHING", (env.other,))
    with bound_trace("f" * 32):
        run = env.runs.create(env.other, project)
        with env.db.transaction(env.other) as conn:
            event(conn, env.other, run["runId"], "inv.run.cancel_requested", {"runId": run["runId"]})
    return run["runId"]


# ------------------------------------------------------------------ correlation


def test_http_trace_reaches_the_run_and_its_events_without_changing_the_answer(api):  # noqa: F811
    parent = f"00-{TRACE}-1234567890abcdef-01"
    created = api.client.post(api.url + "/runs", json={}, headers={**api.headers(), "traceparent": parent})
    assert created.status_code == 201
    run = created.json()
    assert not any("trace" in key.lower() for key in run)
    assert column(api.e, "runs", "trace_id", run["runId"]) == [TRACE]
    assert set(column(api.e, "outbox", "trace_id", run["runId"])) <= {TRACE}

    # A second request about the same Run carries its own trace; the Run keeps the first.
    cancel = api.client.post(
        f"{api.url}/runs/{run['runId']}/cancel", json={"expectedVersion": 1},
        headers={**api.headers(key="cancel"), "traceparent": parent.replace(TRACE, "a" * 32)})
    assert cancel.status_code == 200 and cancel.json()["state"] == "cancelled"
    assert column(api.e, "runs", "trace_id", run["runId"]) == [TRACE]
    assert "a" * 32 in column(api.e, "outbox", "trace_id", run["runId"])
    assert current_trace_id() == ""


@pytest.mark.parametrize("header", [None, "garbage", "00-" + "0" * 32 + "-1234567890abcdef-01"])
def test_missing_or_invalid_header_records_the_trace_the_caller_was_told(api, header):  # noqa: F811
    headers = {**api.headers(), **({"traceparent": header} if header else {})}
    created = api.client.post(api.url + "/runs", json={}, headers=headers)
    assert created.status_code == 201
    told = created.headers["traceparent"].split("-")[1]
    assert int(told, 16)
    assert column(api.e, "runs", "trace_id", created.json()["runId"]) == [told]


@pytest.mark.parametrize("value", [None, "", "0" * 32, "A" * 32, "a" * 31, "a" * 33, "'; DROP", "a" * 32 + "\n"])
def test_unusable_trace_context_never_fails_a_write(env, value):
    """None is the previous application version, which never sets inv.trace_id."""
    run = new_id("run")
    with psycopg.connect(env.runtime) as conn:
        conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (env.tenant,))
        if value is not None:
            conn.execute("SELECT set_config('inv.trace_id', %s, true)", (value,))
        conn.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES (%s,%s,%s)",
                     (env.tenant, env.project, run))
        event(conn, env.tenant, run, "inv.test.previous_version", {})
    assert column(env, "runs", "trace_id", run) == [None]
    assert column(env, "outbox", "trace_id", run) == [None]


def test_recorded_trace_cannot_be_rewritten_but_the_run_still_advances(env):
    with bound_trace(TRACE):
        run = env.runs.create(env.tenant, env.project)
    for table in ("runs", "outbox"):
        if table == "outbox":
            with bound_trace(TRACE), env.db.transaction(env.tenant) as conn:
                event(conn, env.tenant, run["runId"], "inv.test.traced", {})
        with pytest.raises(errors.CheckViolation):
            with env.db.transaction(env.tenant) as conn:
                conn.execute(sql.SQL("UPDATE inv.{} SET trace_id=NULL WHERE run_id=%s").format(
                    sql.Identifier(table)), (run["runId"],))
    advanced = env.runs.transition(env.tenant, run["runId"], "validated", expected_version=run["version"])
    assert advanced["state"] == "validated"
    assert column(env, "runs", "trace_id", run["runId"]) == [TRACE]


# ------------------------------------------------------------------- stop clock


def receipt_for(a):
    with a.e.db.transaction(a.e.tenant) as conn:
        row = conn.execute("SELECT * FROM inv.tool_claims WHERE command_id=%s",
                           (a.command["commandId"],)).fetchone()
    return {
        "receiptId": str(uuid4()), "claimId": str(row["claim_id"]), "commandId": str(row["command_id"]),
        "tenantId": a.e.tenant, "projectId": a.e.project, "runId": a.run["runId"], "nodeId": a.e.node,
        "recoveryEpoch": a.e.epoch, "planDigest": row["plan_digest"], "containerId": "c" * 64,
        "stopped": True, "processStarted": True, "exitCode": 0, "reason": "exited",
        "finishedAt": "2026-12-30T01:02:03.456789123Z",
        "allocations": [{"nodeId": a.e.node,
                         "kind": "cpu" if lease["resourceId"] == a.e.resource else "memory",
                         "lease": lease} for lease in a.leases],
    }


def observe(a, *, skew, at):
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET clock_skew_seconds=%s,heartbeat_at=%s,probe_started_at=%s "
            "WHERE tenant_id=%s AND node_id=%s",
            (skew, at, at - timedelta(milliseconds=40), a.e.tenant, a.e.node))


def stop_row(a):
    with psycopg.connect(a.e.owner) as conn:
        return conn.execute(
            "SELECT node_finished_at,node_clock_skew_seconds,node_heartbeat_at,node_probe_started_at "
            "FROM inv.node_stop_receipts WHERE command_id=%s", (a.command["commandId"],)).fetchone()


def test_stop_receipt_keeps_the_clock_observation_of_its_own_moment(gateway):  # noqa: F811
    a = gateway
    claim(a)
    at = datetime.now(timezone.utc) - timedelta(seconds=3)
    observe(a, skew="0.125", at=at)
    receipt = receipt_for(a)
    store = NodeReceiptStore(a.e.db)
    assert store.record(a.node, receipt) == receipt
    finished, skew, heartbeat, probe = stop_row(a)
    assert finished == datetime(2026, 12, 30, 1, 2, 3, 456789, tzinfo=timezone.utc)
    assert str(skew) == "0.125" and heartbeat == at and probe == at - timedelta(milliseconds=40)

    observe(a, skew="4", at=datetime.now(timezone.utc))        # inv.nodes moves on
    assert store.record(a.node, receipt) == receipt            # replay is unchanged
    assert str(stop_row(a)[1]) == "0.125"


def test_unmeasured_node_clock_is_null_not_zero(gateway):  # noqa: F811
    a = gateway
    claim(a)
    receipt = receipt_for(a)
    assert NodeReceiptStore(a.e.db).record(a.node, receipt) == receipt
    finished, *clock = stop_row(a)
    assert finished is not None and clock == [None, None, None]


def test_failure_to_measure_never_rejects_the_receipt(gateway):  # noqa: F811
    """Both halves fail at once: unreadable inv.nodes and an unparsable finish time."""
    a = gateway
    claim(a)
    receipt = {**receipt_for(a), "finishedAt": "not-a-time"}
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("REVOKE SELECT ON inv.nodes FROM inv_kernel")
        conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (a.e.tenant,))
        conn.execute("SET LOCAL ROLE inv_kernel")
        row = conn.execute(
            "INSERT INTO inv.node_stop_receipts(tenant_id,command_id,claim_id,receipt_id,content_hash,envelope) "
            "VALUES(%s,%s,%s,%s,%s,%s) RETURNING node_finished_at,node_clock_skew_seconds,recorded_at",
            (a.e.tenant, receipt["commandId"], receipt["claimId"], receipt["receiptId"], "d" * 64,
             Jsonb(receipt))).fetchone()
        assert row[0] is None and row[1] is None and row[2] is not None
        conn.rollback()


# -------------------------------------------------------------- reader isolation


def test_reader_sees_exactly_its_own_tenant_whatever_setting_it_chooses(env):
    with bound_trace(TRACE):
        own = env.runs.create(env.tenant, env.project)["runId"]
        with env.db.transaction(env.tenant) as conn:
            event(conn, env.tenant, own, "inv.run.cancel_requested", {"runId": own})
    foreign = other_tenant_run(env)
    with reader_login(env, env.tenant) as dsn:
        for view in ("slo_runs", "slo_run_events", "slo_cancellations"):
            query = sql.SQL("SELECT run_id,trace_id FROM inv.{}").format(sql.Identifier(view))
            assert (own, TRACE) in read(dsn, query, tenant=env.tenant)
            assert foreign not in {row[0] for row in read(dsn, query, tenant=env.tenant)}
            assert read(dsn, query, tenant=env.other) == []
            assert read(dsn, query) == []
        # Straight at the table, past the view.
        assert read(dsn, "SELECT run_id FROM inv.runs", tenant=env.other) == []
        with psycopg.connect(dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (env.other,))
            conn.execute("SET LOCAL ROLE inv_slo_reader")
            assert conn.execute("SELECT run_id FROM inv.runs").fetchall() == []


def test_group_membership_without_a_tenant_bound_name_reads_nothing(env):
    env.runs.create(env.tenant, env.project)
    with reader_login(env, env.tenant, name="slo_probe_" + uuid4().hex[:12]) as dsn:
        for view in VIEWS:
            assert read(dsn, sql.SQL("SELECT 1 FROM inv.{}").format(sql.Identifier(view)), tenant=env.tenant) == []
    with psycopg.connect(env.owner) as conn:                    # assuming the group is not enough either
        conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (env.tenant,))
        conn.execute("SET LOCAL ROLE inv_slo_reader")
        assert conn.execute("SELECT 1 FROM inv.runs").fetchall() == []


@pytest.mark.parametrize("statement", [
    "SELECT payload FROM inv.outbox", "SELECT envelope FROM inv.evidence",
    "SELECT envelope FROM inv.node_stop_receipts", "SELECT fencing_token FROM inv.resource_leases",
    "SELECT request_hash FROM inv.tool_claims", "SELECT * FROM inv.runs", "SELECT 1 FROM inv.nodes",
    "SELECT 1 FROM inv.approval_requests", "SELECT response FROM inv.idempotency",
    "UPDATE inv.runs SET trace_id=NULL", "DELETE FROM inv.outbox",
    "INSERT INTO inv.runs(tenant_id,project_id,run_id) SELECT tenant_id,project_id,run_id FROM inv.runs",
    "SELECT run_id FROM inv.runs FOR UPDATE", "CREATE TABLE inv.reader_was_here(x int)",
    "DELETE FROM inv.slo_runs",
])
def test_reader_has_no_content_no_other_tables_and_no_writes(env, statement):
    with reader_login(env, env.tenant) as dsn, psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ WRITE")              # the login default is not the boundary
        conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (env.tenant,))
        with pytest.raises((errors.InsufficientPrivilege, errors.ObjectNotInPrerequisiteState)):
            conn.execute(statement)


def test_reader_shape_and_the_application_keeps_its_own_view(env):
    with psycopg.connect(env.owner) as conn:
        flags = conn.execute(
            "SELECT rolcanlogin,rolsuper,rolbypassrls,rolcreaterole,rolcreatedb,rolreplication,rolinherit "
            "FROM pg_roles WHERE rolname='inv_slo_reader'").fetchone()
        assert flags == (False,) * 7
        options = dict(conn.execute(
            "SELECT c.relname,c.reloptions FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='inv' AND c.relkind='v' AND c.relname LIKE 'slo%'").fetchall())
        assert options == {name: ["security_invoker=true"] for name in VIEWS}
        policies = conn.execute(
            "SELECT tablename,permissive,roles::text,cmd FROM pg_policies "
            "WHERE schemaname='inv' AND policyname='slo_reader_tenant'").fetchall()
        assert len(policies) == 10
        assert {row[1:] for row in policies} == {("RESTRICTIVE", "{inv_slo_reader}", "SELECT")}
    run = env.runs.create(env.tenant, env.project)              # the restrictive policy is reader-only
    assert env.runs.get(env.tenant, run["runId"])["runId"] == run["runId"]


def test_views_report_the_measured_execution_and_cancellation(gateway):  # noqa: F811
    a = gateway
    claim(a)
    observe(a, skew="-0.25", at=datetime.now(timezone.utc))
    receipt = receipt_for(a)
    with a.e.db.transaction(a.e.tenant) as conn:
        event(conn, a.e.tenant, a.run["runId"], "inv.run.cancel_requested", {"runId": a.run["runId"]})
    pending = ("SELECT execution_count,stop_receipt_count,last_node_finished_at,"
               "unreleased_lease_count,resources_released_at FROM inv.slo_cancellations WHERE run_id=%s")
    with reader_login(a.e, a.e.tenant) as dsn:
        before = read(dsn, pending, tenant=a.e.tenant, params=(a.run["runId"],))
        assert before == [(1, 0, None, 2, None)]                # unfinished is visible as unfinished
        # No stop receipt and no Evidence: the execution still counts in the denominator.
        assert read(dsn, "SELECT command_id::text,stop_recorded_at,evidence_id,run_state IS NOT NULL "
                         "FROM inv.slo_executions WHERE run_id=%s", tenant=a.e.tenant,
                    params=(a.run["runId"],)) == [(receipt["commandId"], None, None, True)]
        NodeReceiptStore(a.e.db).record(a.node, receipt)
        (after,) = read(dsn, pending, tenant=a.e.tenant, params=(a.run["runId"],))
        assert after[:2] == (1, 1) and after[2] is not None and after[3] == 0 and after[4] is not None
        (execution,) = read(
            dsn, "SELECT command_id::text,node_clock_skew_seconds::text,evidence_id FROM inv.slo_executions "
                 "WHERE run_id=%s", tenant=a.e.tenant, params=(a.run["runId"],))
        assert execution == (receipt["commandId"], "-0.25", None)   # stopped, no Evidence: a miss
        assert read(dsn, "SELECT evidence_count FROM inv.slo_runs WHERE run_id=%s",
                    tenant=a.e.tenant, params=(a.run["runId"],)) == [(0,)]


# ------------------------------------------------------------- the one stop rule


STOP_RULE = ("cancel_stage", "execution_count", "node_count", "stop_receipt_count", "finished_at_count",
             "timed_stop_count", "last_node_finished_at", "last_stop_node_id", "stop_confirmed_at",
             "stop_clock_error_seconds", "release_confirmed_at", "cancel_recorded_at", "is_shard_parent")


def cancellation(a, run_id):
    with reader_login(a.e, a.e.tenant) as dsn:
        (row,) = read(dsn, "SELECT " + ",".join(STOP_RULE) + " FROM inv.slo_cancellations WHERE run_id=%s",
                      tenant=a.e.tenant, params=(run_id,))
    return dict(zip(STOP_RULE, row))


def request_cancel(a, run_id):
    with a.e.db.transaction(a.e.tenant) as conn:
        event(conn, a.e.tenant, run_id, "inv.run.cancel_requested", {"runId": run_id})
    with psycopg.connect(a.e.owner) as conn:
        return conn.execute("SELECT created_at FROM inv.outbox WHERE run_id=%s AND event_type=%s",
                            (run_id, "inv.run.cancel_requested")).fetchone()[0]


def another_execution(a, *, finished, recorded, skew=0, measured=True):
    """A second execution of the same Run on its own Node, with exactly this stop record.

    Admission is not under test here, so its rows are inserted directly, but each one has
    its real parents: a Node, and a later approval of the Run with its dispatch.  The stop
    clock comes from the Node through the capture trigger, as in production;
    ``recorded=None`` leaves the execution without any stop receipt.
    """
    node, approved, command, claimed = new_id("nod"), new_id("apr"), str(uuid4()), str(uuid4())
    first = a.command["commandId"]
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) "
            "VALUES (%s,%s,'online',%s,%s)", (a.e.tenant, node, a.e.epoch, skew))
        if recorded is not None and measured:
            conn.execute(
                "UPDATE inv.nodes SET heartbeat_at=%s,probe_started_at=%s WHERE tenant_id=%s AND node_id=%s",
                (recorded, recorded - timedelta(milliseconds=40), a.e.tenant, node))
        assert conn.execute(
            "INSERT INTO inv.approval_requests SELECT (jsonb_populate_record(q, jsonb_build_object("
            "'approval_id', %s::text, 'bound_run_version', (SELECT max(m.bound_run_version) + 1 "
            "FROM inv.approval_requests m WHERE m.tenant_id=q.tenant_id AND m.run_id=q.run_id)))).* "
            "FROM inv.approval_requests q JOIN inv.approval_dispatches d USING(tenant_id,approval_id) "
            "WHERE d.command_id=%s", (approved, first)).rowcount == 1
        conn.execute("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)",
                     (a.e.tenant, approved, command))
        assert conn.execute(
            "INSERT INTO inv.tool_claims SELECT (jsonb_populate_record(c, %s)).* "
            "FROM inv.tool_claims c WHERE c.command_id=%s",
            (Jsonb({"command_id": command, "claim_id": claimed, "node_id": node}), first)).rowcount == 1
        if recorded is not None:
            conn.execute(
                "INSERT INTO inv.node_stop_receipts(tenant_id,command_id,claim_id,receipt_id,content_hash,"
                "envelope,recorded_at) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (a.e.tenant, command, claimed, str(uuid4()), "e" * 64,
                 Jsonb({} if finished is None else {"finishedAt": finished.isoformat()}), recorded))
    return node


def stop_first_execution(a):
    observe(a, skew="0", at=datetime.now(timezone.utc))
    receipt = {**receipt_for(a), "finishedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    NodeReceiptStore(a.e.db).record(a.node, receipt)


@pytest.mark.parametrize("gap", ["no finish time", "no clock", "no receipt", "stop after its own receipt"])
def test_one_unknown_stop_leaves_the_whole_cancellation_unconfirmed(gateway, gap):  # noqa: F811
    a = gateway
    claim(a)
    cancelled = request_cancel(a, a.run["runId"])
    stop_first_execution(a)
    whole = cancellation(a, a.run["runId"])
    assert whole["stop_confirmed_at"] >= cancelled and whole["release_confirmed_at"] >= cancelled

    second = cancelled + timedelta(seconds=8)
    another_execution(
        a,
        finished=None if gap == "no finish time" else second + timedelta(seconds=gap.startswith("stop") * 60),
        recorded=None if gap == "no receipt" else second, measured=gap != "no clock")
    row = cancellation(a, a.run["runId"])
    assert row["cancel_stage"] == "executing" and row["execution_count"] == 2 and row["node_count"] == 2
    assert row["timed_stop_count"] == 1
    assert row["stop_confirmed_at"] is None and row["stop_clock_error_seconds"] is None
    assert row["last_stop_node_id"] is None
    if gap in ("no finish time", "no receipt"):
        assert row["finished_at_count"] == 1 and row["last_node_finished_at"] is None


def test_the_last_stop_is_chosen_after_each_node_clock_is_converted(gateway):  # noqa: F811
    a = gateway
    claim(a)
    cancelled = request_cancel(a, a.run["runId"])
    stop_first_execution(a)
    recorded = cancelled + timedelta(seconds=30)
    # Largest raw time, but that Node runs 15 s fast: it really stopped at +11 s.
    another_execution(a, finished=cancelled + timedelta(seconds=26), recorded=recorded, skew=15)
    slow = another_execution(a, finished=cancelled + timedelta(seconds=19), recorded=recorded, skew=-1)
    row = cancellation(a, a.run["runId"])
    assert (row["execution_count"], row["node_count"], row["timed_stop_count"]) == (3, 3, 3)
    assert row["last_stop_node_id"] == slow
    assert row["stop_confirmed_at"] == cancelled + timedelta(seconds=20)
    assert 0.04 <= float(row["stop_clock_error_seconds"]) < 0.1


def test_work_that_ended_before_the_cancel_never_gives_a_negative_duration(gateway):  # noqa: F811
    a = gateway
    claim(a)
    stop_first_execution(a)
    cancelled = request_cancel(a, a.run["runId"])
    row = cancellation(a, a.run["runId"])
    assert row["cancel_stage"] == "executing"
    assert row["stop_confirmed_at"] == row["release_confirmed_at"] == cancelled


def test_shard_parent_waits_for_every_member_and_is_never_mistaken_for_idle(gateway):  # noqa: F811
    a = gateway
    claim(a)
    parent, orphan = (a.e.runs.create(a.e.tenant, a.e.project)["runId"] for _ in range(2))
    with psycopg.connect(a.e.owner) as conn:
        for plan, run in (("slo-plan", parent), ("slo-empty", orphan)):
            conn.execute("INSERT INTO inv.shard_plans(tenant_id,project_id,plan_id,request_hash,shard_count) "
                         "VALUES(%s,%s,%s,%s,1)", (a.e.tenant, a.e.project, plan, "a" * 64))
            conn.execute("INSERT INTO inv.shard_parents VALUES(%s,%s,%s,%s,%s)",
                         (a.e.tenant, a.e.project, plan, run, a.e.epoch))
        conn.execute("INSERT INTO inv.shard_commands VALUES(%s,%s,'slo-plan',0,%s,%s,%s)",
                     (a.e.tenant, a.e.project, a.e.node, a.run["runId"], a.command["commandId"]))
    cancelled = request_cancel(a, parent)
    row = cancellation(a, parent)
    assert row["is_shard_parent"] and row["cancel_stage"] == "executing" and row["execution_count"] == 1
    assert row["stop_confirmed_at"] is None and row["release_confirmed_at"] is None
    stop_first_execution(a)
    row = cancellation(a, parent)
    assert row["stop_confirmed_at"] >= cancelled and row["release_confirmed_at"] >= cancelled

    request_cancel(a, orphan)                                   # members not visible: not known, not idle
    row = cancellation(a, orphan)
    assert row["cancel_stage"] == "unknown"
    assert row["stop_confirmed_at"] is None and row["release_confirmed_at"] is None
    with reader_login(a.e, a.e.tenant) as dsn:
        assert read(dsn, "SELECT is_shard_parent FROM inv.slo_runs WHERE run_id IN (%s,%s)",
                    tenant=a.e.tenant, params=(parent, a.run["runId"])).count((True,)) == 1


def test_cancel_before_any_reservation_completes_at_the_cancel_itself(api):  # noqa: F811
    run = api.client.post(api.url + "/runs", json={}, headers=api.headers()).json()["runId"]
    done = api.client.post(f"{api.url}/runs/{run}/cancel", json={"expectedVersion": 1},
                           headers=api.headers(key="cancel"))
    assert done.status_code == 200
    row = cancellation(api, run)
    assert row["cancel_stage"] == "unreserved" and row["execution_count"] == 0
    assert row["stop_confirmed_at"] == row["release_confirmed_at"] == row["cancel_recorded_at"]
    assert row["stop_clock_error_seconds"] == 0 and row["last_node_finished_at"] is None


@pytest.mark.parametrize("reclaimed", [True, False])
def test_cancel_of_a_reservation_needs_the_proof_that_nothing_was_admitted(gateway, reclaimed):  # noqa: F811
    a = gateway
    run_id = a.run["runId"]
    with a.e.db.transaction(a.e.tenant) as conn:
        row = lock_run(conn, run_id)
        a.e.runs._transition(conn, a.e.tenant, row, "cancelled", row["version"])
        if reclaimed:
            assert reclaim_unclaimed(conn, a.e.tenant, {**row, "state": "cancelled"},
                                     a.e.epoch, reason="cancelled_before_claim")
    cancelled = request_cancel(a, run_id)
    row = cancellation(a, run_id)
    if reclaimed:
        assert row["cancel_stage"] == "reserved"
        assert row["stop_confirmed_at"] == row["release_confirmed_at"] == cancelled
    else:
        assert row["cancel_stage"] == "unknown"
        assert row["stop_confirmed_at"] is None and row["release_confirmed_at"] is None


# ------------------------------------------------------------------------ rollback


def alembic(env, *arguments):
    info = conninfo_to_dict(env.owner)
    from sqlalchemy.engine import URL
    url = URL.create("postgresql+psycopg", username=info.get("user"), password=info.get("password"),
                     host=info.get("host"), port=int(info.get("port", 5432)),
                     database=env.database_name).render_as_string(hide_password=False)
    done = subprocess.run([sys.executable, "-m", "alembic", *arguments], cwd=ROOT, capture_output=True,
                          text=True, timeout=300,
                          env={**os.environ, "INV_MIGRATION_DSN": url, "INV_DATABASE_URL": url})
    assert done.returncode == 0, "Alembic failed (credential-bearing diagnostics suppressed)"


# The migration round trip needs a fresh database independent of retained evidence.
@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
def test_downgrade_removes_access_keeps_observations_and_reupgrade_adopts_them(env):
    with bound_trace(TRACE):
        traced = env.runs.create(env.tenant, env.project)["runId"]
    try:
        alembic(env, "downgrade", "0067_audit_reader_revoke")
        with psycopg.connect(env.owner) as conn:
            assert conn.execute("SELECT to_regclass('inv.slo_runs')").fetchone() == (None,)
            assert conn.execute(
                "SELECT has_schema_privilege('inv_slo_reader','inv','USAGE'),"
                "has_any_column_privilege('inv_slo_reader','inv.runs','SELECT')").fetchone() == (False, False)
            assert conn.execute(
                "SELECT count(*) FROM pg_policies WHERE policyname='slo_reader_tenant'").fetchone() == (0,)
        assert column(env, "runs", "trace_id", traced) == [TRACE]
        # The new application against the previous schema: nothing recorded, nothing broken.
        with bound_trace("b" * 32):
            during = env.runs.create(env.tenant, env.project)["runId"]
        assert column(env, "runs", "trace_id", during) == [None]
    finally:
        alembic(env, "upgrade", "head")
    assert column(env, "runs", "trace_id", traced) == [TRACE]
    with bound_trace("c" * 32):
        after = env.runs.create(env.tenant, env.project)["runId"]
    assert column(env, "runs", "trace_id", after) == ["c" * 32]


def test_an_owner_that_row_security_blinds_is_recognised_as_blind(env):
    """The downgrade guard keeps the columns when the migrating role cannot see the rows."""
    with psycopg.connect(env.runtime) as conn:
        assert conn.execute("SELECT row_security_active('inv.runs'::regclass)").fetchone() == (True,)
