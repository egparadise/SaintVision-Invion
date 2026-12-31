"""Renewable executions end to end on real PostgreSQL with a synthetic Node (ADR-101).

The Node here is a Python double behind the client interface: it checks every message
against its contract and remembers what it was sent.  Signature checks, containers and
PID 1 are covered by the Node suites.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from secrets import token_hex
from threading import Barrier, Lock
from time import sleep, time
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg
import pytest

from db_integrity import suspended_triggers
from inv import run_waiting, terminal
from inv.containment import ContainmentReconciler, require_idle_node
from inv.contracts import validate_contract
from inv.control import Control
from inv.dispatch import DeliveryWorker
from inv.errors import DomainError
from inv.ids import new_id
from inv.leases import Allocation
from inv.long_run_gate import LongRunGate, release
from inv.long_runs import RenewalWorker
from inv.node_execution import NodeReceiptStore
from inv.node_transport import NodeDelivery
from inv.policy import action_digest
from inv.result_view import ResultView
from inv.run_waiting import serve_node_slots
from inv.sessions import RenewalAuthority
from inv.tooling import ToolGateway
from inv.workspace_api import WorkspaceAPI
from test_approvals import approval, challenge, count, decide, dispatch, request  # noqa: F401
from test_dispatch_queue import cancel, queued
from test_long_run_sessions_real_pg import forget_sessions
from test_tool_admission import claim, gateway  # noqa: F401

pytestmark = pytest.mark.postgres
CONTAINER = "c" * 64
TERMINAL, WORKSPACE = str(uuid4()), new_id("wsp")
ORIGIN = "https://studio.test"


def body(envelope):
    return json.loads(base64.b64decode(envelope["payload"]))


class Node:
    """Protocol 2 answers; ``fault`` maps a call name to errors raised before any effect."""

    def __init__(self):
        self.runs, self.starts, self.renewals, self.calls = {}, [], [], []
        self.fault, self.lock, self.confirm, self.during_frame = {}, Lock(), True, []

    def _enter(self, name, contract, value):
        validate_contract(contract, value)
        self.calls.append(name)
        if self.fault.get(name):
            raise self.fault[name].pop(0)

    def _status(self, command):
        r = self.runs.get(command)
        value = {
            "commandId": command,
            "claimId": r["claim"]["claimId"],
            "instanceId": r["instance"],
            "state": r["state"],
            "containerId": CONTAINER if r["state"] in {"running", "stopping"} else None,
            "acceptedSequence": r["accepted"],
            "notAfter": r["notAfter"],
            "observedAt": datetime.now(timezone.utc).isoformat(),
        }
        validate_contract("NodeExecutionStatusV2", value)
        return value

    def long_start(self, _channel, value):
        self._enter("start", "NodeStartRequestV2", value)
        permit, renewal = body(value["permit"]), body(value["renewal"])
        with self.lock:
            self.starts.append(value)
            command = permit["claim"]["commandId"]
            self.runs.setdefault(
                command,
                {"claim": permit["claim"], "instance": permit["instanceId"], "permit": permit,
                 "state": "accepted", "accepted": 0, "notAfter": renewal["notAfter"]},
            )
            return self._status(command)

    def long_status(self, _channel, items):
        self._enter("status", "NodeStatusRequestV2", {"items": items})
        result = []
        for item in items:
            r = self.runs.get(item["commandId"])
            if r and r["state"] == "accepted" and self.confirm:
                r.update(state="running", accepted=1)
            result.append(self._status(item["commandId"]) if r else {
                **item, "state": "unknown", "containerId": None, "acceptedSequence": 0,
                "notAfter": None, "observedAt": datetime.now(timezone.utc).isoformat()})
        return {"items": result}

    def long_renew(self, _channel, items):
        self._enter("renew", "NodeRenewRequestV2", {"items": items})
        acks = []
        for item in items:
            renewal = body(item)
            self.renewals.append(renewal)
            r = self.runs[renewal["commandId"]]
            live = r["state"] == "running"
            if live:
                r.update(accepted=renewal["sequence"], notAfter=renewal["notAfter"])
            acks.append({"commandId": renewal["commandId"], "instanceId": r["instance"],
                         "sequence": renewal["sequence"], "result": "accepted" if live else "terminal",
                         "state": r["state"], "notAfter": r["notAfter"]})
        validate_contract("NodeRenewResultV2", {"items": acks})
        return {"items": acks}

    def long_cancel(self, _channel, value):
        self._enter("cancel", "NodeCancelRequestV2", value)
        permit = body(value["permit"])
        command = permit["claim"]["commandId"]
        r = self.runs.setdefault(
            command, {"claim": permit["claim"], "instance": permit["instanceId"], "permit": permit,
                      "state": "unknown", "accepted": 0, "notAfter": None})
        if r["state"] != "stopped":
            started = r["state"] != "unknown"
            self.stop(command, "cancelled" if started else "not_started",
                      reason="cancelled" if started else "not_started", code=137 if started else -1)
        return self._status(command)

    def long_terminal_frame(self, _channel, value):
        self._enter("terminal", "NodeTerminalInputV2", value)
        claim, sent = body(value["permit"])["claim"], value["frame"]
        if self.during_frame:
            self.during_frame.pop()()
        return {"commandId": claim["commandId"], "sessionId": TERMINAL, "sequence": sent["sequence"],
                "cursor": sent["cursor"], "dataBase64": "", "nonce": sent["nonce"]}

    def stop(self, command, cause, *, reason="exited", code=0, finished=None):
        r = self.runs[command]
        started = reason not in {"not_started", "recovered"}
        receipt = {name: r["claim"][name] for name in (
            "claimId", "commandId", "tenantId", "projectId", "runId", "nodeId", "recoveryEpoch", "planDigest")}
        receipt |= {
            "receiptId": str(uuid4()), "containerId": CONTAINER if started else "", "stopped": True,
            "processStarted": started, "exitCode": code, "reason": reason,
            "finishedAt": (finished or datetime.now(timezone.utc)).isoformat(),
            "allocations": r["permit"]["allocations"]}
        r.update(state="stopped", report={"receipt": receipt, "instanceId": r["instance"], "stopCause": cause})

    def long_receipt(self, _channel, reference):
        self._enter("receipt", "ExecutionRef", reference)
        report = self.runs[reference["commandId"]]["report"]
        validate_contract("NodeStopReportV2", report)
        return deepcopy(report)


@pytest.fixture
def long(gateway):  # noqa: F811
    a = gateway
    a.profile = replace(a.profile, renewable=True, max_timeout_seconds=90)
    a.gateway = ToolGateway(a.e.db, a.profile)
    a.authority = RenewalAuthority(
        (Ed25519PrivateKey.generate(),), frozenset({"roof:test:1"}), frozenset({a.profile.version}))
    a.fake = Node()
    a.delivery = NodeDelivery(a.e.db, a.fake, authority=a.authority)
    a.worker = DeliveryWorker(a.e.db, a.delivery)
    a.renewer = RenewalWorker(a.e.db, a.fake, a.delivery.channels, a.authority)
    own(a, """INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,
        certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,'https://127.0.0.1:9443',%s,
        clock_timestamp()+interval '1 hour',true)""", (a.e.tenant, a.e.node, a.e.epoch, "b" * 64))
    own(a, """INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)
        VALUES(%s,%s,2,2,'operator')""", (a.e.tenant, a.e.node))
    yield a
    a.renewer.close()
    forget_sessions(a.e)


def own(a, query, params=()):
    """As the operator; a change without its own condition stays inside this test's tenant."""
    if not params and not query.startswith("INSERT"):
        query, params = query + (" AND" if " WHERE " in query else " WHERE") + " tenant_id=%s", (a.e.tenant,)
    with psycopg.connect(a.e.owner) as conn:
        return conn.execute(query, params).rowcount


