"""Isolated contract checks for the core outbox, inbox and mirror consumer.

The core (``public.outbox_events``/``public.inbox_events``,
``saintvision.services.evidence``) is a separate boundary from the kernel's
``inv.outbox``/``inv.consumer_inbox``.  The PostgreSQL suites exercise the
core boundary against a real database.  These checks need no database: they
drive the functions with in-process fakes and pin behaviour that no other test
covers, so the S04-DB O1/O2 prerequisites (publisher, broker, consumer, E1) can
be built against a known contract.

Publisher settlements accept only a ``pending`` source row: a late or duplicate
report never regresses a published row, a parked ``failed`` row leaves only
through the audited O6 disposition, and stored broker errors are redacted
before truncation.  The PostgreSQL suite repeats these on a real database.
"""

from __future__ import annotations

import ast
import datetime as dt
from pathlib import Path
import re
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy.dialects import postgresql

from saintvision.adapters.tracking import MirrorResult
from saintvision.errors import GRAPH_INVALID_TRANSITION, InvError
from saintvision.services import evidence as evidence_service
from saintvision.services import tracking as tracking_service
from saintvision.tracking.canonical import canonical_digest
from saintvision.tracking.codes import TRACK_UNAVAILABLE

ROOT = Path(__file__).resolve().parents[2]
TENANT = uuid.UUID("00000000-0000-4000-8000-000000000001")
NOW = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)


class _RecordingSession:
    """Just enough of a Session for the outbox helpers: no database."""

    def __init__(self, rows=None, scalars=()):
        self.rows = dict(rows or {})
        self.calls = []
        self._scalars = list(scalars)

    def get(self, model, key, **options):
        self.calls.append(("get", model.__name__, key, options))
        return self.rows.get(key)

    def execute(self, statement, params=None):
        self.calls.append(("execute", statement, params))

    def scalar(self, statement):
        self.calls.append(("scalar", statement))
        return self._scalars.pop(0)

    def scalars(self, statement):
        self.calls.append(("scalars", statement))
        return SimpleNamespace(all=lambda: [])

    def add(self, row):
        self.calls.append(("add", row))

    def flush(self):
        self.calls.append(("flush",))


def _row(status="pending", attempts=0):
    return SimpleNamespace(
        status=status, publish_attempts=attempts, published_at=None, last_error=None
    )


def _inserted_values(session):
    (call,) = [c for c in session.calls if c[0] == "execute"]
    return call[1].compile().params


# --- producer -------------------------------------------------------------


def test_enqueue_keeps_event_identity_apart_from_the_row_and_redacts_payload():
    session = _RecordingSession()
    event_id = evidence_service.enqueue_event(
        session,
        tenant_id=TENANT,
        event_type="inv.run.succeeded",
        aggregate_type="run",
        aggregate_id="run_01J00000000000000000000000",
        payload={"runId": "r", "apiToken": "never-store-this", "nested": {"password": "x"}},
        now=NOW,
    )
    values = _inserted_values(session)
    assert values["event_id"] == event_id
    assert values["outbox_id"] != event_id
    assert values["status"] == "pending" and values["publish_attempts"] == 0
    assert values["payload"] == {
        "runId": "r",
        "apiToken": "[redacted]",
        "nested": {"password": "[redacted]"},
    }


def test_enqueue_refuses_an_unnamespaced_type_before_writing():
    session = _RecordingSession()
    with pytest.raises(InvError):
        evidence_service.enqueue_event(
            session,
            tenant_id=TENANT,
            event_type="run.succeeded",
            aggregate_type="run",
            aggregate_id="run_x",
            payload={},
            now=NOW,
        )
    assert session.calls == []


def _module_constants(tree):
    constants = {}
    for node in tree.body:
        target = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant):
            constants[target.id] = value.value
    return constants


