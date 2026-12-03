"""Isolated contract checks for the core outbox, inbox and mirror consumer.

The core (``public.outbox_events``/``public.inbox_events``,
``saintvision.services.evidence``) is a separate boundary from the kernel's
``inv.outbox``/``inv.consumer_inbox``.  The PostgreSQL suites exercise the
core boundary against a real database.  These checks need no database: they
drive the functions with in-process fakes and pin behaviour that no other test
covers, so the S04-DB O1/O2 prerequisites (publisher, broker, consumer, E1) can
be built against a known contract.

A publisher settlement must present the row's current publish claim token and
consumes it in the same UPDATE (0069): a stale, duplicate or superseded report
changes nothing, a parked ``failed`` row leaves only through the audited O6
disposition, and stored broker errors are redacted before truncation.  These
checks pin the statements; the PostgreSQL suites prove their effect.
"""

from __future__ import annotations

import ast
import dataclasses
import datetime as dt
from pathlib import Path
import re
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy.dialects import postgresql

from saintvision.adapters.tracking import MirrorResult
from saintvision.errors import GRAPH_INVALID_TRANSITION, VAL_SCHEMA, InvError
from saintvision.services import evidence as evidence_service
from saintvision.services import tracking as tracking_service
from saintvision.tracking.canonical import canonical_digest
from saintvision.tracking.codes import TRACK_UNAVAILABLE

ROOT = Path(__file__).resolve().parents[2]
TENANT = uuid.UUID("00000000-0000-4000-8000-000000000001")
NOW = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)


class _RecordingSession:
    """Just enough of a Session for the outbox helpers: no database."""

    def __init__(self, scalars=(), claim_rows=(), first=None):
        self.calls = []
        self._scalars = list(scalars)
        self._claim_rows = list(claim_rows)
        self._first = first

    def execute(self, statement, params=None):
        self.calls.append(("execute", statement, params))
        return SimpleNamespace(first=lambda: self._first)

    def scalar(self, statement):
        self.calls.append(("scalar", statement))
        return self._scalars.pop(0)

    def scalars(self, statement):
        self.calls.append(("scalars", statement))
        return SimpleNamespace(all=lambda: list(self._claim_rows))

    def add(self, row):
        self.calls.append(("add", row))

    def flush(self):
        self.calls.append(("flush",))