def fetch(a, query, params=()):
    with a.e.db.transaction(a.e.tenant) as conn:
        return conn.execute(query, params).fetchone()


def session(a):
    return fetch(a, "SELECT * FROM inv.execution_sessions WHERE command_id=%s", (a.command["commandId"],))


def delivery(a):
    return fetch(a, "SELECT * FROM inv.execution_deliveries WHERE command_id=%s", (a.command["commandId"],))


def evidence(a):
    return fetch(a, "SELECT * FROM inv.evidence WHERE run_id=%s", (a.run["runId"],))


def state(a):
    return a.e.runs.get(a.e.tenant, a.run["runId"])["state"]


def age(a, seconds):
    """Let ``seconds`` pass for this session without waiting."""
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.execution_sessions", "session_guard"):
        conn.execute(
            """UPDATE inv.execution_sessions SET next_renew_at=next_renew_at-%(d)s,
            first_not_after=first_not_after-%(d)s,last_issued_at=last_issued_at-%(d)s,
            last_not_after=last_not_after-%(d)s,start_before=start_before-%(d)s,
            total_not_after=total_not_after-%(d)s WHERE command_id=%(c)s""",
            {"d": timedelta(seconds=seconds), "c": a.command["commandId"]})


def prolong(a):
    """The approved duration of the shared fixture is 30 seconds; give this session an hour."""
    with psycopg.connect(a.e.owner) as conn, suspended_triggers(conn, "inv.execution_sessions", "session_guard"):
        conn.execute("UPDATE inv.execution_sessions SET total_not_after=clock_timestamp()+interval '1 hour' "
                     "WHERE command_id=%s", (a.command["commandId"],))


def poll(a, **kwargs):
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp() WHERE phase='uncertain'")
    return a.worker.once(a.e.tenant, **kwargs)


def running(a):
    queued(a)
    assert a.worker.once(a.e.tenant) == "progress"
    assert poll(a) == "progress"
    assert (session(a)["node_state"], session(a)["acked_sequence"]) == ("running", 1)
    return a


def sweep(a):
    return [send.result(timeout=10) for send in a.renewer.sweep(a.e.tenant)]


def second_run(a, number=2):
    b = SimpleNamespace(**vars(a))
    b.workload = deepcopy(a.workload)
    b.run = a.e.runs.create(a.e.tenant, a.e.project)
    for target in ["validated", "planned"]:
        b.run = a.e.runs.transition(a.e.tenant, b.run["runId"], target, expected_version=b.run["version"])
    pending = request(b, key=f"request-{number}")
    for actor in ["alice", "bob"]:
        pending = decide(b, pending, actor, challenge(b, pending, actor), key=f"vote-{number}-{actor}")
    b.command = dispatch(b, pending, key=f"dispatch-{number}")
    leases = a.e.leases.reserve(
        a.e.tenant, a.e.project, b.run["runId"], [Allocation(a.e.resource, 1), Allocation(a.memory, 1)],
        key=f"leases-{number}", ttl_seconds=60)
    b.proofs = {lease["leaseId"]: lease["fencingToken"] for lease in leases}
    return b


def test_an_execution_is_started_renewed_and_settled_once(long):
    a = running(long)
    first = session(a)
    permit = body(a.fake.starts[0]["permit"])
    assert permit["instanceId"] == str(first["instance_id"])
    assert first["total_not_after"] - first["last_issued_at"] == timedelta(seconds=60)
    prolong(a)
    for expected in (2, 3):
        assert sweep(a) == []  # not due yet
        age(a, 11)
        assert sweep(a) == [1]
        assert (session(a)["last_sequence"], session(a)["acked_sequence"]) == (expected, expected)
    renewed = session(a)
    assert renewed["last_not_after"] > first["last_not_after"]
    leases = fetch(a, "SELECT min(expires_at) AS e FROM inv.resource_leases WHERE released_at IS NULL")["e"]
    assert leases >= renewed["last_not_after"] + timedelta(seconds=14)
    a.fake.stop(a.command["commandId"], "exited", code=3)
    assert poll(a) == "stopped"
    done = session(a)
    assert (done["node_state"], done["stop_cause"], done["ended_reason"]) == ("stopped", "exited", "settled")
    assert delivery(a)["phase"] == "stopped" and state(a) == "failed"
    assert len(a.fake.starts) == count(a, "execution_attempts") == count(a, "node_stop_receipts") == 1
    assert not fetch(a, "SELECT 1 FROM inv.resource_leases WHERE released_at IS NULL")