def _emitted_event_types():
    """Every event type the core passes to ``enqueue_event``, resolved statically."""
    found = {}
    for path in sorted((ROOT / "src" / "saintvision").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = _module_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name != "enqueue_event":
                continue
            (keyword,) = [k for k in node.keywords if k.arg == "event_type"]
            value = keyword.value
            if isinstance(value, ast.Constant):
                event_type = value.value
            else:
                assert isinstance(value, ast.Name), ast.dump(value)
                event_type = constants[value.id]
            found.setdefault(event_type, []).append(path.relative_to(ROOT).as_posix())
    return found


def test_core_emits_exactly_three_event_types_none_of_them_inv_run_completed():
    """The E1 registry the criteria require has to cover exactly these types.

    The criteria's O2 example names ``inv.run.completed``, which the core never
    emits: completion is ``inv.run.succeeded`` or ``inv.run.failed``.
    """
    emitted = _emitted_event_types()
    assert emitted == {
        "inv.run.succeeded": ["src/saintvision/services/runs.py"],
        "inv.run.failed": ["src/saintvision/services/runs.py"],
        "inv.mlflow.mirror.requested": ["src/saintvision/services/tracking.py"],
    }
    assert "inv.run.completed" not in emitted


# --- publisher helpers ----------------------------------------------------


def test_claim_is_pending_oldest_first_skip_locked_and_tenant_scoped_only_by_rls():
    session = _RecordingSession()
    assert evidence_service.claim_pending_events(session, limit=7) == []
    (call,) = session.calls
    sql = str(call[1].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "WHERE outbox_events.status = 'pending'" in sql
    assert re.search(r"ORDER BY outbox_events\.created_at\s+LIMIT 7\b", sql)
    assert sql.rstrip().endswith("FOR UPDATE SKIP LOCKED")
    # No tenant predicate: a publisher sees what its session's RLS scope allows.
    assert "tenant_id" not in sql.split("WHERE", 1)[1]


def test_publish_failures_stay_pending_until_the_budget_then_park_with_a_bounded_error():
    row = _row()
    session = _RecordingSession({"o1": row})
    for attempt in (1, 2):
        assert evidence_service.mark_publish_failed(session, "o1", error="x" * 900, max_attempts=3)
        assert (row.status, row.publish_attempts) == ("pending", attempt)
    assert len(row.last_error) == evidence_service.LAST_ERROR_MAX_CHARS == 500
    assert evidence_service.mark_publish_failed(session, "o1", error="down", max_attempts=3)
    assert (row.status, row.publish_attempts, row.last_error) == ("failed", 3, "down")


def test_a_successful_publish_counts_as_an_attempt():
    row = _row(attempts=2)
    assert evidence_service.mark_published(_RecordingSession({"o1": row}), "o1", now=NOW)
    assert (row.status, row.publish_attempts, row.published_at) == ("published", 3, NOW)


def test_unknown_outbox_rows_are_ignored_by_both_publish_results():
    session = _RecordingSession()
    assert evidence_service.mark_published(session, "missing", now=NOW) is False
    assert evidence_service.mark_publish_failed(session, "missing", error="e") is False
    assert [c[0] for c in session.calls] == ["get", "get"]


@pytest.mark.parametrize(
    "settle",
    [
        lambda s: evidence_service.mark_published(s, "o1", now=NOW),
        lambda s: evidence_service.mark_publish_failed(s, "o1", error="e"),
    ],
    ids=["published", "failed"],
)
def test_settlements_lock_and_reread_the_row(settle):
    session = _RecordingSession({"o1": _row()})
    settle(session)
    assert session.calls == [
        ("get", "OutboxEvent", "o1", {"with_for_update": True, "populate_existing": True})
    ]


@pytest.mark.parametrize("attempts", [1, 9])
def test_a_late_failure_report_cannot_unpublish_a_published_row(attempts):
    row = _row(status="published", attempts=attempts)
    row.published_at = NOW
    assert (
        evidence_service.mark_publish_failed(
            _RecordingSession({"o1": row}), "o1", error="timeout", max_attempts=attempts + 1
        )
        is False
    )
    assert (row.status, row.publish_attempts, row.last_error, row.published_at) == (
        "published",
        attempts,
        None,
        NOW,
    )


def test_a_duplicate_success_report_neither_moves_the_time_nor_counts_an_attempt():
    row = _row(status="published", attempts=1)
    row.published_at = NOW
    later = NOW + dt.timedelta(minutes=5)
    assert evidence_service.mark_published(_RecordingSession({"o1": row}), "o1", now=later) is False
    assert (row.status, row.publish_attempts, row.published_at) == ("published", 1, NOW)


def test_a_parked_row_cannot_be_marked_published_without_disposition():
    row = _row(status="failed", attempts=10)
    row.last_error = "budget spent"
    with pytest.raises(InvError) as raised:
        evidence_service.mark_published(_RecordingSession({"o1": row}), "o1", now=NOW)
    assert raised.value.code == GRAPH_INVALID_TRANSITION
    assert raised.value.status == 409 and raised.value.retryable is False
    assert "disposition" in str(raised.value)
    assert (row.status, row.publish_attempts, row.published_at, row.last_error) == (
        "failed",
        10,
        None,
        "budget spent",
    )


def test_a_failure_report_for_a_parked_row_adds_no_attempt():
    row = _row(status="failed", attempts=10)
    row.last_error = "budget spent"
    assert (
        evidence_service.mark_publish_failed(_RecordingSession({"o1": row}), "o1", error="again")
        is False
    )
    assert (row.status, row.publish_attempts, row.last_error) == ("failed", 10, "budget spent")


def test_a_broker_error_is_redacted_before_it_is_stored():
    row = _row()
    assert evidence_service.mark_publish_failed(
        _RecordingSession({"o1": row}),
        "o1",
        error="publish refused: Authorization: Bearer eyJhbGciOi.secret-part "
        "key=sk-ABCDEFGHIJKLMNOPQRSTUV password=hunter2-broker",
    )
    assert "eyJhbGciOi" not in row.last_error
    assert "sk-ABCDEFGHIJKLMNOPQRSTUV" not in row.last_error
    assert "hunter2-broker" not in row.last_error
    assert row.last_error.startswith("publish refused: [redacted]")


def test_redaction_runs_before_truncation_so_a_secret_at_the_boundary_is_removed():
    # Truncating first would leave "sk-" plus 7 characters, too short for the
    # key pattern, so the fragment would be stored.
    secret = "sk-" + "A" * 40
    error = "x" * 489 + " " + secret
    row = _row()
    evidence_service.mark_publish_failed(_RecordingSession({"o1": row}), "o1", error=error)
    assert row.last_error == "x" * 489 + " [redacted]"
    assert len(row.last_error) == 500 and "sk-" not in row.last_error


# --- consumers ------------------------------------------------------------


def test_inbox_claim_inserts_without_reading_first():
    session = _RecordingSession()
    evidence_service.mark_processed(
        session,
        tenant_id=TENANT,
        consumer="mirror",
        event_id="outbox_01J00000000000000000000000",
        event_type="inv.run.succeeded",
        now=NOW,
    )
    (call,) = session.calls
    assert call[0] == "execute"
    assert call[1].table.name == "inbox_events"
    assert call[1].compile().params["consumer"] == "mirror"


def _intent(event_id="outbox_E"):
    return SimpleNamespace(
        tenant_id=TENANT,
        intent_id="mirror_intent_I",
        subject_kind="experiment",
        project_id=None,
        payload={"k": "v"},
        payload_sha256=canonical_digest({"k": "v"}),
        outbox_event_id=event_id,
    )


class _UnavailableSink:
    def __init__(self, journal):
        self.journal = journal

    def find(self, intent_id):
        self.journal.append(("sink.find", intent_id))
        return None

    def mirror(self, record):
        self.journal.append(("sink.mirror", record.intent_id))
        return MirrorResult(tracking_service.MirrorStatus.UNAVAILABLE, error_code=TRACK_UNAVAILABLE)


def _deliver_once(event, prior_attempts):
    """Run the mirror consumer once with an in-process session and sink."""
    journal = []
    session = _RecordingSession(scalars=[_intent(), None, prior_attempts])
    original_add = session.add

    def add(row):
        journal.append(("db.add", row.delivery_no))
        original_add(row)

    session.add = add
    configuration = SimpleNamespace(
        readiness=SimpleNamespace(configured=True),
        settings=SimpleNamespace(experiment_prefix="inv", tracking_uri_sha256="e" * 64),
    )
    attempt = tracking_service.deliver_outbox_event(
        session,
        event=event,
        tenant_id=TENANT,
        identity=None,
        worker_id="w1",
        now=NOW,
        configuration=configuration,
        sink_factory=lambda *a, **k: _UnavailableSink(journal),
    )
    return attempt, journal


@pytest.fixture
def _offline_sink(monkeypatch):
    monkeypatch.setattr(
        tracking_service,
        "resolve_sink",
        lambda session, *, sink_factory, **_: sink_factory(),
    )


def test_mirror_delivery_number_comes_from_the_outbox_attempt_count(_offline_sink):
    event = SimpleNamespace(
        event_type=tracking_service.MIRROR_EVENT_TYPE,
        aggregate_id="mirror_intent_I",
        payload={"intentId": "mirror_intent_I"},
        event_id="outbox_E",
        publish_attempts=4,
    )
    attempt, _ = _deliver_once(event, prior_attempts=0)
    assert (attempt.delivery_no, attempt.attempt_no, attempt.status) == (5, 1, "unavailable")


def test_a_broker_redelivery_of_one_publish_reuses_the_delivery_number_after_the_sink(
    _offline_sink,
):
    """Redelivering one publish repeats ``delivery_no`` and calls the sink again.

    Nothing but the publisher's failure count advances ``publish_attempts``, so
    two broker deliveries of the same publish both compute delivery 1.  The
    second reaches the sink before its attempt row meets
    ``uq_mlflow_mirror_attempts_delivery``.  Find-before-mirror keeps the
    remote side idempotent, but the transaction then fails on the duplicate.
    A broker integration must map its delivery identity onto ``delivery_no``.
    """
    event = SimpleNamespace(
        event_type=tracking_service.MIRROR_EVENT_TYPE,
        aggregate_id="mirror_intent_I",
        payload={"intentId": "mirror_intent_I"},
        event_id="outbox_E",
        publish_attempts=0,
    )
    first, first_journal = _deliver_once(event, prior_attempts=0)
    second, second_journal = _deliver_once(event, prior_attempts=1)
    assert first.delivery_no == second.delivery_no == 1
    assert (first.attempt_no, second.attempt_no) == (1, 2)
    expected = [("sink.find", "mirror_intent_I"), ("sink.mirror", "mirror_intent_I"), ("db.add", 1)]
    assert first_journal == second_journal == expected


def test_mirror_consumer_refuses_foreign_events_before_any_sink_call(_offline_sink):
    base = dict(
        aggregate_id="mirror_intent_I",
        event_id="outbox_E",
        publish_attempts=0,
    )
    with pytest.raises(ValueError, match="not a mirror event"):
        _deliver_once(
            SimpleNamespace(event_type="inv.run.succeeded", payload={"intentId": "x"}, **base), 0
        )
    with pytest.raises(tracking_service.DeliveryIdentityError):
        _deliver_once(
            SimpleNamespace(
                event_type=tracking_service.MIRROR_EVENT_TYPE,
                payload={"intentId": "mirror_intent_OTHER"},
                **base,
            ),
            0,
        )