def _row(status="pending", attempts=0):
    return SimpleNamespace(
        outbox_id="o0",
        event_id="evt_0",
        tenant_id=TENANT,
        event_type="inv.run.succeeded",
        aggregate_type="run",
        aggregate_id="run_0",
        payload={"runId": "r"},
        trace_id=None,
        created_at=NOW,
        status=status,
        publish_attempts=attempts,
        published_at=None,
        last_error=None,
        publish_claim_id=None,
        publish_claimed_at=None,
        publish_claim_expires_at=None,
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

PG = postgresql.dialect()


def _sql(statement):
    return str(statement.compile(dialect=PG))


def _params(statement):
    return statement.compile(dialect=PG).params


def _settlements(session):
    return [c[1] for c in session.calls if c[0] == "execute"]


def test_claim_is_pending_unclaimed_or_expired_oldest_first_skip_locked_and_rls_scoped():
    session = _RecordingSession()
    assert evidence_service.claim_pending_events(session, limit=7, lease_seconds=45) == []
    (call,) = session.calls
    statement = call[1]
    sql = str(statement.compile(dialect=PG, compile_kwargs={"literal_binds": True}))
    assert "WHERE outbox_events.status = 'pending'" in sql
    assert (
        "AND (outbox_events.publish_claim_id IS NULL OR "
        "outbox_events.publish_claim_expires_at <= clock_timestamp())"
    ) in sql
    # Eligibility follows the lease stored with the current claim: the
    # contender's own lease is not part of the query at all.
    assert _params(statement) == {"status_1": "pending", "param_1": 7}
    assert "45" not in sql and "interval" not in sql.lower()
    assert re.search(r"ORDER BY outbox_events\.created_at\s+LIMIT 7\b", sql)
    assert sql.rstrip().endswith("FOR UPDATE SKIP LOCKED")
    # A row another transaction changed must not come back with stale attributes.
    assert statement.get_execution_options().get("populate_existing") is True
    # No tenant predicate: a publisher sees what its session's RLS scope allows.
    assert "tenant_id" not in sql.split("WHERE", 1)[1]
    # Nothing claimed, so no clock read and nothing written.
    assert [c[0] for c in session.calls] == ["scalars"]


def test_claim_issues_fresh_tokens_and_stores_the_lease_it_grants():
    stale = _row(attempts=2)
    stale.publish_claim_id = "old-token"
    rows = [_row(), stale]
    claimed_at = NOW + dt.timedelta(seconds=1)
    session = _RecordingSession(scalars=[claimed_at], claim_rows=rows)
    claims = evidence_service.claim_pending_events(session, lease_seconds=45)
    tokens = [row.publish_claim_id for row in rows]
    assert len(set(tokens)) == 2 and "old-token" not in tokens
    assert all(re.fullmatch(r"[0-9a-f]{32}", token) for token in tokens)
    expires = claimed_at + dt.timedelta(seconds=45)
    assert [row.publish_claimed_at for row in rows] == [claimed_at, claimed_at]
    assert [row.publish_claim_expires_at for row in rows] == [expires, expires]
    assert [c.claim_id for c in claims] == tokens
    assert [(c.outbox_id, c.delivery_no) for c in claims] == [("o0", 1), ("o0", 3)]
    assert all((c.claimed_at, c.claim_expires_at) == (claimed_at, expires) for c in claims)
    assert [c[0] for c in session.calls] == ["scalars", "scalar", "flush"]
    assert "clock_timestamp()" in _sql(session.calls[1][1])


def test_claim_default_lease_is_five_minutes():
    claimed_at = NOW
    session = _RecordingSession(scalars=[claimed_at], claim_rows=[_row()])
    (claim,) = evidence_service.claim_pending_events(session)
    assert claim.claim_expires_at - claim.claimed_at == dt.timedelta(seconds=300)


def test_a_claim_handle_is_immutable_and_detached_from_the_session_row():
    row = _row()
    session = _RecordingSession(scalars=[NOW], claim_rows=[row])
    (claim,) = evidence_service.claim_pending_events(session)
    token = claim.claim_id
    with pytest.raises(dataclasses.FrozenInstanceError):
        claim.claim_id = "other"
    # Reusing the session (a later claim or settlement rewriting the row) and
    # editing the stored payload leave the retained handle exactly as issued.
    row.publish_claim_id = "a-later-token"
    row.publish_attempts = 5
    row.payload["runId"] = "changed"
    assert claim.claim_id == token
    assert claim.delivery_no == 1
    assert claim.payload == {"runId": "r"}
    assert not hasattr(claim, "__dict__")


@pytest.mark.parametrize("lease", [-1, 86_401, True, 1.5, "60", None])
def test_claim_refuses_an_invalid_lease_before_reading(lease):
    session = _RecordingSession()
    with pytest.raises(InvError) as raised:
        evidence_service.claim_pending_events(session, lease_seconds=lease)
    assert raised.value.code == VAL_SCHEMA
    assert session.calls == []


@pytest.mark.parametrize(
    "settle",
    [
        lambda s, claim: evidence_service.mark_published(s, "o1", claim_id=claim, now=NOW),
        lambda s, claim: evidence_service.mark_publish_failed(s, "o1", claim_id=claim, error="e"),
    ],
    ids=["published", "failed"],
)
@pytest.mark.parametrize("claim", [None, "", 7])
def test_a_settlement_without_a_claim_token_is_refused_before_any_sql(settle, claim):
    # ``publish_claim_id = NULL`` would never match, and ``IS NULL`` would match
    # every unclaimed row: neither is a settlement of the claim the caller holds.
    session = _RecordingSession()
    with pytest.raises(InvError) as raised:
        settle(session, claim)
    assert raised.value.code == VAL_SCHEMA
    assert session.calls == []


@pytest.mark.parametrize(
    "settle",
    [
        lambda s: evidence_service.mark_published(s, "o1", claim_id="tok", now=NOW),
        lambda s: evidence_service.mark_publish_failed(s, "o1", claim_id="tok", error="e"),
    ],
    ids=["published", "failed"],
)
def test_a_settlement_is_one_update_that_requires_and_consumes_the_current_claim(settle):
    session = _RecordingSession(first=("o1",))
    assert settle(session) is True
    (statement,) = _settlements(session)
    sql = _sql(statement)
    params = _params(statement)
    assert sql.startswith("UPDATE outbox_events SET ")
    where = sql.split(" WHERE ", 1)[1]
    assert where == (
        "outbox_events.outbox_id = %(outbox_id_1)s AND outbox_events.status = %(status_1)s "
        "AND outbox_events.publish_claim_id = %(publish_claim_id_1)s "
        "RETURNING outbox_events.outbox_id"
    )
    assert (params["outbox_id_1"], params["status_1"], params["publish_claim_id_1"]) == (
        "o1",
        "pending",
        "tok",
    )
    # The same statement clears the claim, so the token settles at most once.
    assert "publish_claim_id=%(publish_claim_id)s" in sql
    assert "publish_claimed_at=%(publish_claimed_at)s" in sql
    assert "publish_claim_expires_at=%(publish_claim_expires_at)s" in sql
    assert params["publish_claim_id"] is None and params["publish_claimed_at"] is None
    assert params["publish_claim_expires_at"] is None
    assert statement.get_execution_options().get("synchronize_session") == "fetch"
    assert [c[0] for c in session.calls] == ["execute"]


def test_a_successful_publish_counts_as_an_attempt_in_sql():
    session = _RecordingSession(first=("o1",))
    assert evidence_service.mark_published(session, "o1", claim_id="tok", now=NOW)
    (statement,) = _settlements(session)
    sql, params = _sql(statement), _params(statement)
    assert "status=%(status)s" in sql and params["status"] == "published"
    assert "published_at=%(published_at)s" in sql and params["published_at"] == NOW
    assert "publish_attempts=(outbox_events.publish_attempts + %(publish_attempts_1)s)" in sql
    assert params["publish_attempts_1"] == 1


def test_a_failure_counts_an_attempt_and_parks_only_when_the_budget_is_spent():
    session = _RecordingSession(first=("o1",))
    assert evidence_service.mark_publish_failed(
        session, "o1", claim_id="tok", error="down", max_attempts=3
    )
    (statement,) = _settlements(session)
    sql, params = _sql(statement), _params(statement)
    assert (
        "status=CASE WHEN (outbox_events.publish_attempts + %(publish_attempts_1)s >= "
        "%(param_1)s) THEN %(param_2)s ELSE %(param_3)s END" in sql
    )
    assert (params["publish_attempts_1"], params["param_1"]) == (1, 3)
    assert (params["param_2"], params["param_3"]) == ("failed", "pending")
    assert "publish_attempts=(outbox_events.publish_attempts + %(publish_attempts_1)s)" in sql
    assert params["last_error"] == "down"
    assert "published_at" not in sql


def test_a_long_broker_error_is_bounded():
    session = _RecordingSession(first=("o1",))
    evidence_service.mark_publish_failed(session, "o1", claim_id="tok", error="x" * 900)
    assert len(_params(_settlements(session)[0])["last_error"]) == 500
    assert evidence_service.LAST_ERROR_MAX_CHARS == 500


@pytest.mark.parametrize("status", [None, "pending", "published"])
def test_a_stale_success_report_changes_nothing_and_returns_false(status):
    # None: unknown row.  pending: the token was consumed or replaced by a newer
    # claim or an audited requeue.  published: a duplicate callback.
    session = _RecordingSession(first=None, scalars=[status])
    assert evidence_service.mark_published(session, "o1", claim_id="tok", now=NOW) is False
    assert [c[0] for c in session.calls] == ["execute", "scalar"]
    assert "SELECT outbox_events.status" in _sql(session.calls[1][1])


def test_a_stale_failure_report_changes_nothing_and_returns_false():
    session = _RecordingSession(first=None)
    assert (
        evidence_service.mark_publish_failed(session, "o1", claim_id="tok", error="late") is False
    )
    assert [c[0] for c in session.calls] == ["execute"]


def test_a_parked_row_cannot_be_marked_published_without_disposition():
    session = _RecordingSession(first=None, scalars=["failed"])
    with pytest.raises(InvError) as raised:
        evidence_service.mark_published(session, "o1", claim_id="tok", now=NOW)
    assert raised.value.code == GRAPH_INVALID_TRANSITION
    assert raised.value.status == 409 and raised.value.retryable is False
    assert "disposition" in str(raised.value)


def test_a_broker_error_is_redacted_before_it_is_stored():
    session = _RecordingSession(first=("o1",))
    evidence_service.mark_publish_failed(
        session,
        "o1",
        claim_id="tok",
        error="publish refused: Authorization: Bearer eyJhbGciOi.secret-part "
        "key=sk-ABCDEFGHIJKLMNOPQRSTUV password=hunter2-broker",
    )
    stored = _params(_settlements(session)[0])["last_error"]
    assert "eyJhbGciOi" not in stored
    assert "sk-ABCDEFGHIJKLMNOPQRSTUV" not in stored
    assert "hunter2-broker" not in stored
    assert stored.startswith("publish refused: [redacted]")


def test_redaction_runs_before_truncation_so_a_secret_at_the_boundary_is_removed():
    # Truncating first would leave "sk-" plus 7 characters, too short for the
    # key pattern, so the fragment would be stored.
    secret = "sk-" + "A" * 40
    error = "x" * 489 + " " + secret
    session = _RecordingSession(first=("o1",))
    evidence_service.mark_publish_failed(session, "o1", claim_id="tok", error=error)
    stored = _params(_settlements(session)[0])["last_error"]
    assert stored == "x" * 489 + " [redacted]"
    assert len(stored) == 500 and "sk-" not in stored


def test_the_model_declares_the_claim_columns_and_checks_of_0069():
    from saintvision.db.models import OutboxEvent

    table = OutboxEvent.__table__
    assert table.c.publish_claim_id.nullable and table.c.publish_claimed_at.nullable
    assert table.c.publish_claim_expires_at.nullable
    assert table.c.publish_claim_id.type.length == 64
    checks = {
        c.name: str(c.sqltext)
        for c in table.constraints
        if c.__class__.__name__ == "CheckConstraint"
    }
    assert checks["ck_outbox_events_publish_claim_complete"] == (
        "(publish_claim_id IS NULL) = (publish_claimed_at IS NULL) "
        "AND (publish_claim_id IS NULL) = (publish_claim_expires_at IS NULL)"
    )
    assert checks["ck_outbox_events_publish_claim_lease_ordered"] == (
        "publish_claim_expires_at IS NULL OR publish_claim_expires_at >= publish_claimed_at"
    )
    assert checks["ck_outbox_events_publish_claim_pending_only"] == (
        "publish_claim_id IS NULL OR status = 'pending'"
    )


def test_requeue_starts_the_new_episode_without_a_claim():
    source = (ROOT / "src/saintvision/services/evidence.py").read_text(encoding="utf-8")
    requeue = source.split('if disposition == "requeue":', 1)[1].split("else:", 1)[0]
    assert "event.publish_claim_id = None" in requeue
    assert "event.publish_claimed_at = None" in requeue
    assert "event.publish_claim_expires_at = None" in requeue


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