def test_renewals_never_pass_the_total_or_the_certificate(long):
    a = running(long)
    own(a, "UPDATE inv.node_channels SET version=version+1,certificate_not_after=clock_timestamp()+interval '48 seconds'")
    age(a, 11)
    assert sweep(a) == [1]
    limit = fetch(a, "SELECT certificate_not_after AS t FROM inv.node_channels")["t"]
    assert session(a)["last_not_after"] == limit
    own(a, "UPDATE inv.node_channels SET version=version+1,certificate_not_after=clock_timestamp()+interval '1 hour'")
    age(a, 30)
    assert sweep(a) == [1]
    assert session(a)["last_not_after"] == session(a)["total_not_after"]
    age(a, 11)
    assert sweep(a) == [] and session(a)["last_sequence"] == 3 and state(a) == "running"


REVOCATIONS = {
    "requester": "UPDATE inv.project_grants SET enabled=false WHERE subject_id='requester'",
    "approver": "UPDATE inv.project_grants SET can_approve=false WHERE subject_id='bob'",
    "quarantined": "UPDATE inv.nodes SET status='quarantined'",
    "channel": "UPDATE inv.node_channels SET version=version+1,enabled=false",
    "certificate": "UPDATE inv.node_channels SET version=version+1,certificate_not_after=clock_timestamp()+interval '9 seconds'",
    "clock": "UPDATE inv.nodes SET clock_skew_seconds=6",
    "lease": "UPDATE inv.resource_leases SET granted_at=granted_at-interval '1 day',expires_at=clock_timestamp()-interval '1 second'",
}


@pytest.mark.parametrize("cause", list(REVOCATIONS))
def test_lost_authority_stops_renewal_and_is_a_decision_not_a_result(long, cause):
    a = running(long)
    assert own(a, REVOCATIONS[cause])
    age(a, 11)
    assert sweep(a) == [] and a.fake.renewals == []
    ended = session(a)
    assert (ended["last_sequence"], ended["ended_reason"], state(a)) == (1, "authority_lost", "failed")
    row = evidence(a)
    assert row["decision"] == "during-execution.renewal-authority-lost" and row["command_id"] is None
    assert row["envelope"]["result"] == "denied"
    assert delivery(a)["operation"] == "cancel" and delivery(a)["phase"] == "uncertain"
    # The leases wait for the physical stop.
    assert fetch(a, "SELECT count(*) AS n FROM inv.resource_leases WHERE released_at IS NULL")["n"] == 2
    if cause not in {"channel", "certificate"}:
        assert a.worker.once(a.e.tenant, control_only=True) == "stopped"
        assert fetch(a, "SELECT count(*) AS n FROM inv.resource_leases WHERE released_at IS NULL")["n"] == 0
    assert count(a, "execution_attempts") == 1


def unconfigured(a, setting):
    if setting == "key":
        return replace(a.authority, signing_keys=(Ed25519PrivateKey.generate(),))
    return replace(a.authority, **{setting: frozenset({"other:1"})})


@pytest.mark.parametrize("setting", ["key", "policy_versions", "profile_versions"])
def test_a_worker_with_other_settings_leaves_the_execution_to_one_that_covers_it(long, setting):
    a = running(long)
    stale = RenewalWorker(a.e.db, a.fake, a.delivery.channels, unconfigured(a, setting))
    try:
        age(a, 11)
        before = session(a)
        assert stale.sweep(a.e.tenant) == []
        assert session(a) == before and state(a) == "running"
        assert sweep(a) == [1]
    finally:
        stale.close()


@pytest.mark.parametrize("setting", ["policy_versions", "profile_versions"])
def test_a_worker_never_starts_what_it_could_not_renew(long, setting):
    a = long
    queued(a)
    stale = DeliveryWorker(a.e.db, NodeDelivery(a.e.db, a.fake, authority=unconfigured(a, setting)))
    assert stale.once(a.e.tenant) == "idle"
    assert a.fake.starts == [] and delivery(a)["phase"] == "queued" and state(a) == "scheduled"
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp()")
    assert a.worker.once(a.e.tenant) == "progress" and len(a.fake.starts) == 1


@pytest.mark.parametrize("change", [
    "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '10 minutes'",
    "UPDATE inv.nodes SET status='draining'",
])
def test_a_missed_heartbeat_or_a_drain_does_not_end_running_work(long, change):
    a = running(long)
    own(a, change)
    age(a, 11)
    assert sweep(a) == [1] and state(a) == "running"


def test_the_kill_switch_ends_it_as_its_own_decision(long):
    a = running(long)
    own(a, "UPDATE inv.tenant_controls SET kill_switch=true")
    age(a, 11)
    assert sweep(a) == [] and state(a) == "running"
    assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    assert evidence(a)["decision"] == "containment.kill-switch"
    age(a, 2)
    assert sweep(a) == [] and session(a)["ended_reason"] == "cancelled"


@pytest.mark.parametrize("late", [False, True])
def test_an_unconfirmed_start_fails_and_late_news_does_not_revive_it(long, late):
    a = long
    queued(a)
    a.fake.confirm = False
    assert a.worker.once(a.e.tenant) == "progress"
    age(a, 11)
    assert sweep(a) == [] and state(a) == "running" and session(a)["last_sequence"] == 1
    age(a, 45)
    if late:
        a.fake.confirm = True
        assert poll(a) == "progress"
        assert (session(a)["node_state"], session(a)["acked_sequence"]) == ("running", 0)
    assert sweep(a) == [] and state(a) == "failed"
    row = evidence(a)
    assert row["envelope"]["action"] == "during-execution.start-unconfirmed"
    assert row["decision"] is None and str(row["command_id"]) == a.command["commandId"]
    assert a.worker.once(a.e.tenant, control_only=True) == "stopped"
    assert len(a.fake.starts) == count(a, "execution_attempts") == 1


