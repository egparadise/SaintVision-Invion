"""Failed and refused Runs leave exactly one Evidence row, against real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import time

import psycopg
from psycopg import errors
from psycopg.types.json import Jsonb
import pytest

from db_integrity import suspended_triggers
from inv.contracts import validate_contract
from inv.containment import ContainmentReconciler
from inv.db import Database
from inv.dispatch import DeliveryQueue
from inv.errors import DomainError
from inv.node_execution import NodeReceiptStore
from inv.outcomes import (
    NO_APPROVED_INPUT, NO_TRACE, Failure, failure_id, record_digest, recorded_failure, require_success_envelope,
)
from inv.output_ingestion import OutputIngestion
from inv.tracing import bound_trace
from test_approvals import (  # noqa: F401 -- fixture
    approval, approved, challenge, count, decide, dispatch, request,
)
from test_control_api import api  # noqa: F401 -- fixture
from test_dispatch_queue import cancel, expire_worker, queued
from test_slo_observations_real_pg import alembic, read, reader_login, receipt_for
from test_tool_admission import gateway  # noqa: F401 -- fixture

pytestmark = pytest.mark.postgres
SYNTHETIC = Failure("failed", "synthetic-failure", "synthetic-worker", "synthetic:v1", "1" * 64, "2" * 64)


def rows(a, run_id):
    with a.e.db.transaction(a.e.tenant) as conn:
        return conn.execute(
            "SELECT evidence_id,command_id::text AS command_id,envelope FROM inv.evidence WHERE run_id=%s",
            (run_id,)).fetchall()


def one(a, result, *, command=None):
    """The only envelope of this Run, checked against the contract and for content."""
    (row,) = rows(a, a.run["runId"])
    envelope = row["envelope"]
    validate_contract("EvidenceEnvelope", envelope)
    assert envelope["result"] == result and row["command_id"] == command
    assert row["evidence_id"] == envelope["evidenceId"] == failure_id(a.run["runId"])
    text = json.dumps(envelope)
    assert "synthetic-private-command" not in text and "exitCode" not in text
    assert set(envelope) == {
        "evidenceId", "tenantId", "runId", "traceId", "timestamp", "actorId", "action",
        "policyDecisionId", "inputSha256", "outputSha256", "result"}
    return envelope


def state(a):
    return a.e.runs.get(a.e.tenant, a.run["runId"])["state"]


def events(a, kind):
    with a.e.db.transaction(a.e.tenant) as conn:
        return [r["payload"] for r in conn.execute(
            "SELECT payload FROM inv.outbox WHERE run_id=%s AND event_type=%s", (a.run["runId"], kind)).fetchall()]


def started(a):
    queued(a)
    assert a.queue.acquire(a.e.tenant).operation == "execute"
    return a.command["commandId"]


def failed_receipt(a, **changes):
    return {**receipt_for(a), "exitCode": 7, **changes}


def slo_execution(a):
    with reader_login(a.e, a.e.tenant) as dsn:
        return read(dsn, "SELECT run_state,evidence_id,evidence_stored_at IS NOT NULL FROM inv.slo_executions "
                         "WHERE run_id=%s", tenant=a.e.tenant, params=(a.run["runId"],))


# ------------------------------------------------------------- refused before the Node


def test_rejection_leaves_one_denied_envelope_and_later_errors_name_it(approval):  # noqa: F811
    a = approval
    row = request(a)
    nonce = challenge(a, row)
    first = decide(a, row, "alice", nonce, decision="reject")
    assert decide(a, row, "alice", nonce, decision="reject") == first       # the lost response is replayed
    envelope = one(a, "denied")
    assert envelope["action"] == "approval.rejected" and envelope["actorId"] == "alice"
    assert envelope["inputSha256"] == a.policy["actionDigest"]
    assert envelope["policyDecisionId"] == a.policy["decisionId"]
    with pytest.raises(DomainError, match="AUTH-0031") as refused:
        dispatch(a, row)
    assert refused.value.evidence_id == envelope["evidenceId"]


@pytest.mark.parametrize("has_quorum", [False, True])
def test_expiry_leaves_one_denied_envelope(approval, has_quorum):  # noqa: F811
    a = approval
    a.policy["expiresAt"] = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    row = approved(a) if has_quorum else request(a)
    time.sleep(max(0, (datetime.fromisoformat(row["expiresAt"]) - datetime.now(timezone.utc)).total_seconds()) + 0.05)
    with ThreadPoolExecutor(max_workers=4) as pool:
        closed = list(pool.map(lambda _: a.store.expire(a.e.tenant, a.e.project, row["approvalId"]), range(4)))
    assert closed.count(True) == 1
    assert one(a, "denied")["action"] == "approval.expired"


def test_lost_start_authority_is_denied_and_a_late_receipt_adds_nothing(gateway):  # noqa: F811
    a = gateway
    queued(a)
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("UPDATE inv.project_grants SET enabled=false WHERE tenant_id=%s AND subject_id='alice'",
                     (a.e.tenant,))
    assert a.queue.acquire(a.e.tenant).operation == "cancel"
    command = a.command["commandId"]
    envelope = one(a, "denied", command=command)
    assert envelope["action"] == "before-execution.start-authority-lost"
    assert events(a, "inv.execution.start_authority_lost")[0]["evidenceId"] == envelope["evidenceId"]
    expire_worker(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant).operation == "cancel"  # another worker takes over
    NodeReceiptStore(a.e.db).record(
        a.node, failed_receipt(a, processStarted=False, exitCode=-1, containerId="", reason="not_started"))
    assert OutputIngestion(a.e.db, None).once(a.e.tenant, command_id=command) == "idle"
    assert one(a, "denied", command=command) == envelope
    assert slo_execution(a) == [("failed", envelope["evidenceId"], True)]


# ------------------------------------------------------- closed by the system's decision


def control(a, name):
    with psycopg.connect(a.e.owner) as conn:
        if name == "kill-switch":
            conn.execute("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s", (a.e.tenant,))
        elif name == "node-drain":
            conn.execute("UPDATE inv.nodes SET status='draining' WHERE tenant_id=%s", (a.e.tenant,))
        else:
            conn.execute("UPDATE inv.resource_leases SET granted_at=clock_timestamp()-interval '2 minutes',"
                         "expires_at=clock_timestamp()-interval '1 minute' WHERE tenant_id=%s", (a.e.tenant,))


def slo_decision(a):
    with reader_login(a.e, a.e.tenant) as dsn:
        return read(dsn, "SELECT run_state,evidence_id,evidence_decision FROM inv.slo_executions WHERE run_id=%s",
                    tenant=a.e.tenant, params=(a.run["runId"],))


@pytest.mark.parametrize("cause,result", [
    ("kill-switch", "denied"), ("node-drain", "denied"), ("reservation-expired", "failed")])
def test_a_reserved_run_closed_by_the_system_keeps_the_reason_and_its_approved_input(gateway, cause, result):  # noqa: F811
    a = gateway
    control(a, cause)
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: ContainmentReconciler(a.e.db).once(a.e.tenant), range(4)))
    assert outcomes.count("cancelled") == 1 and state(a) == "cancelled"
    envelope = one(a, result)
    assert envelope["action"] == "before-execution." + cause
    assert envelope["inputSha256"] == a.policy["actionDigest"]
    assert envelope["policyDecisionId"] == a.policy["decisionId"]
    assert events(a, "inv.containment.run_cancelled")[0]["evidenceId"] == envelope["evidenceId"]
    assert count(a, "reservation_aborts") == 1


def test_a_queued_execution_stopped_before_transmission_is_no_execution_result(gateway):  # noqa: F811
    a = gateway
    queued(a)
    control(a, "kill-switch")
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    envelope = one(a, "denied", command=a.command["commandId"])
    # In the denominator, with its record, and marked as a decision: not a failure, not a success.
    assert slo_decision(a) == [("cancelled", envelope["evidenceId"], "before-execution.kill-switch")]


def test_a_decision_never_stands_in_for_the_outcome_of_a_started_execution(gateway):  # noqa: F811
    a = gateway
    started(a)
    control(a, "kill-switch")
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    assert one(a, "denied")["action"] == "containment.kill-switch"
    assert slo_decision(a) == [("cancelled", None, None)]                  # still missing, and visible as missing


@pytest.mark.parametrize("code,action,result", [
    ("NODE-0033", "before-execution.transmission-error", "failed"),
    ("AUTH-0061", "before-execution.transmission-refused", "denied"),
])
def test_a_refusal_before_transmission_records_its_kind(gateway, code, action, result):  # noqa: F811
    a = gateway
    queued(a)
    attempt = a.queue.acquire(a.e.tenant)
    assert a.queue.finish(attempt, error_code=code, not_sent=True) == "uncertain"
    assert a.queue.finish(attempt, error_code=code, not_sent=True) == "superseded"
    command = a.command["commandId"]
    envelope = one(a, result, command=command)
    assert envelope["action"] == action and state(a) == "cancelled"
    (seen,) = events(a, "inv.execution.preflight_cancelled")
    assert seen == {"commandId": command, "errorCode": code, "evidenceId": envelope["evidenceId"]}
    assert slo_decision(a) == [("cancelled", envelope["evidenceId"], action)]


def test_a_draft_run_has_no_input_and_says_so(env):
    run = env.runs.create(env.tenant, env.project)
    with psycopg.connect(env.owner) as conn:
        conn.execute("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s", (env.tenant,))
    assert ContainmentReconciler(env.db).once(env.tenant) == "cancelled"
    with env.db.transaction(env.tenant) as conn:
        envelope = recorded_failure(conn, run["runId"])
    target = {"runId": run["runId"], "state": "draft", "version": run["version"]}
    assert envelope["policyDecisionId"] == NO_APPROVED_INPUT
    assert envelope["inputSha256"] != record_digest(target)
    assert envelope["inputSha256"] == record_digest({**target, "purpose": "inv.containment.no-approved-input.v1"})


def test_a_user_cancel_reclaimed_later_still_has_no_decision(gateway):  # noqa: F811
    a = gateway
    a.e.runs.transition(a.e.tenant, a.run["runId"], "cancelled",
                        expected_version=a.e.runs.get(a.e.tenant, a.run["runId"])["version"])
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    assert rows(a, a.run["runId"]) == [] and count(a, "reservation_aborts") == 1


def test_a_run_is_not_closed_when_the_decision_cannot_be_written(gateway, monkeypatch):  # noqa: F811
    import inv.runs as runs
    a = gateway
    before = a.e.runs.get(a.e.tenant, a.run["runId"])
    control(a, "kill-switch")
    with monkeypatch.context() as patch:
        patch.setattr(runs, "record_failure", lambda *_: (_ for _ in ()).throw(RuntimeError("synthetic outage")))
        with pytest.raises(RuntimeError, match="synthetic outage"):
            ContainmentReconciler(a.e.db).once(a.e.tenant)
    assert a.e.runs.get(a.e.tenant, a.run["runId"]) == before and count(a, "reservation_aborts") == 0
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    one(a, "denied")


# ------------------------------------------------------------------------------- trace


@pytest.mark.parametrize("trace", ["1234567890abcdef1234567890abcdef", None])
def test_evidence_carries_the_stored_trace_or_says_there_is_none(env, trace):
    if trace:
        with bound_trace(trace):
            run = env.runs.create(env.tenant, env.project)
    else:
        run = env.runs.create(env.tenant, env.project)
    env.runs.transition(env.tenant, run["runId"], "failed", expected_version=1, failure=SYNTHETIC)
    with env.db.transaction(env.tenant) as conn:
        envelope = recorded_failure(conn, run["runId"])
        assert envelope["traceId"] == (trace or NO_TRACE)
        if trace:
            with pytest.raises(DomainError, match="VERIFY-0002"):
                require_success_envelope(conn, run["runId"], {**envelope, "traceId": NO_TRACE})
        else:
            require_success_envelope(conn, run["runId"], envelope)
    # The SLO reader sees the Run's own column: absent stays NULL and never becomes a trace.
    with reader_login(env, env.tenant) as dsn:
        assert read(dsn, "SELECT trace_id FROM inv.slo_runs WHERE run_id=%s", tenant=env.tenant,
                    params=(run["runId"],)) == [(trace,)]


# ---------------------------------------------------------------- failed while running


def test_physical_failure_is_recorded_once_across_replay_restart_and_races(gateway):  # noqa: F811
    a = gateway
    command = started(a)
    receipt = failed_receipt(a)
    store = NodeReceiptStore(a.e.db)
    store.record(a.node, receipt)
    store.record(a.node, receipt)                                          # the Node did not hear the answer
    assert rows(a, a.run["runId"]) == [] and state(a) == "running"
    with ThreadPoolExecutor(max_workers=4) as pool:                        # separate workers, separate connections
        outcomes = list(pool.map(
            lambda _: OutputIngestion(Database(a.e.runtime, recovery_epoch=a.e.epoch), None).once(a.e.tenant, command_id=command),
            range(4)))
    assert outcomes.count("failed") == 1 and set(outcomes) <= {"failed", "idle"}
    assert OutputIngestion(Database(a.e.runtime, recovery_epoch=a.e.epoch), None).once(a.e.tenant) == "idle"
    assert state(a) == "failed"
    envelope = one(a, "failed", command=command)
    with a.e.db.transaction(a.e.tenant) as conn:
        stored = conn.execute("SELECT content_hash FROM inv.node_stop_receipts WHERE command_id=%s",
                              (command,)).fetchone()
    assert envelope["outputSha256"] == stored["content_hash"]
    assert [e["evidenceId"] for e in events(a, "inv.execution.failed")] == [envelope["evidenceId"]]
    assert slo_execution(a) == [("failed", envelope["evidenceId"], True)]


def test_execution_recovered_after_a_lost_node_gets_its_one_envelope(gateway):  # noqa: F811
    a = gateway
    command = started(a)
    expire_worker(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant).operation == "observe"
    # Nobody knows the outcome yet: no state is decided and no Evidence is invented.
    assert OutputIngestion(a.e.db, None).once(a.e.tenant) == "idle"
    assert state(a) == "running" and rows(a, a.run["runId"]) == []
    assert slo_execution(a) == [("running", None, False)]
    NodeReceiptStore(a.e.db).record(a.node, failed_receipt(a, reason="timeout", exitCode=137))
    assert OutputIngestion(a.e.db, None).once(a.e.tenant) == "failed"
    one(a, "failed", command=command)


@pytest.mark.parametrize("break_it", ["contract", "database"])
def test_run_is_not_closed_when_its_evidence_cannot_be_written(gateway, monkeypatch, break_it):  # noqa: F811
    a = gateway
    command = started(a)
    NodeReceiptStore(a.e.db).record(a.node, failed_receipt(a))
    import inv.outcomes as outcomes
    import inv.runs as runs
    before = a.e.runs.get(a.e.tenant, a.run["runId"])
    with monkeypatch.context() as patch:
        if break_it == "contract":
            patch.setattr(outcomes, "failure_id", lambda _run: "not-an-evidence-id")
            expected = DomainError
        else:
            original = runs.record_failure

            def twice(*arguments):
                original(*arguments)
                return original(*arguments)                                # a real constraint violation

            patch.setattr(runs, "record_failure", twice)
            expected = errors.UniqueViolation
        with pytest.raises(expected):
            OutputIngestion(a.e.db, None).once(a.e.tenant, command_id=command)
    assert a.e.runs.get(a.e.tenant, a.run["runId"]) == before              # not failed, not succeeded
    assert rows(a, a.run["runId"]) == [] and events(a, "inv.execution.failed") == []
    assert OutputIngestion(a.e.db, None).once(a.e.tenant, command_id=command) == "failed"
    one(a, "failed", command=command)


def test_one_execution_can_never_hold_a_second_envelope(gateway):  # noqa: F811
    a = gateway
    command = started(a)
    NodeReceiptStore(a.e.db).record(a.node, failed_receipt(a))
    assert OutputIngestion(a.e.db, None).once(a.e.tenant, command_id=command) == "failed"
    other = "evd_" + "0" * 26
    forged = {**one(a, "failed", command=command), "evidenceId": other, "result": "succeeded"}
    with pytest.raises(errors.UniqueViolation):
        with a.e.db.transaction(a.e.tenant) as conn:
            conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope,command_id) "
                         "VALUES(%s,%s,%s,%s,%s)", (a.e.tenant, a.run["runId"], other, Jsonb(forged), command))


# -------------------------------------------------------------------------- the rule


def test_failed_needs_a_failure_and_a_failure_needs_failed(approval):  # noqa: F811
    a = approval
    move = lambda target, failure: a.e.runs.transition(  # noqa: E731
        a.e.tenant, a.run["runId"], target, expected_version=a.run["version"], failure=failure)
    success = Failure("succeeded", *[getattr(SYNTHETIC, f) for f in (
        "action", "actor_id", "policy_decision_id", "input_sha256", "output_sha256")])
    values = [SYNTHETIC.actor_id, SYNTHETIC.policy_decision_id, SYNTHETIC.input_sha256, SYNTHETIC.output_sha256]
    closing = Failure("denied", "before-execution.kill-switch", *values)
    wrong = Failure("failed", "before-execution.kill-switch", *values)
    unlisted = Failure("denied", "before-execution.invented", *values)
    for target, failure in (("failed", None), ("cancelled", SYNTHETIC), ("failed", success), ("failed", closing),
                            ("cancelled", wrong), ("cancelled", unlisted), ("failed", unlisted)):
        with pytest.raises(DomainError, match="VERIFY-0002"):
            move(target, failure)
    assert state(a) == a.run["state"] and rows(a, a.run["runId"]) == []


def test_http_error_names_the_failure_and_earlier_failures_stay_without_one(api):  # noqa: F811
    a = api
    for old in (False, True):
        run = a.e.runs.create(a.e.tenant, a.e.project)
        if old:                                                            # as every release before 0073 left it
            with psycopg.connect(a.e.owner) as conn:
                conn.execute("UPDATE inv.runs SET state='failed',version=version+1 WHERE run_id=%s", (run["runId"],))
        else:
            a.e.runs.transition(a.e.tenant, run["runId"], "failed", expected_version=1, failure=SYNTHETIC)
        answer = a.client.post(f"{a.url}/runs/{run['runId']}/cancel", json={"expectedVersion": 2},
                               headers=a.headers(key="cancel-" + str(old)))
        assert answer.status_code == 409 and answer.json()["code"] == "GRAPH-0002"
        assert answer.json()["evidenceId"] == (None if old else failure_id(run["runId"]))
        with a.e.db.transaction(a.e.tenant) as conn:
            assert (recorded_failure(conn, run["runId"]) is None) == old


def test_cancel_keeps_its_own_records_and_claims_no_result(gateway):  # noqa: F811
    """EvidenceEnvelope has no cancelled result; the business audit row is covered by the bridge test."""
    a = gateway
    command = started(a)
    assert cancel(a)["state"] == "cancelled"
    NodeReceiptStore(a.e.db).record(a.node, failed_receipt(a, reason="cancelled", exitCode=137))
    assert OutputIngestion(a.e.db, None).once(a.e.tenant, command_id=command) == "idle"
    assert len(events(a, "inv.run.cancel_requested")) == count(a, "node_stop_receipts") == 1
    assert rows(a, a.run["runId"]) == [] and slo_execution(a) == [("cancelled", None, False)]


@pytest.fixture
def failed_at_0086(gateway):  # noqa: F811
    # Create real two-voter evidence with the current approval schema, then
    # establish the historical starting point in each test's own database.
    a = gateway
    command = started(a)
    NodeReceiptStore(a.e.db).record(a.node, failed_receipt(a))
    assert OutputIngestion(a.e.db, None).once(a.e.tenant) == "failed"
    envelope = one(a, "failed", command=command)
    alembic(a.e, "downgrade", "0086_model_execution_lineage")
    with psycopg.connect(a.e.owner) as conn:
        assert conn.execute("SELECT version_num FROM public.alembic_version").fetchone() == ("0086_model_execution_lineage",)
    assert one(a, "failed", command=command) == envelope
    return a, command, envelope


@pytest.mark.parametrize("postgres", ["0091_single_operator_approval"], indirect=True, scope="function")
def test_downgrade_keeps_every_envelope_and_reupgrade_adopts_the_links(failed_at_0086):
    a, command, envelope = failed_at_0086
    try:
        alembic(a.e, "downgrade", "0072_slo_reader")
        assert slo_execution(a) == [("failed", None, False)]               # the 0072 view, still readable
        assert [r["envelope"] for r in rows(a, a.run["runId"])] == [envelope]
    finally:
        alembic(a.e, "upgrade", "0086_model_execution_lineage")
    assert one(a, "failed", command=command) == envelope
    assert slo_execution(a) == [("failed", envelope["evidenceId"], True)]


@pytest.mark.parametrize("postgres", ["0091_single_operator_approval"], indirect=True, scope="function")
def test_upgrade_stops_on_duplicate_links_and_keeps_every_row(failed_at_0086):
    a, command, envelope = failed_at_0086
    other = "evd_" + "0" * 26
    duplicate = {**envelope, "evidenceId": other}
    try:
        alembic(a.e, "downgrade", "0072_slo_reader")
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope,command_id) "
                         "VALUES(%s,%s,%s,%s,%s)", (a.e.tenant, a.run["runId"], other, Jsonb(duplicate), command))
        with pytest.raises(AssertionError, match="Alembic failed"):
            alembic(a.e, "upgrade", "0086_model_execution_lineage")
        with psycopg.connect(a.e.owner) as conn:
            assert conn.execute("SELECT version_num FROM public.alembic_version").fetchone() == ("0072_slo_reader",)
        assert len(rows(a, a.run["runId"])) == 2
    finally:                                                               # only this test's synthetic duplicate
        with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.evidence", "evidence_immutable"):
            conn.execute("DELETE FROM inv.evidence WHERE tenant_id=%s AND evidence_id=%s", (a.e.tenant, other))
        alembic(a.e, "upgrade", "0086_model_execution_lineage")
    assert one(a, "failed", command=command) == envelope
