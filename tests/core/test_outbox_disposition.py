"""PG-free unit and mutation guards for the S04-DB O6 outbox disposition command."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from saintvision.errors import (
    GRAPH_IDEMPOTENCY_CONFLICT,
    GRAPH_INVALID_TRANSITION,
    RES_LOCK_TIMEOUT,
    RES_OUTBOX_NOT_FOUND,
    VAL_SCHEMA,
    InvError,
)
from saintvision.services import evidence as evidence_service
from tools import dispose_outbox_events as cli


NOW = dt.datetime(2026, 10, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
OUTBOX_ID = "out_01O6DISPOSITIONTEST0000000"
EVENT_ID = "out_01O6DISPOSITIONEVENT000000"
USER_ID = "usr_01O6OPERATOR00000000000000"
TRACE_ID = "b" * 32


class _FakeSession:
    def __init__(self) -> None:
        self.executed: list[object] = []
        self.flushed = False

    def execute(self, stmt, params=None):
        self.executed.append((stmt, params))

    def flush(self) -> None:
        self.flushed = True


def _failed_event() -> SimpleNamespace:
    return SimpleNamespace(
        outbox_id=OUTBOX_ID,
        tenant_id=TENANT,
        event_id=EVENT_ID,
        event_type="inv.run.completed",
        aggregate_type="run",
        aggregate_id="run_01O6DISPOSITIONTEST0000000",
        payload={"secret_payload_marker": "MUST-NOT-LEAK"},
        trace_id=TRACE_ID,
        status="failed",
        publish_attempts=10,
        created_at=NOW - dt.timedelta(minutes=30),
        published_at=None,
        last_error="broker echoed secret_payload_marker",
    )


def test_first_requeue_resets_row_preserves_event_id_and_writes_one_audit(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    audits: list[dict] = []

    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: None)

    def fake_record_event(received_session, **kwargs):
        assert received_session is session
        audits.append(kwargs)
        return "aud_01O6REQUEUEAUDIT0000000000"

    monkeypatch.setattr(evidence_service, "record_event", fake_record_event)

    result = evidence_service.dispose_failed_outbox_event(
        session,
        tenant_id=TENANT,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        root_cause="broker outage resolved",
        now=NOW,
        actor_type="user",
        actor_id=USER_ID,
        trace_id=TRACE_ID,
    )

    assert result.replayed is False
    assert result.outbox_id == OUTBOX_ID
    assert result.event_id == EVENT_ID
    assert result.previous_status == "failed"
    assert result.status == "pending"
    assert result.publish_attempts == 0
    assert result.audit_action == evidence_service.OUTBOX_REQUEUE_AUDIT_ACTION
    assert result.audit_event_id == "aud_01O6REQUEUEAUDIT0000000000"
    assert event.event_id == EVENT_ID
    assert event.status == "pending"
    assert event.publish_attempts == 0
    assert event.last_error is None
    assert session.flushed is True
    assert len(audits) == 1
    assert audits[0]["action"] == "outbox.disposition.requeue"
    assert audits[0]["outcome"] == "allow"
    assert audits[0]["target_type"] == "outbox_event"
    assert audits[0]["target_id"] == OUTBOX_ID
    # Neither raw payload nor raw last_error appears in audit detail or result receipt.
    serialized = json.dumps({"audit": audits[0]["detail"], "result": result.to_dict()})
    assert "MUST-NOT-LEAK" not in serialized
    assert "broker echoed" not in serialized


def test_first_discard_requires_root_cause_keeps_row_parked_and_writes_one_audit(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    audits: list[dict] = []

    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda _s, **kw: (audits.append(kw) or "aud_01O6DISCARDAUDIT0000000000"),
    )

    with pytest.raises(InvError) as empty_cause:
        evidence_service.dispose_failed_outbox_event(
            session,
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="discard",
            root_cause="   ",
            now=NOW,
            actor_type="user",
            actor_id=USER_ID,
        )
    assert empty_cause.value.code == VAL_SCHEMA
    assert len(audits) == 0

    result = evidence_service.dispose_failed_outbox_event(
        session,
        tenant_id=TENANT,
        outbox_id=OUTBOX_ID,
        disposition="discard",
        root_cause="obsolete consumer schema",
        now=NOW,
        actor_type="user",
        actor_id=USER_ID,
        trace_id=TRACE_ID,
    )
    assert result.replayed is False
    assert result.status == "failed"
    assert event.status == "failed"
    assert event.event_id == EVENT_ID
    assert result.audit_action == "outbox.disposition.discard"
    assert len(audits) == 1
    assert audits[0]["detail"]["rootCause"] == "obsolete consumer schema"


def test_repeat_disposition_replays_without_duplicating_audit(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    event.status = "pending"
    event.publish_attempts = 0
    digest = evidence_service._disposition_request_digest(
        outbox_id=OUTBOX_ID,
        event_id=EVENT_ID,
        disposition="requeue",
        root_cause="broker recovered",
    )
    stored = SimpleNamespace(
        request_sha256=digest,
        response_body={
            "outboxId": OUTBOX_ID,
            "eventId": EVENT_ID,
            "eventType": "inv.run.completed",
            "tenantId": str(TENANT),
            "disposition": "requeue",
            "rootCause": "broker recovered",
            "previousStatus": "failed",
            "status": "pending",
            "publishAttempts": 0,
            "auditEventId": "aud_01O6FIRST00000000000000000",
            "auditAction": "outbox.disposition.requeue",
            "replayed": False,
        },
    )

    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: stored)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda *_a, **_kw: pytest.fail("repeat disposition must not write a second audit row"),
    )

    replayed = evidence_service.dispose_failed_outbox_event(
        session,
        tenant_id=TENANT,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        root_cause="broker recovered",
        now=NOW,
        actor_type="user",
        actor_id=USER_ID,
    )
    assert replayed.replayed is True
    assert replayed.audit_event_id == "aud_01O6FIRST00000000000000000"
    assert session.executed == []


def test_conflicting_repeat_disposition_raises_409_without_audit(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    stored = SimpleNamespace(
        request_sha256="f" * 64,
        response_body={"disposition": "discard", "auditEventId": "aud_01O6FIRST00000000000000000"},
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: stored)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda *_a, **_kw: pytest.fail("conflicting disposition must not write audit"),
    )

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            session,
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            root_cause="change mind",
            now=NOW,
            actor_type="user",
            actor_id=USER_ID,
        )
    assert exc.value.code == GRAPH_IDEMPOTENCY_CONFLICT
    assert exc.value.status == 409


@pytest.mark.parametrize("status", ("pending", "published"))
def test_non_failed_row_without_disposition_record_is_refused(monkeypatch, status):
    event = _failed_event()
    event.status = status
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda *_a, **_kw: pytest.fail("non-failed row must not write audit"),
    )

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            root_cause="",
            now=NOW,
            actor_type="user",
            actor_id=USER_ID,
        )
    assert exc.value.code == GRAPH_INVALID_TRANSITION
    assert exc.value.status == 409


def test_missing_outbox_row_raises_404(monkeypatch):
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: None)
    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            root_cause="",
            now=NOW,
            actor_type="system",
            actor_id=None,
        )
    assert exc.value.code == RES_OUTBOX_NOT_FOUND
    assert exc.value.status == 404


@pytest.mark.parametrize("sqlstate", ("55P03", "40P01"))
def test_lock_wait_sqlstate_translates_to_retryable_503(sqlstate):
    class _LockSession:
        def execute(self, stmt, params=None):
            if "pg_advisory_xact_lock" in str(stmt):
                orig = SimpleNamespace(sqlstate=sqlstate)
                raise OperationalError("SELECT pg_advisory_xact_lock", {}, orig)

    with pytest.raises(InvError) as exc:
        evidence_service._lock_outbox_for_disposition(
            _LockSession(),
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            lock_timeout_ms=100,
            apply_lock_timeout=True,
        )
    assert exc.value.code == RES_LOCK_TIMEOUT
    assert exc.value.status == 503
    assert exc.value.retryable is True


def test_audit_failure_propagates_and_never_writes_idempotency_record(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_disposition_record", lambda *_a, **_kw: None)

    def fail_audit(*_a, **_kw):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(evidence_service, "record_event", fail_audit)

    with pytest.raises(RuntimeError, match="audit insert failed"):
        evidence_service.dispose_failed_outbox_event(
            session,
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            root_cause="retry",
            now=NOW,
            actor_type="user",
            actor_id=USER_ID,
        )
    assert session.executed == []
    assert session.flushed is False


@pytest.mark.parametrize(
    ("actor_type", "actor_id", "lock_timeout_ms"),
    (
        ("anonymous", None, 1000),
        ("user", None, 1000),
        ("user", "   ", 1000),
        ("user", USER_ID, True),
        ("user", USER_ID, 0),
        ("user", USER_ID, 600_001),
    ),
)
def test_invalid_actor_or_lock_timeout_rejected_before_db(monkeypatch, actor_type, actor_id, lock_timeout_ms):
    monkeypatch.setattr(
        evidence_service,
        "_lock_outbox_for_disposition",
        lambda *_a, **_kw: pytest.fail("invalid input must not touch database"),
    )
    with pytest.raises(ValueError):
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            tenant_id=TENANT,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            root_cause="",
            now=NOW,
            actor_type=actor_type,
            actor_id=actor_id,
            lock_timeout_ms=lock_timeout_ms,
        )


def test_cli_rejects_unbounded_batch_and_missing_discard_root_cause(capsys, monkeypatch):
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://user:pass@127.0.0.1:5432/test")
    too_many = [f"out_01BATCH{i:020d}" for i in range(evidence_service.MAX_OUTBOX_DISPOSITION_BATCH_SIZE + 1)]
    argv = [
        "--tenant-id",
        str(TENANT),
        "--disposition",
        "requeue",
        "--actor-id",
        USER_ID,
    ]
    for oid in too_many:
        argv.extend(["--outbox-id", oid])
    rc = cli.main(argv)
    assert rc == cli.EXIT_INVALID_INPUT
    payload = json.loads(capsys.readouterr().out)
    assert payload["errorCode"] == VAL_SCHEMA
    assert "pass@" not in json.dumps(payload)

    rc_discard = cli.main(
        [
            "--tenant-id",
            str(TENANT),
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "discard",
            "--actor-id",
            USER_ID,
        ]
    )
    assert rc_discard == cli.EXIT_INVALID_INPUT
    discard_payload = json.loads(capsys.readouterr().out)
    assert discard_payload["errorCode"] == VAL_SCHEMA