def test_lost_contact_waits_for_the_receipt_then_names_its_own_reason(long):
    a = running(long)
    age(a, 46)
    assert sweep(a) == [] and state(a) == "running" and session(a)["last_sequence"] == 1
    age(a, 590)
    assert sweep(a) == [] and state(a) == "running"
    age(a, 20)
    assert sweep(a) == [] and state(a) == "failed"
    assert evidence(a)["envelope"]["action"] == "during-execution.renewal-expired"
    assert fetch(a, "SELECT count(*) AS n FROM inv.resource_leases WHERE released_at IS NULL")["n"] == 2
    assert count(a, "execution_attempts") == count(a, "tool_claims") == 1


@pytest.mark.parametrize("cause,action", [
    ("renewal_expired", "during-execution.renewal-expired"),
    ("unknown", "during-execution.stop-cause-unknown"),
    ("total_limit", "verify-process-output"),
])
def test_the_proven_stop_cause_names_the_failure_even_with_exit_code_zero(long, cause, action):
    a = running(long)
    a.fake.stop(a.command["commandId"], cause, reason="exited" if cause == "unknown" else "timeout")
    assert poll(a) == "stopped" and state(a) == "failed"
    row = evidence(a)
    assert row["envelope"]["action"] == action and row["decision"] is None
    assert row["envelope"]["result"] == "failed" and row["command_id"] is not None


