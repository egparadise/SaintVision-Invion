"""Real receipt, lease, checkpoint, and recovery transactions with synthetic v2 transport."""

import base64
import hashlib

import pytest

from inv import checkpoint_recovery, live_checkpoint
from inv.containment import ContainmentReconciler
from inv.observation import NodeObservation
from inv.result_view import ResultView
from inv.dispatch import DeliveryWorker
from inv.errors import DomainError
from inv.object_store import LOCAL_PROVIDER_ID
from inv.workspace_files import canonical
from test_long_runs_real_pg import (
    approval,
    gateway,
    long,
    own,
    fetch,
    poll,
    state,
    WORKSPACE,
    cancel,
    age,
    sweep,
    session,
    delivery,
    prolong,
    REVOCATIONS,
)
from test_dispatch_queue import queued

pytestmark = pytest.mark.postgres


class Files:
    provider_id = LOCAL_PROVIDER_ID

    def __init__(self):
        self.objects = {}

    def put(self, key, data, sha):
        assert hashlib.sha256(data).hexdigest() == sha
        assert self.objects.setdefault(key, data) == data

    def get(self, key, sha, size):
        data = self.objects[key]
        if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
            raise DomainError("STORE-0005", "Changed object")
        return data


def snapshot(value):
    files = []
    for path, raw in [(live_checkpoint.MARKER, b"1"), ("progress", value)]:
        files.append(
            dict(
                path=path,
                executable=False,
                sha256=hashlib.sha256(raw).hexdigest(),
                sizeBytes=len(raw),
                dataBase64=base64.b64encode(raw).decode(),
            )
        )
    data = canonical(
        dict(format="workspace-snapshot:1", workspaceId=WORKSPACE, directories=[], files=files)
    )
    return dict(
        sizeBytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        dataBase64=base64.b64encode(data).decode(),
    )


@pytest.fixture
def live(long, monkeypatch):
    a = long
    own(a, "INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)", (a.e.tenant, a.e.project, 1048576))
    a.files = Files()
    a.worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.files)
    # The base long-run fixture has no Workspace. Exercise its delivery and stop
    # machinery with the same synthetic launch on both sides of the provider.
    a.launch = dict(
        workspaceId=WORKSPACE, workspaceInput=snapshot(b"0"), imageDigest="sha256:" + "a" * 64
    )
    for module in (live_checkpoint, checkpoint_recovery):
        monkeypatch.setattr(module, "launch_for", lambda _: a.launch)
    a.fake.checkpoint_support = lambda channel, image, *, timeout: dict(imageDigest=image, supported=True)
    a.requests = []

    def reply(channel, request):
        a.requests.append(request)
        if request["sequence"] > 2:
            return None
        return dict(
            **request,
            inputSha256=a.launch["workspaceInput"]["sha256"],
            **snapshot(str(request["sequence"]).encode()),
        )

    a.fake.long_checkpoint = reply
    queued(a)
    return a


@pytest.mark.parametrize(
    "mode", ["normal", "changed", "cancel", "quarantine", "total_limit", "unknown", "not_published"]
)
def test_receipt_gates_recovery(live, mode):
    a = live
    if mode == "not_published":
        a.fake.long_checkpoint = lambda *_: None
    assert a.worker.once(a.e.tenant) == "progress"
    assert poll(a) == "progress"
    command = a.command["commandId"]
    if mode != "not_published":
        assert [r["sequence"] for r in a.requests] == [1, 2, 3]
        assert fetch(a, "SELECT count(*) AS n FROM inv.checkpoints")["n"] == 2
        a.worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.files)
        assert poll(a) == "progress"
        assert [r["sequence"] for r in a.requests] == [1, 2, 3, 3]
    assert state(a) == "running"
    if mode == "changed":
        a.files.objects = dict.fromkeys(a.files.objects, b"changed")
    if mode == "cancel":
        cancel(a)
    if mode == "quarantine":
        own(a, "UPDATE inv.nodes SET status='quarantined'")
    cause = mode if mode in {"total_limit", "unknown"} else "renewal_expired"
    a.fake.stop(command, cause, reason="timeout", code=123)
    assert poll(a) == "stopped"
    assert state(a) == {"normal": "recovering", "cancel": "cancelled"}.get(mode, "failed")
    if state(a) == "failed":
        with a.e.db.transaction(a.e.tenant) as conn:
            run = conn.execute("SELECT * FROM inv.runs WHERE run_id=%s", (a.run["runId"],)).fetchone()
            result = {}
            checkpoint_recovery.describe(conn, run, result)
            assert result["resumeUnavailable"] == {
                "not_published": "no_checkpoint", "changed": "checkpoint_unusable",
            }.get(mode, "unknown")
    assert not fetch(a, "SELECT 1 FROM inv.resource_leases WHERE released_at IS NULL")
    assert len(a.fake.starts) == 1
    assert a.worker.outputs.once(a.e.tenant) == "idle"


