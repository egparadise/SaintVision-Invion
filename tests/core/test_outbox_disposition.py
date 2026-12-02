"""PG-free unit and mutation guards for the S04-DB O6 outbox disposition command."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import uuid
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.exc import OperationalError

from jwt_support import jwt_fixture
from saintvision.errors import (
    AUTH_INVALID_CREDENTIAL,
    AUTH_MISSING_CREDENTIAL,
    AUTH_PROJECT_SCOPE,
    AUTH_TENANT_SCOPE,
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
OTHER_TENANT = uuid.UUID("22222222-2222-4222-8222-222222222222")
OUTBOX_ID = "out_01O6DISPOSITIONTEST0000000"
EVENT_ID = "out_01O6DISPOSITIONEVENT000000"
USER_ID = "usr_01O6OPERATOR00000000000000"
TRACE_ID = "b" * 32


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


def _verified_user() -> evidence_service._VerifiedOutboxAuthority:
    return evidence_service._VerifiedOutboxAuthority(
        tenant_id=TENANT,
        actor_type="user",
        actor_id=USER_ID,
        authority_source="oidc_token",
    )


def _verified_system() -> evidence_service._VerifiedOutboxAuthority:
    return evidence_service._VerifiedOutboxAuthority(
        tenant_id=TENANT,
        actor_type="system",
        actor_id="db-role:inv_o6_sys_test",
        authority_source="pg_role_binding",
    )


def test_public_service_surface_only_exposes_authenticated_entry_points():
    for removed in (
        "OutboxDispositionAuthority",
        "authorize_user_outbox_disposition",
        "resolve_system_outbox_disposition_authority",
        "dispose_failed_outbox_event",
    ):
        assert not hasattr(evidence_service, removed), f"unauthenticated symbol must not be public: {removed}"

    for entry_point in (
        evidence_service.dispose_failed_outbox_event_with_token,
        evidence_service.dispose_failed_outbox_event_as_system,
    ):
        params = inspect.signature(entry_point).parameters
        assert "apply_lock_timeout" not in params
        assert "authority" not in params
        assert "lock_timeout_ms" in params
        assert params["lock_timeout_ms"].default == evidence_service.DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS


def test_with_token_rejects_fake_verifier_missing_or_forged_jwt_before_db(tmp_path, monkeypatch):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setattr(
        evidence_service,
        "_apply_outbox_lock_timeout",
        lambda *_a, **_kw: pytest.fail("invalid credential must not touch DB"),
    )

    # Duck-typed fake verifier is refused at runtime.
    fake_verifier = SimpleNamespace(
        verify=lambda _tok: SimpleNamespace(
            principal=SimpleNamespace(tenant_id=str(TENANT), subject_id="oidc:forged")
        )
    )
    with pytest.raises(TypeError, match="AccessTokens"):
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=fake_verifier,  # type: ignore[arg-type]
            bearer_token="forged.jwt.token",
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-fake-verifier",
            now=NOW,
        )

    # Blank token -> 401 AUTH-MISSING-CREDENTIAL before DB.
    with pytest.raises(InvError) as missing_exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token="   ",
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-blank-token",
            now=NOW,
        )
    assert missing_exc.value.code == AUTH_MISSING_CREDENTIAL
    assert missing_exc.value.status == 401

    # Wrong-key signed JWT -> 401 AUTH-INVALID-CREDENTIAL before DB.
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged_jwt = jwt_a.token("operator", key=wrong_key)
    with pytest.raises(InvError) as forged_exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=forged_jwt,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-wrong-key",
            now=NOW,
        )
    assert forged_exc.value.code == AUTH_INVALID_CREDENTIAL
    assert forged_exc.value.status == 401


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


def test_with_token_sets_lock_timeout_before_identity_lookup_and_writes_redacted_audit(
    tmp_path, monkeypatch
):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    session = _FakeSession()
    event = _failed_event()
    order: list[str] = []
    audits: list[dict] = []

    def fake_timeout(s, *, lock_timeout_ms):
        assert s is session
        order.append(f"lock_timeout:{lock_timeout_ms}")

    def fake_resolve(s, *, verified_tenant_id, verified_subject):
        assert s is session
        assert verified_tenant_id == TENANT
        assert verified_subject == jwt_a.subject("operator")
        order.append("resolve_operator_in_tx")
        return _verified_user()

    def fake_lock(s, *, tenant_id, outbox_id):
        assert s is session
        assert tenant_id == TENANT and outbox_id == OUTBOX_ID
        order.append("lock_outbox")
        return event

    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", fake_timeout)
    monkeypatch.setattr(evidence_service, "_resolve_operator_authority_in_tx", fake_resolve)
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", fake_lock)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service,
        "record_event",
        lambda _s, **kw: (audits.append(kw) or "aud_01O6REQUEUEAUDIT0000000000"),
    )

    raw_key = "raw-secret-operator-decision-key-99"
    result = evidence_service.dispose_failed_outbox_event_with_token(
        session,
        token_verifier=jwt_a.auth,
        bearer_token=jwt_a.token("operator"),
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key=raw_key,
        root_cause="broker outage resolved",
        now=NOW,
        trace_id=TRACE_ID,
        lock_timeout_ms=2500,
    )

    assert order == ["lock_timeout:2500", "resolve_operator_in_tx", "lock_outbox"]
    assert result.replayed is False
    assert result.disposition_cycle == 1
    assert result.event_id == EVENT_ID
    assert result.status == "pending"
    assert result.publish_attempts == 0
    assert result.current_status == "pending"
    assert result.current_publish_attempts == 0
    assert result.actor_type == "user"
    assert result.actor_id == USER_ID
    assert result.authority_source == "oidc_token"
    assert event.status == "pending"
    assert event.publish_attempts == 0
    assert event.last_error is None
    assert session.flushed is True
    assert len(audits) == 1
    assert audits[0]["action"] == "outbox.disposition.requeue"
    assert audits[0]["detail"]["dispositionCycle"] == 1
    serialized = json.dumps({"audit": audits[0]["detail"], "result": result.to_dict()})
    assert "MUST-NOT-LEAK" not in serialized
    assert "broker echoed" not in serialized
    assert raw_key not in serialized


def test_as_system_sets_lock_timeout_before_catalog_lookup(monkeypatch):
    session = _FakeSession()
    event = _failed_event()
    order: list[str] = []

    monkeypatch.setattr(
        evidence_service,
        "_apply_outbox_lock_timeout",
        lambda _s, *, lock_timeout_ms: order.append(f"lock_timeout:{lock_timeout_ms}"),
    )

    def fake_resolve_sys(s):
        assert s is session
        order.append("resolve_system_in_tx")
        return _verified_system()

    monkeypatch.setattr(evidence_service, "_resolve_system_authority_in_tx", fake_resolve_sys)
    monkeypatch.setattr(
        evidence_service,
        "_lock_outbox_for_disposition",
        lambda *_a, **_kw: (order.append("lock_outbox") or event),
    )
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "record_event", lambda *_a, **_kw: "aud_01O6SYSTEMAUDIT00000000000"
    )

    result = evidence_service.dispose_failed_outbox_event_as_system(
        session,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key="sys-dec-1",
        root_cause="automated recovery",
        now=NOW,
        lock_timeout_ms=750,
    )
    assert order == ["lock_timeout:750", "resolve_system_in_tx", "lock_outbox"]
    assert result.actor_type == "system"
    assert result.authority_source == "pg_role_binding"
    assert result.status == "pending"
    assert result.current_status == "pending"


def test_replay_preserves_recorded_decision_state_and_distinguishes_live_row_state(
    tmp_path, monkeypatch
):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    token = jwt_a.token("operator")
    session = _FakeSession()
    event = _failed_event()
    ledger: dict[str, SimpleNamespace] = {}
    audits: list[dict] = []

    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_resolve_operator_authority_in_tx", lambda *_a, **_kw: _verified_user()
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
    c1 = evidence_service.dispose_failed_outbox_event_with_token(
        session,
        token_verifier=jwt_a.auth,
        bearer_token=token,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key="decision-cycle-1",
        root_cause="broker blip 1",
        now=NOW,
    )
    assert c1.disposition_cycle == 1 and c1.replayed is False
    assert c1.status == "pending" and c1.publish_attempts == 0
    assert c1.current_status == "pending" and c1.current_publish_attempts == 0
    assert event.status == "pending"
    assert len(audits) == 1

    # Simulate publisher re-exhausting retry budget -> Cycle 2 failed!
    event.status = "failed"
    event.publish_attempts = 10

    # Late retry of Cycle 1 key returns immutable Cycle 1 decision state AND explicit live row state!
    stale_c1 = evidence_service.dispose_failed_outbox_event_with_token(
        session,
        token_verifier=jwt_a.auth,
        bearer_token=token,
        outbox_id=OUTBOX_ID,
        disposition="requeue",
        idempotency_key="decision-cycle-1",
        root_cause="broker blip 1",
        now=NOW + dt.timedelta(minutes=5),
    )
    assert stale_c1.replayed is True
    assert stale_c1.disposition_cycle == 1
    assert stale_c1.audit_event_id == c1.audit_event_id
    # Immutable Cycle 1 decision-time state preserved:
    assert stale_c1.status == "pending"
    assert stale_c1.publish_attempts == 0
    # Live row state explicitly distinguished:
    assert stale_c1.current_status == "failed"
    assert stale_c1.current_publish_attempts == 10
    stale_dict = stale_c1.to_dict()
    assert stale_dict["status"] == "pending"
    assert stale_dict["publishAttempts"] == 0
    assert stale_dict["currentStatus"] == "failed"
    assert stale_dict["currentPublishAttempts"] == 10
    assert event.status == "failed"
    assert len(audits) == 1

    # Cycle 2: discard with a new decision key succeeds and becomes terminal!
    c2 = evidence_service.dispose_failed_outbox_event_with_token(
        session,
        token_verifier=jwt_a.auth,
        bearer_token=token,
        outbox_id=OUTBOX_ID,
        disposition="discard",
        idempotency_key="decision-cycle-2",
        root_cause="schema retired",
        now=NOW + dt.timedelta(minutes=6),
    )
    assert c2.disposition_cycle == 2 and c2.replayed is False
    assert c2.status == "failed" and c2.publish_attempts == 10
    assert c2.current_status == "failed" and c2.current_publish_attempts == 10
    assert c2.audit_action == "outbox.disposition.discard"
    assert c2.event_id == EVENT_ID
    assert len(audits) == 2

    # Repeat Cycle 2 discard replays cleanly without a 3rd audit row.
    c2_replay = evidence_service.dispose_failed_outbox_event_with_token(
        session,
        token_verifier=jwt_a.auth,
        bearer_token=token,
        outbox_id=OUTBOX_ID,
        disposition="discard",
        idempotency_key="decision-cycle-2",
        root_cause="schema retired",
        now=NOW + dt.timedelta(minutes=7),
    )
    assert c2_replay.replayed is True
    assert c2_replay.audit_event_id == c2.audit_event_id
    assert c2_replay.status == "failed" and c2_replay.current_status == "failed"
    assert len(audits) == 2

    # Any new decision after terminal discard is refused with 409.
    with pytest.raises(InvError) as terminal_exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            session,
            token_verifier=jwt_a.auth,
            bearer_token=token,
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="decision-cycle-3",
            root_cause="cannot revive",
            now=NOW + dt.timedelta(minutes=8),
        )
    assert terminal_exc.value.code == GRAPH_IDEMPOTENCY_CONFLICT
    assert len(audits) == 2


def test_authority_denial_stops_before_locking_outbox_or_auditing(tmp_path, monkeypatch):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)

    def deny(*_a, **_kw):
        raise InvError(AUTH_PROJECT_SCOPE, "current tenant administration permission required", status=403)

    monkeypatch.setattr(evidence_service, "_resolve_operator_authority_in_tx", deny)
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
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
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
@pytest.mark.parametrize("phase", ("identity_lookup", "outbox_row_lock"))
def test_lock_wait_sqlstate_during_identity_lookup_or_row_lock_translates_to_503(
    tmp_path, monkeypatch, sqlstate, phase
):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)

    def raise_lock(*_a, **_kw):
        raise OperationalError("LOCK WAIT", {}, SimpleNamespace(sqlstate=sqlstate))

    if phase == "identity_lookup":
        monkeypatch.setattr(evidence_service, "_resolve_operator_authority_in_tx", raise_lock)
        monkeypatch.setattr(evidence_service, "_resolve_system_authority_in_tx", raise_lock)
    else:
        monkeypatch.setattr(
            evidence_service, "_resolve_operator_authority_in_tx", lambda *_a, **_kw: _verified_user()
        )
        monkeypatch.setattr(
            evidence_service, "_resolve_system_authority_in_tx", lambda *_a, **_kw: _verified_system()
        )
        monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", raise_lock)

    with pytest.raises(InvError) as user_exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-lock-user",
            now=NOW,
            lock_timeout_ms=100,
        )
    assert user_exc.value.code == RES_LOCK_TIMEOUT
    assert user_exc.value.status == 503
    assert user_exc.value.retryable is True

    with pytest.raises(InvError) as sys_exc:
        evidence_service.dispose_failed_outbox_event_as_system(
            _FakeSession(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-lock-sys",
            now=NOW,
            lock_timeout_ms=100,
        )
    assert sys_exc.value.code == RES_LOCK_TIMEOUT
    assert sys_exc.value.status == 503
    assert sys_exc.value.retryable is True


@pytest.mark.parametrize("status", ("pending", "published"))
def test_non_failed_row_without_disposition_record_is_refused(tmp_path, monkeypatch, status):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    event = _failed_event()
    event.status = status
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_resolve_operator_authority_in_tx", lambda *_a, **_kw: _verified_user()
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)

    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-non-failed",
            now=NOW,
        )
    assert exc.value.code == GRAPH_INVALID_TRANSITION
    assert exc.value.status == 409


def test_missing_outbox_row_raises_404(tmp_path, monkeypatch):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_resolve_operator_authority_in_tx", lambda *_a, **_kw: _verified_user()
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: None)
    with pytest.raises(InvError) as exc:
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-missing",
            now=NOW,
        )
    assert exc.value.code == RES_OUTBOX_NOT_FOUND
    assert exc.value.status == 404


def test_audit_failure_propagates_without_writing_ledger(tmp_path, monkeypatch):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    session = _FakeSession()
    event = _failed_event()
    monkeypatch.setattr(evidence_service, "_apply_outbox_lock_timeout", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        evidence_service, "_resolve_operator_authority_in_tx", lambda *_a, **_kw: _verified_user()
    )
    monkeypatch.setattr(evidence_service, "_lock_outbox_for_disposition", lambda *_a, **_kw: event)
    monkeypatch.setattr(evidence_service, "_load_ledger_record", lambda *_a, **_kw: None)

    def fail_audit(*_a, **_kw):
        raise RuntimeError("audit insert failed")

    monkeypatch.setattr(evidence_service, "record_event", fail_audit)
    with pytest.raises(RuntimeError, match="audit insert failed"):
        evidence_service.dispose_failed_outbox_event_with_token(
            session,
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-audit-fail",
            now=NOW,
        )
    assert session.executed == []
    assert session.flushed is False


@pytest.mark.parametrize("bad_timeout", (True, False, 0, -1, 600_001))
def test_invalid_lock_timeout_rejected_before_db(tmp_path, monkeypatch, bad_timeout):
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setattr(
        evidence_service,
        "_apply_outbox_lock_timeout",
        lambda *_a, **_kw: pytest.fail("invalid lock_timeout_ms must not reach DB"),
    )
    with pytest.raises(ValueError):
        evidence_service.dispose_failed_outbox_event_with_token(
            _FakeSession(),
            token_verifier=jwt_a.auth,
            bearer_token=jwt_a.token("operator"),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-timeout",
            now=NOW,
            lock_timeout_ms=bad_timeout,
        )
    with pytest.raises(ValueError):
        evidence_service.dispose_failed_outbox_event_as_system(
            _FakeSession(),
            outbox_id=OUTBOX_ID,
            disposition="requeue",
            idempotency_key="dec-timeout-sys",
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


def test_cli_malformed_oidc_tenant_returns_redacted_diagnostic_before_db(
    capsys, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        cli,
        "create_engine",
        lambda *_a, **_kw: pytest.fail("malformed OIDC config must not open a DB connection"),
    )
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://svc:DSN-SECRET-99@127.0.0.1:5432/test")
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_TOKEN", "eyJ.BEARER-SECRET-99.sig")
    monkeypatch.setenv("INV_OIDC_TENANT_ID", "not-a-uuid-TENANT-SECRET-99")
    monkeypatch.setenv("INV_OIDC_ISSUER", "https://synthetic-idp.invalid/realm")
    monkeypatch.setenv("INV_OIDC_AUDIENCE", "saintvision-api")
    monkeypatch.setenv("INV_OIDC_CLIENT_IDS", "synthetic-web")
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(tmp_path / "jwks-secret-path.json"))

    receipt_path = tmp_path / "malformed-tenant-receipt.json"
    rc = cli.main(
        [
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "KEY-SECRET-99",
            "--now",
            NOW.isoformat(),
            "--output",
            str(receipt_path),
        ]
    )
    stdout_text = capsys.readouterr().out
    receipt_text = receipt_path.read_text(encoding="utf-8")
    assert stdout_text == receipt_text
    assert rc == cli.EXIT_UNAUTHORIZED

    payload = json.loads(stdout_text)
    assert payload == {
        "schemaVersion": 1,
        "command": "dispose_outbox_events",
        "executedAt": NOW.isoformat(),
        "authMode": "oidc",
        "ok": False,
        "errorCode": AUTH_INVALID_CREDENTIAL,
        "status": 401,
        "retryable": False,
        "detail": "INV_OIDC_TENANT_ID must be a valid UUID",
    }
    for secret in (
        "not-a-uuid-TENANT-SECRET-99",
        "TENANT-SECRET-99",
        "BEARER-SECRET-99",
        "DSN-SECRET-99",
        "KEY-SECRET-99",
        "jwks-secret-path.json",
    ):
        assert secret not in stdout_text


def test_cli_oidc_config_errors_preserve_auth_precedence_and_redaction_before_db(
    capsys, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        cli,
        "create_engine",
        lambda *_a, **_kw: pytest.fail("invalid OIDC config must not open a DB connection"),
    )
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://svc:DSN-SECRET-88@127.0.0.1:5432/test")
    monkeypatch.setenv("INV_OIDC_ISSUER", "https://synthetic-idp.invalid/realm")
    monkeypatch.setenv("INV_OIDC_AUDIENCE", "saintvision-api")
    monkeypatch.setenv("INV_OIDC_CLIENT_IDS", "synthetic-web")

    # 1. Missing bearer token retains AUTH_MISSING_CREDENTIAL precedence even with malformed tenant ID.
    monkeypatch.delenv("INV_OUTBOX_DISPOSITION_TOKEN", raising=False)
    monkeypatch.setenv("INV_OIDC_TENANT_ID", "bad-tenant-secret")
    rc_missing_token = cli.main(
        ["--outbox-id", OUTBOX_ID, "--disposition", "requeue", "--idempotency-key", "dec-1", "--now", NOW.isoformat()]
    )
    out_missing_token = capsys.readouterr().out
    assert rc_missing_token == cli.EXIT_UNAUTHORIZED
    assert json.loads(out_missing_token)["errorCode"] == AUTH_MISSING_CREDENTIAL
    assert "bad-tenant-secret" not in out_missing_token

    # 2. Blank INV_OIDC_TENANT_ID still reports missing setting via AUTH_INVALID_CREDENTIAL / EXIT_UNAUTHORIZED.
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_TOKEN", "eyJ.BEARER-SECRET-88.sig")
    monkeypatch.setenv("INV_OIDC_TENANT_ID", "   ")
    rc_blank_tenant = cli.main(
        ["--outbox-id", OUTBOX_ID, "--disposition", "requeue", "--idempotency-key", "dec-2", "--now", NOW.isoformat()]
    )
    out_blank_tenant = capsys.readouterr().out
    assert rc_blank_tenant == cli.EXIT_UNAUTHORIZED
    blank_payload = json.loads(out_blank_tenant)
    assert blank_payload["errorCode"] == AUTH_INVALID_CREDENTIAL
    assert "tenant_id" in blank_payload["detail"]
    assert "BEARER-SECRET-88" not in out_blank_tenant

    # 3. Missing JWKS file path returns redacted diagnostic without leaking local filesystem path.
    monkeypatch.setenv("INV_OIDC_TENANT_ID", str(TENANT))
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(tmp_path / "private-dir-secret" / "missing-jwks.json"))
    rc_missing_jwks = cli.main(
        ["--outbox-id", OUTBOX_ID, "--disposition", "requeue", "--idempotency-key", "dec-3", "--now", NOW.isoformat()]
    )
    out_missing_jwks = capsys.readouterr().out
    assert rc_missing_jwks == cli.EXIT_UNAUTHORIZED
    jwks_payload = json.loads(out_missing_jwks)
    assert jwks_payload["errorCode"] == AUTH_INVALID_CREDENTIAL
    assert jwks_payload["status"] == 401
    assert "private-dir-secret" not in out_missing_jwks
    assert "missing-jwks.json" not in out_missing_jwks

    # 4. Non-HTTPS issuer returns redacted diagnostic without leaking raw issuer string.
    jwt_a = jwt_fixture(tmp_path, str(TENANT))
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(jwt_a.path))
    monkeypatch.setenv("INV_OIDC_ISSUER", "http://insecure-issuer-secret.invalid")
    rc_bad_issuer = cli.main(
        ["--outbox-id", OUTBOX_ID, "--disposition", "requeue", "--idempotency-key", "dec-4", "--now", NOW.isoformat()]
    )
    out_bad_issuer = capsys.readouterr().out
    assert rc_bad_issuer == cli.EXIT_UNAUTHORIZED
    issuer_payload = json.loads(out_bad_issuer)
    assert issuer_payload["errorCode"] == AUTH_INVALID_CREDENTIAL
    assert "insecure-issuer-secret" not in out_bad_issuer


def test_cli_system_mode_ignores_malformed_ambient_oidc_tenant_env(capsys, monkeypatch):
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://svc:pass@127.0.0.1:5432/test")
    monkeypatch.setenv("INV_OIDC_TENANT_ID", "not-a-uuid")
    monkeypatch.delenv("INV_OUTBOX_DISPOSITION_TOKEN", raising=False)

    class _DummyEngine:
        def dispose(self) -> None:
            pass

    class _DummyTx:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    class _DummySession:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def begin(self):
            return _DummyTx()

    monkeypatch.setattr(cli, "create_engine", lambda *_a, **_kw: _DummyEngine())
    monkeypatch.setattr(cli, "make_session_factory", lambda _engine: _DummySession)
    monkeypatch.setattr(
        cli,
        "dispose_failed_outbox_event_as_system",
        lambda _s, **_kw: evidence_service.OutboxDispositionResult(
            outbox_id=OUTBOX_ID,
            event_id=EVENT_ID,
            event_type="inv.run.completed",
            tenant_id=str(TENANT),
            disposition="requeue",
            root_cause="ok",
            disposition_cycle=1,
            previous_status="failed",
            status="pending",
            publish_attempts=0,
            current_status="pending",
            current_publish_attempts=0,
            audit_event_id="aud_01O6SYSOK00000000000000000",
            audit_action="outbox.disposition.requeue",
            actor_type="system",
            actor_id="db-role:inv_o6_sys_test",
            authority_source="pg_role_binding",
            decision_digest="a" * 64,
            replayed=False,
        ),
    )

    rc = cli.main(
        [
            "--auth-mode",
            "system",
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "sys-dec-ok",
            "--now",
            NOW.isoformat(),
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == cli.EXIT_OK
    assert payload["authMode"] == "system"
    assert payload["summary"]["applied"] == 1


def test_cli_subprocess_malformed_oidc_tenant_exits_4_without_traceback(tmp_path):
    import os
    import subprocess
    import sys

    env = os.environ.copy()
    env.update(
        {
            "INV_OUTBOX_DISPOSITION_DSN": "postgresql://svc:DSN-SECRET-SUB@127.0.0.1:5432/test",
            "INV_OUTBOX_DISPOSITION_TOKEN": "eyJ.BEARER-SECRET-SUB.sig",
            "INV_OIDC_TENANT_ID": "malformed-tenant-SUB-SECRET",
            "INV_OIDC_ISSUER": "https://synthetic-idp.invalid/realm",
            "INV_OIDC_AUDIENCE": "saintvision-api",
            "INV_OIDC_CLIENT_IDS": "synthetic-web",
            "INV_OIDC_JWKS_FILE": str(tmp_path / "jwks.json"),
        }
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(cli.REPO_ROOT / "tools" / "dispose_outbox_events.py"),
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "KEY-SECRET-SUB",
            "--now",
            NOW.isoformat(),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == cli.EXIT_UNAUTHORIZED
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["errorCode"] == AUTH_INVALID_CREDENTIAL
    assert payload["status"] == 401
    assert payload["detail"] == "INV_OIDC_TENANT_ID must be a valid UUID"
    for secret in ("malformed-tenant-SUB-SECRET", "BEARER-SECRET-SUB", "DSN-SECRET-SUB", "KEY-SECRET-SUB"):
        assert secret not in proc.stdout


def test_cli_deeply_nested_jwks_json_recursion_error_returns_redacted_diagnostic_before_db(
    capsys, monkeypatch, tmp_path
):
    import os
    import subprocess
    import sys

    from inv.identity import strict_object

    depth = 30_000
    nested_json = ("[" * depth) + ("]" * depth)
    assert len(nested_json.encode("utf-8")) <= 65536
    with pytest.raises(RecursionError):
        strict_object(nested_json)

    nested_dir = tmp_path / "nested-secret-dir"
    nested_dir.mkdir()
    nested_jwks = nested_dir / "deeply-nested-jwks.json"
    nested_jwks.write_text(nested_json, encoding="utf-8")

    monkeypatch.setattr(
        cli,
        "create_engine",
        lambda *_a, **_kw: pytest.fail("deeply nested JWKS must not open a DB connection"),
    )
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_DSN", "postgresql://svc:DSN-SECRET-REC@127.0.0.1:5432/test")
    monkeypatch.setenv("INV_OUTBOX_DISPOSITION_TOKEN", "eyJ.BEARER-SECRET-REC.sig")
    monkeypatch.setenv("INV_OIDC_TENANT_ID", str(TENANT))
    monkeypatch.setenv("INV_OIDC_ISSUER", "https://synthetic-idp.invalid/realm")
    monkeypatch.setenv("INV_OIDC_AUDIENCE", "saintvision-api")
    monkeypatch.setenv("INV_OIDC_CLIENT_IDS", "synthetic-web")
    monkeypatch.setenv("INV_OIDC_JWKS_FILE", str(nested_jwks))

    receipt_path = tmp_path / "nested-jwks-receipt.json"
    rc = cli.main(
        [
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "KEY-SECRET-REC",
            "--now",
            NOW.isoformat(),
            "--output",
            str(receipt_path),
        ]
    )
    stdout_text = capsys.readouterr().out
    assert stdout_text == receipt_path.read_text(encoding="utf-8")
    assert rc == cli.EXIT_UNAUTHORIZED
    payload = json.loads(stdout_text)
    assert payload == {
        "schemaVersion": 1,
        "command": "dispose_outbox_events",
        "executedAt": NOW.isoformat(),
        "authMode": "oidc",
        "ok": False,
        "errorCode": AUTH_INVALID_CREDENTIAL,
        "status": 401,
        "retryable": False,
        "detail": "offline OIDC verifier configuration or JWKS bundle is invalid",
    }
    for secret in ("nested-secret-dir", "deeply-nested-jwks.json", "BEARER-SECRET-REC", "DSN-SECRET-REC", "KEY-SECRET-REC"):
        assert secret not in stdout_text

    # Also verify real subprocess execution exits 4 with empty stderr (zero traceback).
    env = os.environ.copy()
    proc = subprocess.run(
        [
            sys.executable,
            str(cli.REPO_ROOT / "tools" / "dispose_outbox_events.py"),
            "--outbox-id",
            OUTBOX_ID,
            "--disposition",
            "requeue",
            "--idempotency-key",
            "KEY-SECRET-REC",
            "--now",
            NOW.isoformat(),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == cli.EXIT_UNAUTHORIZED
    assert proc.stderr == ""
    sub_payload = json.loads(proc.stdout)
    assert sub_payload["ok"] is False
    assert sub_payload["errorCode"] == AUTH_INVALID_CREDENTIAL
    assert sub_payload["status"] == 401
    assert sub_payload["detail"] == "offline OIDC verifier configuration or JWKS bundle is invalid"
    for secret in ("nested-secret-dir", "deeply-nested-jwks.json", "BEARER-SECRET-REC", "DSN-SECRET-REC", "KEY-SECRET-REC"):
        assert secret not in proc.stdout