def test_a_rolled_back_extension_leaves_nothing_to_sign(long, monkeypatch):
    import inv.sessions

    a = running(long)
    prolong(a)
    age(a, 11)
    before = session(a), fetch(a, "SELECT max(expires_at) AS e FROM inv.resource_leases")
    with monkeypatch.context() as patch:
        patch.setattr(inv.sessions, "reference", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            a.renewer.sweep(a.e.tenant)
    assert (session(a), fetch(a, "SELECT max(expires_at) AS e FROM inv.resource_leases")) == before
    assert a.fake.renewals == []
    # Committed but never sent: the number is spent and the next one still works.
    assert a.renewer.sessions.renew(a.e.tenant)[1]["payload"]["sequence"] == 2
    age(a, 11)
    assert sweep(a) == [1] and a.fake.renewals[-1]["sequence"] == 3


def test_concurrent_renewers_never_issue_one_sequence_twice(long):
    a = running(long)
    prolong(a)
    for expected in range(2, 6):
        age(a, 11)
        barrier = Barrier(8)

        def take(_):
            barrier.wait(timeout=10)
            return a.renewer.sessions.renew(a.e.tenant)

        with ThreadPoolExecutor(max_workers=8) as pool:
            issued = [r[1]["payload"]["sequence"] for r in pool.map(take, range(8)) if r and r[1]]
        assert issued == [expected]


def test_cancellation_wins_over_a_renewal_and_does_not_wait_for_the_next_poll(long):
    a = running(long)
    age(a, 11)
    with ThreadPoolExecutor(max_workers=2) as pool:
        renewal = pool.submit(a.renewer.sessions.renew, a.e.tenant)
        cancelled = pool.submit(cancel, a)
        renewal.result(timeout=10), cancelled.result(timeout=10)
    assert state(a) == "cancelled"
    issued = session(a)["last_sequence"]
    assert delivery(a)["operation"] == "observe"
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp()+interval '10 seconds'")
    assert a.worker.once(a.e.tenant, control_only=True) == "stopped"
    age(a, 11)
    assert sweep(a) == [] and session(a)["last_sequence"] == issued
    assert evidence(a) is None and session(a)["stop_cause"] == "cancelled"


def test_the_operator_count_bounds_executions_per_node_without_failing_the_waiting_one(long):
    a = long
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    b = second_run(a)
    queued(a), queued(b)
    assert a.worker.once(a.e.tenant, command_id=a.command["commandId"]) == "progress"
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "idle"
    assert (delivery(b)["phase"], state(b)) == ("queued", "scheduled")
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=2")
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp()")
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "progress"
    assert len(a.fake.starts) == 2


def test_two_reservations_cannot_both_take_the_last_place(long):
    a = long
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    b = second_run(a)
    queued(a), queued(b)
    barrier = Barrier(2)

    def take(item):
        barrier.wait(timeout=10)
        return a.worker.queue.acquire(a.e.tenant, command_id=item.command["commandId"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        taken = [t for t in pool.map(take, (a, b)) if t is not None]
    assert len(taken) == 1 and count(a, "execution_attempts") == 1


@pytest.mark.parametrize("fault,starts", [
    ([DomainError("NODE-0073", "full", 503)], 1),
    ([DomainError("NODE-0030", "lost", 503)], 1),
])
def test_the_same_worker_repeats_the_same_start(long, fault, starts):
    a = long
    queued(a)
    a.fake.fault["start"] = fault
    assert a.worker.once(a.e.tenant) == "progress"
    assert a.fake.calls.count("start") == 2 and len(a.fake.starts) == starts
    assert count(a, "execution_attempts") == 1 and session(a)["last_sequence"] == 1


def test_a_refused_start_fails_at_once_and_still_needs_its_tombstone(long):
    a = long
    queued(a)
    a.fake.fault["start"] = [DomainError("NODE-0074", "refused", 409)]
    assert a.worker.once(a.e.tenant) == "uncertain"
    assert state(a) == "failed"
    assert evidence(a)["envelope"]["action"] == "during-execution.start-unconfirmed"
    assert a.worker.once(a.e.tenant, control_only=True) == "stopped"
    assert session(a)["stop_cause"] == "not_started"


def lost_creation(a):
    """The Node has the start on record but its Docker never said whether it took it."""
    queued(a)
    a.fake.confirm = False
    assert a.worker.once(a.e.tenant) == "progress"
    a.fake.stop(a.command["commandId"], "unknown", reason="recovered", code=-1)


def test_an_unconfirmed_start_ends_as_unknown_and_is_never_repeated(long):
    a = long
    lost_creation(a)
    assert poll(a) == "stopped"
    ended = session(a)
    assert ended["node_state"] == "stopped" and ended["stop_cause"] == "unknown"
    assert ended["container_id"] is None and state(a) == "failed"
    assert evidence(a)["envelope"]["action"] == "during-execution.stop-cause-unknown"
    assert fetch(a, "SELECT count(*) AS n FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                 (a.run["runId"],))["n"] == 0
    assert len(a.fake.starts) == 1 and count(a, "execution_attempts") == 1
    assert poll(a) == "idle" and len(a.fake.starts) == 1


def test_an_unconfirmed_start_after_observed_contact_is_refused(long):
    a = running(long)
    assert session(a)["container_id"] == CONTAINER
    a.fake.stop(a.command["commandId"], "unknown", reason="recovered", code=-1)
    assert poll(a) != "stopped" and delivery(a)["last_error_code"] == "NODE-0035"
    assert count(a, "node_stop_receipts") == 0 and state(a) == "running"


def test_protocol_one_cannot_report_an_unconfirmed_start(long):
    a = long
    lost_creation(a)
    receipt = a.fake.runs[a.command["commandId"]]["report"]["receipt"]
    with pytest.raises(DomainError, match="NODE-0035"):
        NodeReceiptStore(a.e.db).record(a.node, receipt)
    assert count(a, "node_stop_receipts") == 0


def test_another_worker_only_observes_and_never_starts_again(long):
    a = long
    queued(a)
    a.fake.fault["start"] = [RuntimeError("synthetic crash")]
    assert a.worker.once(a.e.tenant) == "uncertain"
    restarted = DeliveryWorker(a.e.db, NodeDelivery(a.e.db, a.fake, authority=a.authority))
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp()")
    assert restarted.once(a.e.tenant) == "progress"
    assert a.fake.starts == [] and session(a)["node_state"] == "unknown"


@pytest.mark.parametrize("broken", ["row", "protocol", "gate", "queue"])
def test_a_renewable_profile_is_refused_before_admission_not_shortened(long, broken):
    a = long
    if broken == "row":
        own(a, "DELETE FROM inv.node_execution_limits")
    elif broken == "protocol":
        own(a, "UPDATE inv.node_execution_limits SET protocol_max=1,max_concurrent=1")
    elif broken == "gate":
        LongRunGate(a.e.db).close(a.e.tenant, "operator")
    with pytest.raises(DomainError) as refused:
        claim(a) if broken == "queue" else queued(a)
    assert refused.value.code == {"gate": "NODE-0071", "queue": "AUTH-0044"}.get(broken, "NODE-0070")
    assert count(a, "tool_claims") == count(a, "execution_sessions") == 0


def test_the_redeploy_gate_holds_starts_keeps_renewals_and_checks_the_count(long):
    a = running(long)
    gate, b = LongRunGate(a.e.db), second_run(a)
    queued(b)
    assert not gate.ready(a.e.tenant)["ready"]
    assert gate.close(a.e.tenant, "operator")["active"] == 1
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "idle"
    assert delivery(b)["phase"] == "queued"
    age(a, 11)
    assert sweep(a) == [1]
    assert gate.wait(a.e.tenant, 0)["active"] == 1 and not gate.ready(a.e.tenant)["ready"]
    with pytest.raises(DomainError, match="NODE-0075"):
        gate.confirm(a.e.tenant, "operator", 2)
    assert gate.confirm(a.e.tenant, "operator", 1)["confirmed"] == 1
    assert gate.ready(a.e.tenant)["ready"]
    assert not gate.open(a.e.tenant, "operator")["closed"]
    assert a.e.tenant not in json.dumps(gate.status(a.e.tenant))
    with a.e.db.transaction(a.e.tenant) as conn:
        audit = conn.execute("SELECT version,action,actor,active_executions FROM inv.long_run_gate_audit "
                             "ORDER BY version").fetchall()
        assert [tuple(r.values()) for r in audit] == [
            (1, "close", "operator", 1), (2, "confirm", "operator", 1), (3, "open", "operator", 1)]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM inv.long_run_gate_audit")


def test_the_gate_is_read_by_a_current_operator_only(long):
    a, gate = running(long), LongRunGate(long.e.db)
    with pytest.raises(DomainError, match="AUTH-0062"):
        gate.get(a.people["requester"])
    own(a, "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain) VALUES(%s,%s,%s,true)",
        (a.e.tenant, a.people["requester"].subject_id, uuid4()))
    view = gate.get(a.people["requester"])
    assert (view["closed"], view["active"], view["confirmed"], view["lostContact"]) == (False, 1, None, 0)
    assert view["nodes"] == [{"nodeId": a.e.node, "active": 1}]
    assert view["observedAt"] < view["latestTotalNotAfter"]


def test_the_limits_are_the_ones_a_claim_applies(long):
    a = long
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true) "
           "ON CONFLICT DO NOTHING", (a.e.tenant, a.e.project, a.e.node))
    runtime = SimpleNamespace(node=SimpleNamespace(node_id=a.e.node, tenant_id=a.e.tenant),
                              profile=a.profile, destinations={})
    api = WorkspaceAPI(a.e.db, None, runtime)
    view = api.execution_limits(a.people["requester"], a.e.project)
    assert view["nodes"] == [{"nodeId": a.e.node, "maxTimeoutSeconds": 90, "renewable": True}]
    assert view["longRunsClosed"] is False
    LongRunGate(a.e.db).close(a.e.tenant, "operator")
    assert api.execution_limits(a.people["requester"], a.e.project)["longRunsClosed"] is True
    own(a, "UPDATE inv.node_execution_limits SET protocol_max=1,max_concurrent=1")
    assert api.execution_limits(a.people["requester"], a.e.project)["nodes"] == []
    runtime.profile = replace(a.profile, renewable=False, max_timeout_seconds=30)
    assert api.execution_limits(a.people["requester"], a.e.project)["nodes"] == [
        {"nodeId": a.e.node, "maxTimeoutSeconds": 30, "renewable": False}]
    with pytest.raises(DomainError, match="AUTH-0030"):
        api.execution_limits(a.people["alice"], a.e.project)


# Its own database: this answer covers every tenant.
@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="session")
def test_a_release_check_sees_every_tenant_or_refuses(long):
    a, gate = running(long), LongRunGate(long.e.db)

    def mine():
        view = release(a.e.owner)
        return view["ready"], next(t for t in view["tenants"] if t["tenant"] == a.e.tenant)

    assert mine() == (False, {"tenant": a.e.tenant, "closed": False, "confirmed": 0, "active": 1})
    gate.close(a.e.tenant, "operator")
    assert mine()[0] is False
    gate.confirm(a.e.tenant, "operator", 1)
    assert mine() == (True, {"tenant": a.e.tenant, "closed": True, "confirmed": 1, "active": 1})
    with pytest.raises(DomainError, match="AUTH-0030"):
        release(a.e.runtime)


def test_the_result_view_tells_lost_contact_from_an_end(long):
    a = long
    view = lambda: ResultView(a.e.db).result(a.people["requester"], a.run["runId"], a.e.project)  # noqa: E731
    queued(a)
    assert a.worker.once(a.e.tenant) == "progress"
    assert view()["longRun"]["connectionState"] in {"starting", "connected"}
    assert poll(a) == "progress"
    first = view()["longRun"]
    assert (first["connectionState"], first["stopCause"]) == ("connected", None)
    assert first["lastConfirmedAt"] < first["observedAt"] < first["totalNotAfter"]
    assert first["instanceId"] == str(session(a)["instance_id"]) and first["lastConfirmedAt"]
    age(a, 51)
    lost = view()
    assert lost["state"] == "running" and lost["stopReceipt"] is None
    assert lost["longRun"]["connectionState"] == "lost" and lost["longRun"]["instanceId"] == first["instanceId"]
    a.fake.stop(a.command["commandId"], "renewal_expired", code=123)
    assert poll(a) == "stopped"
    assert (view()["longRun"]["connectionState"], view()["longRun"]["stopCause"]) == ("ended", "renewal_expired")


def test_an_idle_node_is_proven_in_the_transaction_that_changes_it(long):
    a = running(long)

    def check():
        with a.e.db.transaction(a.e.tenant) as conn:
            return require_idle_node(conn, a.e.node)

    with pytest.raises(DomainError, match="NODE-0062"):
        check()
    own(a, "UPDATE inv.nodes SET status='draining'")
    with pytest.raises(DomainError, match="LEASE-0003"):
        check()
    cancel(a)
    with pytest.raises(DomainError, match="LEASE-0003"):
        check()  # confirmed cancellation is not a stop
    assert a.worker.once(a.e.tenant, control_only=True) == "stopped"
    result = check()
    assert result["nodeId"] == a.e.node and result["status"] == "draining" and result["observedAt"]
    assert not any(result[k] for k in ("activeLeases", "pendingDeliveries", "unsettledRuns", "activeSessions"))


def test_a_withdrawn_delivery_never_renews_and_is_not_called_stopped(long):
    a = running(long)
    check = "ALTER TABLE inv.execution_deliveries {} CONSTRAINT withdrawal_install_required {}"
    move = "UPDATE inv.execution_deliveries SET phase=%s WHERE command_id=%s"
    command = a.command["commandId"]
    # Only an installed withdrawal may write this phase; build the state it leaves.
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(check.format("DROP", ""))
        conn.execute(move, ("withdrawn", command))
    try:
        age(a, 11)
        assert sweep(a) == [] and a.fake.renewals == []
        ended = session(a)
        assert (ended["last_sequence"], ended["ended_reason"], ended["node_state"]) == (1, "cancelled", "running")
        assert ended["stop_cause"] is None and count(a, "node_stop_receipts") == 0
        with a.e.db.transaction(a.e.tenant) as conn, pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE inv.execution_sessions SET node_state='stopped' WHERE command_id=%s", (command,))
        assert a.worker.once(a.e.tenant) == "idle"
    finally:
        with psycopg.connect(a.e.owner) as conn:
            with suspended_triggers(conn, "inv.execution_deliveries"):
                conn.execute(move, ("uncertain", command))
            conn.execute(check.format("ADD", "CHECK (phase<>'withdrawn')"))


@pytest.fixture
def attached(long, monkeypatch):
    return with_terminal(running(long), monkeypatch)


def with_terminal(a, monkeypatch):
    # The shared fixture approves no terminal; present the frozen launch as if it had one.
    monkeypatch.setattr(terminal, "strict_json", lambda raw: {"launch": {
        "workspaceId": WORKSPACE, "workspaceInput": {}, "terminal": {"sessionId": TERMINAL}}})
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true) "
           "ON CONFLICT DO NOTHING", (a.e.tenant, a.e.project, a.e.node))
    client = SimpleNamespace(client=a.fake)
    a.terminal = terminal.TerminalService(
        SimpleNamespace(db=a.e.db, runtime=SimpleNamespace(for_workload=lambda _: client)), (ORIGIN,))
    a.login = SimpleNamespace(principal=a.people["requester"], expires_at=int(time()) + 600)
    return a