def test_unsupported_image_never_starts(live):
    a = live
    a.fake.checkpoint_support = lambda channel, image, *, timeout: dict(imageDigest=image, supported=False)
    assert a.worker.once(a.e.tenant) == "uncertain"
    assert state(a) == "cancelled" and not a.fake.starts and not a.requests
    view = ResultView(a.e.db).result(a.people["requester"], a.run["runId"], a.e.project)
    assert view["evidence"]["action"] == "before-execution.checkpoint-unsupported"
    assert view["evidence"]["result"] == "denied"
    assert delivery(a)["last_error_code"] == "NODE-0074"


def test_late_publication_loses_to_cancellation(live):
    a = live
    original = a.fake.long_checkpoint

    def withdraw(channel, request):
        response = original(channel, request)
        cancel(a)
        return response

    a.fake.long_checkpoint = withdraw
    assert a.worker.once(a.e.tenant) == "progress"
    poll(a)
    assert state(a) == "cancelled"
    assert not fetch(a, "SELECT 1 FROM inv.checkpoints")
    assert not fetch(a, "SELECT 1 FROM inv.storage_objects")


def test_lost_contact_without_receipt_never_recovers(live):
    a = live
    assert a.worker.once(a.e.tenant) == "progress"
    assert poll(a) == "progress"
    assert fetch(a, "SELECT count(*) AS n FROM inv.checkpoints")["n"] == 2
    age(a, 660)
    assert sweep(a) == [] and state(a) == "running"
    assert (
        fetch(a, "SELECT count(*) AS n FROM inv.resource_leases WHERE released_at IS NULL")["n"]
        == 2
    )
    assert not fetch(a, "SELECT 1 FROM inv.node_stop_receipts")


def test_stale_observation_cannot_publish(live):
    a = live
    original = a.fake.long_checkpoint

    def expired(channel, request):
        response = original(channel, request)
        age(a, 60)
        return response

    a.fake.long_checkpoint = expired
    assert a.worker.once(a.e.tenant) == "progress"
    poll(a)
    assert not fetch(a, "SELECT 1 FROM inv.checkpoints")
    assert not fetch(a, "SELECT 1 FROM inv.storage_objects")


def test_an_old_poll_cannot_publish_after_the_receipt(live):
    a = live
    assert a.worker.once(a.e.tenant) == "progress"
    own(
        a,
        "UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp() WHERE phase='uncertain'",
    )
    attempt = a.worker.queue.acquire(a.e.tenant)
    channel = a.delivery.channels.snapshot(attempt.node, observation_only=True)
    a.delivery.long_runs.deliver(attempt, checkpoint_provider=a.files)
    a.worker.queue.finish(attempt)
    assert len(a.requests) == 3
    a.fake.stop(a.command["commandId"], "renewal_expired", reason="timeout", code=123)
    assert poll(a) == "stopped"
    assert state(a) == "recovering"
    with pytest.raises(DomainError):
        live_checkpoint.poll(a.e.db, a.files, a.fake, channel, attempt, a.launch)
    assert len(a.requests) == 3
    assert fetch(a, "SELECT count(*) AS n FROM inv.checkpoints")["n"] == 2


@pytest.mark.parametrize("code", ["NODE-0073", "NODE-0074", "renewal_not_configured"])
def test_checkpoint_refusal_preserves_running_start(live, code, caplog):
    from inv.sessions import RenewalNotConfigured

    a = live
    start = a.fake.long_start

    def running(channel, request):
        status = start(channel, request)
        command = status["commandId"]
        a.fake.runs[command].update(state="running", accepted=1)
        return a.fake._status(command)

    def refuse(channel, request):
        a.requests.append(request)
        if code == "renewal_not_configured":
            raise RenewalNotConfigured("synthetic private detail")
        raise DomainError(code, "synthetic private detail")

    a.fake.long_start = running
    a.fake.long_checkpoint = refuse
    assert a.worker.once(a.e.tenant) == "progress"
    assert f"checkpoint_poll_deferred {code}" in caplog.text
    assert "synthetic private detail" not in caplog.text
    assert len(a.requests) == len(a.fake.starts) == 1
    assert state(a) == "running"
    assert fetch(a, "SELECT acked_sequence FROM inv.execution_sessions")["acked_sequence"] == 1


