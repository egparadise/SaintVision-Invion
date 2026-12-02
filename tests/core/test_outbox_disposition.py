"""PG-free unit and mutation guards for the S04-DB O6 outbox disposition command."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from saintvision.errors import (
    AUTH_INVALID_CREDENTIAL,
    AUTH_PROJECT_SCOPE,
    AUTH_TENANT_SCOPE,
    GRAPH_IDEMPOTENCY_CONFLICT,
    GRAPH_INVALID_TRANSITION,
    RES_LOCK_TIMEOUT,
    RES_OUTBOX_NOT_FOUND,
    VAL_SCHEMA,
    InvError,
)
from saintvision.identity.principal import Principal
from saintvision.services import evidence as evidence_service
from tools import dispose_outbox_events as cli


NOW = dt.datetime(2026, 10, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_TENANT = uuid.UUID("22222222-2222-4222-8222-222222222222")
OUTBOX_ID = "out_01O6DISPOSITIONTEST0000000"
EVENT_ID = "out_01O6DISPOSITIONEVENT000000"
USER_ID = "usr_01O6OPERATOR00000000000000"
TRACE_ID = "b" * 32


def _user_authority() -> evidence_service.OutboxDispositionAuthority:
    principal = Principal(
        user_id=USER_ID,
        tenant_id=TENANT,
        external_subject="oidc:synthetic-operator",
    )
    return evidence_service.authorize_user_outbox_disposition(principal)


class _FakeSession:
    def __init__(self) -> None:
        self.executed: list[tuple[object, object]] = []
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


def test_service_enforces_unconditional_finite_lock_bound_and_no_bypass_flag():
    params = inspect.signature(evidence_service.dispose_failed_outbox_event).parameters
    assert "apply_lock_timeout" not in params
    assert "lock_timeout_ms" in params
    assert params["lock_timeout_ms"].default == evidence_service.DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS


def test_cli_does_not_accept_untrusted_tenant_or_actor_flags():
    parser = cli.build_parser()
    for forbidden in ("--tenant-id", "--actor-type", "--actor-id"):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(
                [
                    "--outbox-id",
                    OUTBOX_ID,
                    "--disposition",
                    "requeue",
                    "--idempotency-key",
                    "dec-1",
                    forbidden,
                    "forged-value",
                ]
            )
        assert exc.value.code == 2


def test_first_requeue_sets_lock_timeout_verifies_authority_and_writes_one_redacted_audit(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    authority = _user_authority()
    order: list[str] = []
    audits: list[dict] = []

    def fake_timeout(s, *, lock_timeout_ms):
        assert s is session
        order.append(f"lock_timeout:{lock_timeout_ms}")

    def fake_verify(s, *, authority):
        assert s is session
        order.append(f"verify:{authority.actor_type}:{authority.actor_id}")
        return authority

    def fake_lock(s, *, tenant_id, outbox_id):
        assert s is session
        assert tenant_id == TENANT and outbox_id == OUTBOX_ID
        order.append("lock_outbox")
        return event

    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", fake_timeout)
    monkeypatch.setattr(evidence_service, "_verify_disposition_authority_in_tx", fake_verify)
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", fake_lock)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda _s, **kw: (audits.append(kw) or "aud_01O6REQUEUEAUDIT0000000000"),
    )

    raw_key = "raw-secret-operator-decision-key-99"
    result = evidence_service.dispose_failed_outbox_event(
        session,
        authority=authority,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key=raw_key,
        root_cause="broker outage resolved",
        now=NOW,
        trace_id=TRACE_ID,
        lock_timeout_ms=2500,
    )

    assert order == ["lock_timeout:2500", f"verify:user:{USER_ID}", "lock_outbox"]
    assert result.replayed is False
    assert result.disposition_cycle == 1
    assert result.event_id == EVENT_ID
    assert result.status == "pending"
    assert result.publish_attempts == 0
    assert result.actor_type == "user"
    assert result.actor_id == USER_ID
    assert event.status == "pending"
    assert event.publish_attempts == 0
    assert event.last_error is None
    assert session.flushed is True
    assert len(audits) == 1
    assert audits[0]["action"] == "outbox.disposition.requeue"
    assert audits[0]["detail"]["dispositionCycle"] == 1
    # Neither raw payload, raw last_error, nor raw idempotency_key leaks.
    serialized = json.dumps({"audit": audits[0]["detail"], "result": result.to_dict()})
    assert "MUST-NOT-LEAK" not in serialized
    assert "broker echoed" not in serialized
    assert raw_key not in serialized


def test_cycle_2_requeue_and_terminal_discard_distinguished_from_cycle_1_replay(monkeypatch):
    session = _FakeSession()
    authority = _user_authority()
    event = _failed_event()
    ledger: dict[str, SimpleNamespace] = {}
    audits: list[dict] = []

    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_verify_disposition_authority_in_tx", lambda _s, *, authority: authority
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(
        evidence_service,
        "_load_ledger_record",
        lambda _s, *, tenant_id, ledger_key: ledger.get(ledger_key),
    )

    def fake_execute(stmt, params=None):
        compiled = stmt.compile().params
        key = compiled["idempotency_key"]
        ledger[key] = SimpleNamespace(
            request_sha256=compiled["request_sha256"],
            response_body=compiled["response_body"],
            expires_at=compiled["expires_at"],
        )

    session.execute = fake_execute  # type: ignore[method-assign]
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda _s, **kw: (audits.append(kw) or f"aud_01O6CYCLE{len(audits):019d}"),
    )

    # Cycle 1: requeue
    c1 = evidence_service.dispose_failed_outbox_event(
        session,
        authority=authority,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key="decision-cycle-1",
        root_cause="broker blip 1",
        now=NOW,
    )
    assert c1.disposition_cycle == 1 and c1.replayed is False and event.status == "pending"
    assert len(audits) == 1

    # Simulate publisher re-exhausting retry budget -> Cycle 2 failed!
    event.status = "failed"
    event.publish_attempts = 10

    # Late retry of Cycle 1 key replays Cycle 1 WITHOUT requeuing Cycle 2!
    stale_c1 = evidence_service.dispose_failed_outbox_event(
        session,
        authority=authority,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key="decision-cycle-1",
        root_cause="broker blip 1",
        now=NOW + dt.timedelta(minutes=5),
    )
    assert stale_c1.replayed is True
    assert stale_c1.disposition_cycle == 1
    assert stale_c1.audit_event_id == c1.audit_event_id
    assert event.status == "failed"
    assert len(audits) == 1

    # Cycle 2: discard with a new decision key succeeds and becomes terminal!
    c2 = evidence_service.dispose_failed_outbox_event(
        session,
        authority=authority,
        outbox_id=OUTBOX_ID,
        disposition="discard",
        idempotency_key="decision-cycle-2",
        root_cause="schema retired",
        now=NOW + dt.timedelta(minutes=6),
    )
    assert c2.disposition_cycle == 2 and c2.replayed is False
    assert c2.audit_action == "outbox.disposition.discard"
    assert c2.event_id == EVENT_ID
    assert len(audits) == 2

    # Repeat Cycle 2 discard replays cleanly without a 3rd audit row.
    c2_replay = evidence_service.dispose_failed_outbox_event(
        session,
        authority=authority,
        outbox_id=OUTBOX_ID,
        disposition="discard",
        idempotency_key="decision-cycle-2",
        root_cause="schema retired",
        now=NOW + dt.timedelta(minutes=7),
    )
    assert c2_replay.replayed is True
    assert c2_replay.audit_event_id == c2.audit_event_id
    assert len(audits) == 2

    # Any new decision after terminal discard is refused with 409.
    with pytest.raises(InvError) as terminal_exc:
        evidence_service.dispose_failed_outbox_event(
            session,
            authority=authority,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="decision-cycle-3",
            root_cause="cannot revive",
            now=NOW + dt.timedelta(minutes=8),
        )
    assert terminal_exc.value.code == GRAPH_IDEMPOTENCY_CONFLICT
    assert len(audits) == 2


def test_authority_denial_stops_before_locking_outbox_or_auditing(monkeypatch):
    authority = _user_authority()
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)

    def deny(*_a, **_kw):
        raise InvError(AUTH_PROJECT_SCOPE, "current tenant administration permission required", status=403)

    monkeypatch.setattr(evidence_service, "_verify_disposition_authority_in_tx", deny)
    monkeypatch.setattr(
        evidence_service,
        "_lock_outbox_for_disposition",
        lambda *_a, **_kw: pytest.fail("unauthorized caller must not lock outbox_events"),
    )
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda *_a, **_kw: pytest.fail("unauthorized caller must not write audit"),
    )

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            authority=authority,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-unauth",
            now=NOW,
        )
    assert exc.value.code == AUTH_PROJECT_SCOPE
    assert exc.value.status == 403


def test_system_role_extraction_fails_closed_when_missing_ambiguous_or_invalid():
    for bad_settings in (
        (),
        ("work_mem=64MB",),
        (f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING}=not-a-uuid",),
        (
            f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING}={TENANT}",
            f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING}={OTHER_TENANT}",
        ),
    ):
        with pytest.raises(InvError) as exc:
            evidence_service._extract_role_bound_tenant(bad_settings)
        assert exc.value.code == AUTH_TENANT_SCOPE
        assert exc.value.status == 403

    assert (
        evidence_service._extract_role_bound_tenant(
            (f"{evidence_service.OUTBOX_SYSTEM_TENANT_ROLE_SETTING}={TENANT}",)
        )
        == TENANT
    )


@pytest.mark.parametrize("sqlstate", ("55P03", "40P01"))
def test_lock_wait_sqlstate_during_authority_or_row_lock_translates_to_retryable_503(monkeypatch, sqlstate):
    authority = _user_authority()
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_verify_disposition_authority_in_tx", lambda _s, *, authority: authority
    )

    def raise_lock(*_a, **_kw):
        raise OperationalError("FOR UPDATE", {}, SimpleNamespace(sqlstate=sqlstate))

    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", raise_lock)

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            authority=authority,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-lock",
            now=NOW,
            lock_timeout_ms=100,
        )
    assert exc.value.code == RES_LOCK_TIMEOUT
    assert exc.value.status == 503
    assert exc.value.retryable is True


@pytest.mark.parametrize("status", ("pending", "published"))
def test_non_failed_row_without_disposition_record_is_refused(monkeypatch, status):
    event = _failed_event()
    event.status = status
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_verify_disposition_authority_in_tx", lambda _s, *, authority: authority
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            authority=_user_authority(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-non-failed",
            now=NOW,
        )
    assert exc.value.code == GRAPH_INVALID_TRANSITION
    assert exc.value.status == 409


def test_missing_outbox_row_raises_404(monkeypatch):
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_verify_disposition_authority_in_tx", lambda _s, *, authority: authority
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: None)
    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            authority=_user_authority(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-missing",
            now=NOW,
        )
    assert exc.value.code == RES_OUTBOX_NOT_FOUND
    assert exc.value.status == 404


def test_audit_failure_propagates_without_writing_ledger(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_verify_disposition_authority_in_tx", lambda _s, *, authority: authority
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)

    def fail_audit(*_a, **_kw):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(evidence_service, "record_event", fail_audit)
    with pytest.raises(RuntimeError, match="audit insert failed"):
        evidence_service.dispose_failed_outbox_event(
            session,
            authority=_user_authority(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-audit-fail",
            now=NOW,
        )
    assert session.executed == []
    assert session.flushed is False


@pytest.mark.parametrize("bad_timeout", (True, False, 0, -1, 600_001))
def test_invalid_lock_timeout_rejected_before_db(monkeypatch, bad_timeout):
    monkeypatch.setattr(
        evidence_service,
        "_apply_outbox_lock_timeout",
        lambda *_a, **_kw: pytest.fail("invalid lock_timeout_ms must not reach DB"),
    )
    with pytest.raises(ValueError):
        evidence_service.dispose_failed_outbox_event(
            _FakeSession(),
            authority=_user_authority(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-timeout",
            now=NOW,
            lock_timeout_ms=bad_timeout,
        )


def test_cli_rejects_unbounded_batch_and_missing_discard_root_cause(capsys, monkeypatch):
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://user:pass@127.0.0.1:5432/test")
    too_many = [f"out_01BATCH{i:020d}" for i in range(evidence_service.MAX_OUTBOX_DISPOSITION_BATCH_SIZE + 1)]
    argv = ["--disposition", "requeue", "--idempotency-key", "dec-batch"]
    for oid in too_many:
        argv.extend(["--outbox-id", oid])
    rc = cli.main(argv)
    assert rc == cli.EXIT_INVALID_INPUT
    payload = json.loads(capsys.readouterr().out)
    assert payload["errorCode"] == VAL_SCHEMA
    assert "pass@" not in json.dumps(payload)

    rc_discard = cli.main(
        [
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "discard",
            "--idempotency-key",
            "dec-empty-cause",
        ]
    )
    assert rc_discard == cli.EXIT_INVALID_INPUT
    discard_payload = json.loads(capsys.readouterr().out)
    assert discard_payload["errorCode"] == VAL_SCHEMA


def test_authorize_user_rejects_non_principal_or_empty_user_id():
    with pytest.raises(TypeError):
        evidence_service.authorize_user_outbox_disposition({"user_id": USER_ID})  # type: ignore[arg-type]
    with pytest.raises(InvError) as exc:
        evidence_service.authorize_user_outbox_disposition(
            Principal(user_id="   ", tenant_id=TENANT, external_subject="oidc:empty")
        )
    assert exc.value.code == AUTH_INVALID_CREDENTIAL