def attach(a):
    value = a.terminal.issue(a.login, WORKSPACE, {"commandId": a.command["commandId"]}, ORIGIN)
    return a.terminal.redeem(a.e.tenant, WORKSPACE, TERMINAL, value["ticket"], ORIGIN)


def typed(sequence=0):
    return {"operation": "input" if sequence else "poll", "sequence": sequence, "cursor": 0,
            "dataBase64": "YQ==" if sequence else "", "rows": 24, "columns": 80, "nonce": token_hex(32)}


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_ticket_asked_before_the_node_confirms_is_told_to_wait_not_refused(long, monkeypatch, cancelled):
    queued(long)
    assert long.worker.once(long.e.tenant) == "progress"
    a = with_terminal(long, monkeypatch)
    assert session(a)["acked_sequence"] == 0
    with pytest.raises(DomainError) as waiting:
        attach(a)
    assert (waiting.value.code, waiting.value.status, waiting.value.retryable) == ("NODE-0030", 409, True)
    assert count(a, "terminal_tickets") == 0
    if cancelled:
        cancel(a)
        with pytest.raises(DomainError) as refused:
            attach(a)
        assert (refused.value.code, refused.value.retryable) == ("AUTH-0070", False)
    else:
        assert poll(a) == "progress"
        assert attach(a).command_id == a.command["commandId"]