@pytest.mark.parametrize("failures", [1, 3])
def test_recovery_rechecks_transient_storage(live, failures):
    a = live
    assert a.worker.once(a.e.tenant) == "progress"
    assert poll(a) == "progress"
    get = a.files.get
    calls = []

    def temporary(*args):
        calls.append(1)
        if len(calls) <= failures:
            raise DomainError("STORE-0001", "Unavailable", 503, True)
        return get(*args)

    a.files.get = temporary
    a.fake.stop(a.command["commandId"], "renewal_expired", reason="timeout", code=123)
    assert poll(a) == "stopped"
    assert state(a) == "running"
    for i in range(1, min(failures+1, 3)):
        own(a, "UPDATE inv.output_ingestions SET next_attempt_at=clock_timestamp()")
        a.worker.outputs.once(a.e.tenant)
    assert len(calls) == min(failures+1, 3)
    assert state(a) == ("recovering" if failures == 1 else "failed")
    assert a.worker.outputs.once(a.e.tenant) == "idle"


def test_support_retries_within_original_start_budget(live, monkeypatch):
    from inv import long_runs

    a = live
    clock = [0.0]
    calls = []
    monkeypatch.setattr(long_runs, "monotonic", lambda: clock[0])
    monkeypatch.setattr(long_runs, "sleep", lambda delta: clock.__setitem__(0, clock[0]+delta))
    start = a.delivery.long_runs._start

    def support(channel, image, *, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            clock[0] += timeout
            raise DomainError("NODE-0030", "No answer", 503)
        return dict(imageDigest=image, supported=True)

    def observe(attempt, channel, request, limit):
        assert limit == min(long_runs.START_RETRY_SECONDS, attempt.start_seconds - 1)
        assert 0 < clock[0] < limit
        return start(attempt, channel, request, limit)

    a.fake.checkpoint_support = support
    monkeypatch.setattr(a.delivery.long_runs, "_start", observe)
    assert a.worker.once(a.e.tenant) == "progress"
    assert len(calls) == 2 and len(a.fake.starts) == 1


@pytest.mark.parametrize("mode", ["refused", "mismatch", "storage"])
def test_other_preflight_errors_do_not_label_the_image_unsupported(live, mode):
    a = live

    def support(channel, image, *, timeout):
        if mode == "refused":
            raise DomainError("NODE-0074", "Refused", 409)
        return dict(imageDigest="sha256:" + "b" * 64, supported=False)

    if mode == "storage":
        a.worker = DeliveryWorker(a.e.db, a.delivery)
    a.fake.checkpoint_support = support
    assert a.worker.once(a.e.tenant) == "uncertain"
    assert not a.fake.starts
    view = ResultView(a.e.db).result(a.people["requester"], a.run["runId"], a.e.project)
    suffix = "refused" if mode == "refused" else "error"
    assert view["evidence"]["action"] == "before-execution.transmission-" + suffix


def disconnect(a, seconds):
    assert a.worker.once(a.e.tenant) == "progress"
    assert poll(a) == "progress"
    prolong(a)
    own(a, f"UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '{seconds} seconds'")
    changed = NodeObservation(a.e.db, a.fake).mark_offline(a.e.tenant)
    assert (a.e.node in changed) == (seconds > 45)
    age(a, seconds)


def held(a):
    return fetch(a, """SELECT count(*) AS n, min(expires_at) AS earliest, max(expires_at) AS latest
        FROM inv.resource_leases WHERE released_at IS NULL""")


@pytest.mark.parametrize("seconds", [30, 46, 70, 300, 720])
@pytest.mark.parametrize("published", [True, False])
def test_reconnect_requires_a_receipt_and_verified_progress(live, seconds, published):
    a = live
    if not published:
        a.fake.long_checkpoint = lambda *_: None
    disconnect(a, seconds)
    if seconds == 30:
        # A failed status call precedes the node-wide offline mark.
        a.fake.fault["status"] = [DomainError("NODE-0030", "No reply", 503)]
        assert poll(a) == "uncertain"
        before = session(a)
        assert sweep(a) == [] and session(a)["last_not_after"] == before["last_not_after"]
        assert poll(a) == "progress"
        age(a, 11)
        assert sweep(a) == [1]
        assert session(a)["last_sequence"] == 2
        age(a, 55)
    else:
        own(a, REVOCATIONS["lease"])
    leases = held(a)
    assert leases["n"] == 2
    for _ in range(2):
        before = session(a)
        assert sweep(a) == [] and state(a) == "running"
        after = session(a)
        for key in ("last_sequence", "last_not_after", "total_not_after", "last_issued_at", "ended_reason"):
            assert before[key] == after[key]
        assert after["ended_reason"] is None and delivery(a)["operation"] == "observe"
        assert held(a) == leases
        age(a, 11)
    own(a, "UPDATE inv.nodes SET status='online',heartbeat_at=clock_timestamp()")
    assert sweep(a) == [] and state(a) == "running" and held(a) == leases
    a.fake.stop(a.command["commandId"], "renewal_expired", reason="timeout", code=123)
    assert poll(a) == "stopped"
    assert state(a) == ("recovering" if published else "failed")
    assert held(a)["n"] == 0 and len(a.fake.starts) == 1


@pytest.mark.parametrize("cause", ["requester", "approver", "channel", "certificate", "quarantined", "cancel", "kill"])
def test_offline_still_honors_withdrawal(live, cause):
    a = live
    disconnect(a, 300)
    assert sweep(a) == [] and state(a) == "running"
    if cause == "cancel":
        cancel(a)
    elif cause == "kill":
        own(a, "UPDATE inv.tenant_controls SET kill_switch=true")
        assert ContainmentReconciler(a.e.db).once(a.e.tenant) == "cancelled"
    else:
        assert own(a, REVOCATIONS[cause])
    age(a, 11)
    assert sweep(a) == [] and not a.fake.renewals
    cancelled = cause in {"cancel", "kill"}
    assert state(a) == ("cancelled" if cancelled else "failed")
    assert session(a)["ended_reason"] == ("cancelled" if cancelled else "authority_lost")
    assert held(a)["n"] == 2 and not fetch(a, "SELECT 1 FROM inv.node_stop_receipts")


def test_offline_before_the_last_issued_deadline_holds_without_renewing(live):
    a = live
    disconnect(a, 11)
    a.fake.fault["renew"] = [DomainError("NODE-0030", "No answer", 503)]
    assert sweep(a) == [0]
    assert session(a)["last_sequence"] == 2 and session(a)["acked_sequence"] == 1
    own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '70 seconds'")
    assert a.e.node in NodeObservation(a.e.db, a.fake).mark_offline(a.e.tenant)
    for _ in range(3):
        age(a, 11)
        before, leases = session(a), held(a)
        assert sweep(a) == [] and state(a) == "running"
        assert session(a)["last_not_after"] == before["last_not_after"]
        assert session(a)["last_sequence"] == 2 and held(a) == leases
    assert a.fake.calls.count("renew") == 1
    a.fake.stop(a.command["commandId"], "renewal_expired", reason="timeout", code=123)
    assert poll(a) == "stopped" and state(a) == "recovering"


@pytest.mark.parametrize("outcome", ["within_window", "expired", "revoked", "disabled"])
def test_failed_polls_hold_across_error_codes_until_confirmed(live, outcome):
    a = live
    disconnect(a, 11 if outcome == "within_window" else 30)
    a.fake.fault["status"] = [
        DomainError("NODE-0030", "No response", 503),
        DomainError("NODE-0035", "Status mismatch", 502),
    ]
    leases = held(a)
    for code in ("NODE-0030", "NODE-0035"):
        assert poll(a) == "uncertain" and delivery(a)["last_error_code"] == code
        before = session(a)
        assert sweep(a) == [] and not a.fake.renewals
        assert session(a)["last_sequence"] == 1
        assert session(a)["last_not_after"] == before["last_not_after"] and held(a) == leases
        age(a, 11)
    if outcome in ("revoked", "disabled"):
        own(a, REVOCATIONS["channel" if outcome == "disabled" else "requester"])
        assert sweep(a) == [] and session(a)["ended_reason"] == "authority_lost"
        assert state(a) == "failed" and held(a) == leases
        return
    assert poll(a) == "progress" and delivery(a)["last_error_code"] is None
    if outcome == "within_window":
        assert sweep(a) == [1] and session(a)["last_sequence"] == 2
    else:
        assert sweep(a) == [] and session(a)["last_sequence"] == 1 and held(a) == leases


def test_unknown_instance_is_not_confirmation(live):
    a = live
    disconnect(a, 11)
    command = a.command["commandId"]
    previous = a.fake.runs.pop(command)
    assert poll(a) == "uncertain"
    assert sweep(a) == [] and session(a)["last_sequence"] == 1
    a.fake.runs[command] = previous
    age(a, 11)
    assert poll(a) == "progress"
    assert sweep(a) == [1] and session(a)["last_sequence"] == 2