def test_a_lost_browser_reattaches_at_once_to_the_same_execution(attached):
    a = attached
    first = attach(a)
    assert first.expires_at.timestamp() == a.login.expires_at  # not the 30 seconds of the ticket
    a.terminal.frame(first, typed(1))
    age(a, 11)
    assert sweep(a) == [1]  # renewal does not depend on an attachment
    second = attach(a)  # the old socket never said goodbye
    assert (second.session_id, second.command_id) == (first.session_id, first.command_id)
    with pytest.raises(DomainError, match="AUTH-0070"):
        a.terminal.frame(first, typed(2))
    a.terminal.release(first)
    a.terminal.frame(second, typed(2))
    assert len(a.fake.starts) == count(a, "execution_attempts") == 1
    assert count(a, "terminal_frame_audit") == 2


def test_input_the_node_took_is_recorded_even_when_the_attachment_was_replaced(attached):
    a = attached
    first, later = attach(a), []
    a.fake.during_frame = [lambda: later.append(attach(a))]
    with pytest.raises(DomainError, match="AUTH-0070"):
        a.terminal.frame(first, typed(1))
    assert count(a, "terminal_frame_audit") == 1
    a.terminal.frame(later[0], typed(2))


@pytest.mark.parametrize("end", ["expired", "cancelled", "login"])
def test_an_attachment_never_outlives_its_renewal_run_or_login(attached, end):
    a = attached
    if end == "login":
        a.login.expires_at = int(time()) + 2
    connection = attach(a)
    a.terminal.frame(connection, typed())
    if end == "expired":
        age(a, 46)
    elif end == "cancelled":
        cancel(a)
    else:
        sleep(2.1)
    before = len(a.fake.calls)
    with pytest.raises(DomainError, match="AUTH-0070"):
        a.terminal.frame(connection, typed(1))
    with pytest.raises(DomainError, match="AUTH-0070"):
        attach(a)
    assert a.fake.calls[before:] == [] and count(a, "terminal_frame_intents") == 0


def test_a_waiting_start_names_only_what_the_server_recorded(long):
    a = long
    b = second_run(a)
    assign(a, a.e.project)
    seen = lambda x: ResultView(a.e.db).result(  # noqa: E731
        a.people["requester"], x.run["runId"], a.e.project).get("waiting")
    first = seen(b)
    assert (first["reason"], first["nodeId"], first["slots"], first["startNotAfter"]) == (
        "not_submitted", None, None, None)
    queued(a), queued(b)
    waits = seen(b)
    assert (waits["reason"], waits["slots"]) == ("no_recorded_blocker", {"nodeId": a.e.node, "limit": 2, "usedByProject": 0})
    assert waits["observedAt"] < waits["startNotAfter"]
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    assert a.worker.once(a.e.tenant, command_id=a.command["commandId"]) == "progress"
    assert seen(a) is None  # Sent: whatever it is, it no longer waits to start.
    # Each answer is the decision the queue takes on the same rows.
    assert (seen(b)["reason"], seen(b)["slots"]["usedByProject"], seen(b)["slots"]["limit"]) == ("node_slots_full", 1, 1)
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "idle"
    gate = LongRunGate(a.e.db)
    gate.close(a.e.tenant, "operator")
    assert seen(b)["reason"] == "long_runs_closed"
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp() WHERE phase='queued'")
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "idle"
    gate.open(a.e.tenant, "operator")
    own(a, "UPDATE inv.node_execution_limits SET protocol_max=1,max_concurrent=1")
    assert seen(b)["reason"] == "node_long_run_unsupported"
    own(a, "UPDATE inv.node_execution_limits SET protocol_max=2,max_concurrent=2")
    assert seen(b)["reason"] == "no_recorded_blocker"
    own(a, "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp() WHERE phase='queued'")
    assert a.worker.once(a.e.tenant, command_id=b.command["commandId"]) == "progress"
    assert seen(b) is None


def assign(a, *projects):
    for project in projects:
        own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true) "
               "ON CONFLICT DO NOTHING", (a.e.tenant, project, a.e.node))


def neighbour(a):
    """The same people, Node and limits in a second project, with its own approved Run."""
    other = new_id("prj")
    own(a, "INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (a.e.tenant, other))
    for name in ("requester", "alice", "bob"):
        own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
            VALUES(%s,%s,%s,%s,true)""", (a.e.tenant, other, name, name == "requester"))
    n = SimpleNamespace(**vars(a))
    n.e = SimpleNamespace(**{**vars(a.e), "project": other})
    n.workload = {**deepcopy(a.workload), "projectId": other}
    n.policy = {**a.policy, "decisionId": str(uuid4()), "projectId": other, "actionDigest": action_digest(n.workload)}
    return second_run(n, 9)


def seen(a, x):
    return ResultView(a.e.db).result(a.people["requester"], x.run["runId"], x.e.project).get("waiting")


def steady(waits):
    return {k: v for k, v in waits.items() if k != "observedAt"}


def test_another_project_on_the_same_node_learns_no_use_and_no_kind(long):
    a, n = long, neighbour(long)
    control, reader = Control(a.e.db), a.people["requester"]
    only_there = replace(reader, subject_id="only-there")
    own(a, "INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_approve) VALUES(%s,%s,%s,true)",
        (a.e.tenant, n.e.project, "only-there"))
    slots = lambda: serve_node_slots(control, only_there, n.e.project)["nodes"]  # noqa: E731
    assert slots() == []  # Not assigned.
    assign(a, a.e.project, n.e.project)
    idle = slots()
    assert idle == [{"nodeId": a.e.node, "limit": 2, "usedByProject": 0}]
    queued(n)
    waits = seen(a, n)
    assert waits["reason"] == "no_recorded_blocker"
    queued(a)
    assert a.worker.once(a.e.tenant, command_id=a.command["commandId"]) == "progress"
    # One of two places taken by the other project: nothing a reader here gets has changed.
    assert slots() == idle and steady(seen(a, n)) == steady(waits)
    second = second_run(a)
    queued(second)
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    full = seen(a, n)
    busy = {"reason": "node_busy", "nodeId": a.e.node, "slots": None, "startNotAfter": waits["startNotAfter"]}
    assert steady(full) == busy
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=2")
    assert a.worker.once(a.e.tenant, command_id=second.command["commandId"]) == "progress"
    assert steady(seen(a, n)) == busy  # Two of theirs read exactly like one.
    # The project that holds every place itself is told so.
    third = second_run(a, 3)
    queued(third)
    assert (seen(a, third)["reason"], seen(a, third)["slots"]["usedByProject"]) == ("node_slots_full", 2)
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    assert slots() == [{"nodeId": a.e.node, "limit": 1, "usedByProject": 0}]
    assert serve_node_slots(control, reader, a.e.project)["nodes"] == [
        {"nodeId": a.e.node, "limit": 1, "usedByProject": 2}]
    for private in (a.run["runId"], a.command["commandId"], a.e.project):
        assert private not in json.dumps([full, slots()])
    for denied in (lambda: serve_node_slots(control, only_there, a.e.project),
                   lambda: ResultView(a.e.db).result(only_there, a.run["runId"], a.e.project),
                   lambda: ResultView(a.e.db).result(only_there, a.run["runId"], n.e.project)):
        with pytest.raises(DomainError) as refused:
            denied()
        assert refused.value.status in (403, 404)
    # Unassigned while it waits: neither endpoint shows this Node's numbers or its state any more.
    own(a, "UPDATE inv.project_nodes SET enabled=false WHERE project_id=%s", (n.e.project,))
    gone = seen(a, n)
    assert slots() == [] and (gone["reason"], gone["slots"]) == ("node_not_assigned", None)


def test_a_short_run_is_named_only_to_its_own_project(gateway):  # noqa: F811
    a, n = gateway, neighbour(gateway)
    assign(a, a.e.project, n.e.project)
    b = second_run(a)
    queued(a), queued(b), queued(n)
    assert seen(a, b)["reason"] == seen(a, n)["reason"] == "no_recorded_blocker"
    assert a.queue.acquire(a.e.tenant, command_id=a.command["commandId"]) is not None
    for waiting_run in (b, n):
        assert a.queue.acquire(a.e.tenant, command_id=waiting_run.command["commandId"]) is None
    assert (seen(a, b)["reason"], seen(a, b)["slots"]) == (
        "node_short_run_active", {"nodeId": a.e.node, "limit": 1, "usedByProject": 1})
    found = steady(seen(a, n))
    # The very form a long run gets.
    assert found == {"reason": "node_busy", "nodeId": a.e.node, "slots": None, "startNotAfter": found["startNotAfter"]}


def short_run(x, number):
    """A run of at most 30 s, which starts by the rule for short runs on the same Node."""
    s = SimpleNamespace(**vars(x))
    s.profile = replace(x.profile, renewable=False, max_timeout_seconds=30)
    s.gateway = ToolGateway(x.e.db, s.profile)
    return second_run(s, number)


def test_the_busy_answer_is_one_for_every_kind_and_number_of_other_runs(long):
    a, n = long, neighbour(long)
    assign(a, a.e.project, n.e.project)
    brief, theirs, more = short_run(n, 8), short_run(a, 4), second_run(a, 5)
    for run in (n, brief, theirs, more):
        queued(run)
    assert (session(n) is None, session(brief) is None) == (False, True)

    def answers():
        return [{k: v for k, v in seen(a, x).items() if k not in ("observedAt", "startNotAfter")} for x in (n, brief)]

    busy = {"reason": "node_busy", "nodeId": a.e.node, "slots": None}
    # Their long run only: a short start is not held by it, so nothing is claimed about one.
    assert a.worker.once(a.e.tenant, command_id=more.command["commandId"]) == "progress"
    own(a, "UPDATE inv.node_execution_limits SET max_concurrent=1")
    long_waits, brief_waits = answers()
    assert (long_waits, brief_waits["reason"]) == (busy, "no_recorded_blocker")
    # And their short run beside it: another kind and another number, the same words for both.
    assert theirs.queue.acquire(a.e.tenant, command_id=theirs.command["commandId"]) is not None
    assert answers() == [busy, busy]


def test_reading_why_a_run_waits_blocks_no_admission_cancel_or_renewal(long, monkeypatch):
    a, b, c = long, second_run(long), second_run(long, 3)
    running(a)
    queued(b)
    assign(a, a.e.project)
    statements = []

    def computing(run, work):
        """Do ``work`` while the answer has been computed and its transaction is still open."""
        class Held:
            @staticmethod
            @contextmanager
            def transaction(tenant):
                with a.e.db.transaction(tenant) as conn:
                    yield conn
                    statements.append(work())
        return run_waiting.read(Held, a.e.tenant, run.run["runId"])

    age(a, 11)
    # Admission of c, start of b, renewal of a and cancellation of c, each under an open read.
    assert computing(c, lambda: queued(c))[1]["reason"] == "not_submitted"
    assert computing(b, lambda: a.worker.once(a.e.tenant, command_id=b.command["commandId"]))
    assert computing(c, lambda: sweep(a))[1]["reason"] == "node_slots_full"
    assert computing(c, lambda: cancel(c))
    assert statements[1:3] == ["progress", [1]]
    assert (state(b), state(c)) == ("running", "cancelled")

    # The other way round: rows held by a writer do not delay the calculation, and the
    # transaction that locks the Run and the grant starts only after it is finished.
    d = second_run(a, 4)
    with psycopg.connect(a.e.owner) as held:
        held.execute("SELECT 1 FROM inv.runs WHERE run_id=%s FOR UPDATE", (d.run["runId"],))
        held.execute("SELECT 1 FROM inv.project_grants WHERE tenant_id=%s FOR UPDATE", (a.e.tenant,))
        assert run_waiting.read(a.e.db, a.e.tenant, d.run["runId"])[1]["reason"] == "not_submitted"
    real, free = run_waiting.read, []

    def unlocked(*args):
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("SELECT 1 FROM inv.runs WHERE run_id=%s FOR UPDATE NOWAIT", (d.run["runId"],))
            conn.execute("SELECT 1 FROM inv.project_grants WHERE tenant_id=%s FOR UPDATE NOWAIT", (a.e.tenant,))
            free.append(True)
        return real(*args)

    monkeypatch.setattr(run_waiting, "read", unlocked)
    assert seen(a, d)["reason"] == "not_submitted" and free == [True]
