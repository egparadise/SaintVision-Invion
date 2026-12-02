"""Evidence and outbox writes (S03-DB).

Neither function opens a transaction. That is the point: they are called from
inside the caller's transaction so the Evidence, the state change and the event
commit together or not at all (ADR-008). A helper that committed on its own
would quietly break the invariant it exists to serve.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import insert, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..db.models import EvidenceEnvelope, IdempotencyRecord, InboxEvent, OutboxEvent
from ..db.session import TENANT_GUC, actor_scope
from ..errors import (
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
from ..identity.principal import Principal
from ..ids import new_id
from . import settings as settings_service
from .audit import record_event, redact

#: Event names live in the inv.* namespace (ADR-004).
EVENT_NAMESPACE = "inv."

#: Supported S04-DB O6 dispositions for parked (failed) outbox rows.
OUTBOX_DISPOSITIONS: Final[tuple[str, ...]] = ("requeue", "discard")
OUTBOX_REQUEUE_AUDIT_ACTION: Final[str] = "outbox.disposition.requeue"
OUTBOX_DISCARD_AUDIT_ACTION: Final[str] = "outbox.disposition.discard"
OUTBOX_DISPOSITION_AUDIT_ACTIONS: Final[dict[str, str]] = {
    "requeue": OUTBOX_REQUEUE_AUDIT_ACTION,
    "discard": OUTBOX_DISCARD_AUDIT_ACTION,
}
OUTBOX_DISPOSITION_ENDPOINT: Final[str] = "CMD outbox.dispose"
OUTBOX_DISPOSITION_LOCK_NAMESPACE: Final[str] = "saintvision.outbox.disposition.v1"
OUTBOX_DISPOSITION_ACTOR_TYPES: Final[tuple[str, ...]] = ("user", "system")
#: Existing operator-owned business admin grant required for human O6 disposition.
OUTBOX_DISPOSITION_ADMIN_PERMISSION: Final[str] = "resources.manage"
#: DBA-configured PostgreSQL role setting binding a system DB role to one tenant.
OUTBOX_SYSTEM_TENANT_ROLE_SETTING: Final[str] = "inv.outbox_disposition_tenant"
DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 5_000
MIN_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 1
MAX_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 600_000
MAX_OUTBOX_DISPOSITION_ROOT_CAUSE_LEN: Final[int] = 500
MAX_OUTBOX_DISPOSITION_KEY_LEN: Final[int] = 128
MAX_OUTBOX_DISPOSITION_BATCH_SIZE: Final[int] = 100
_OUTBOX_DISPOSITION_LEDGER_TTL: Final[dt.timedelta] = dt.timedelta(days=3650)
_LOCK_WAIT_SQLSTATES: Final[frozenset[str]] = frozenset({"55P03", "40P01"})
_LOCK_WAIT_DETAIL: Final[str] = "The outbox row is locked by another transaction; retry."
_TRACE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{32}$")


def canonical_sha256(payload: Any) -> str:
    """Hash a structure the same way every time.

    Sorted keys and no incidental whitespace, so that two callers building the
    same input independently produce the same digest — which is what makes the
    hash comparable across services at all.
    """
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def record_evidence(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    run_id: str,
    action: str,
    actor_type: str,
    actor_id: str,
    input_schema: str,
    input_payload: Any,
    result: str,
    now: dt.datetime,
    step_id: str | None = None,
    trace_id: str | None = None,
    policy_id: str | None = None,
    effect: str | None = None,
    approval_id: str | None = None,
    output_schema: str | None = None,
    output_ref: str | None = None,
    telemetry: dict[str, Any] | None = None,
    component_versions: dict[str, str] | None = None,
) -> str:
    """Write one EvidenceEnvelope and return its id.

    The input is hashed, never stored: 공통 계약 §5 keeps sensitive originals
    out of Evidence, and a reference plus a hash is enough to prove what was
    submitted without holding it.
    """
    if result not in ("succeeded", "failed", "denied"):
        raise InvError(VAL_SCHEMA, f"unknown evidence result: {result!r}")
    if output_ref is not None and not output_ref.startswith("inv://"):
        # A raw path or a presigned URL here would leak on every read of the
        # evidence table (ADR-014).
        raise InvError(VAL_SCHEMA, "output_ref must be an inv:// reference")

    evidence_id = new_id("evidence")
    session.execute(
        insert(EvidenceEnvelope).values(
            evidence_id=evidence_id,
            recorded_at=now,
            tenant_id=tenant_id,
            run_id=run_id,
            step_id=step_id,
            trace_id=trace_id,
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            policy_id=policy_id,
            effect=effect,
            approval_id=approval_id,
            input_schema=input_schema,
            input_sha256=canonical_sha256(input_payload),
            output_schema=output_schema,
            output_ref=output_ref,
            result=result,
            telemetry=redact(telemetry or {}),
            component_versions=component_versions or {},
        )
    )
    return evidence_id


def enqueue_event(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str,
    payload: dict[str, Any],
    now: dt.datetime,
    trace_id: str | None = None,
) -> str:
    """Append to the outbox inside the caller's transaction.

    Returns the ``event_id`` consumers deduplicate on. It is stable across
    republishes, so redelivery is safe rather than merely tolerated.
    """
    if not event_type.startswith(EVENT_NAMESPACE):
        raise InvError(VAL_SCHEMA, f"event type must start with {EVENT_NAMESPACE!r}")

    event_id = new_id("outbox")
    session.execute(
        insert(OutboxEvent).values(
            outbox_id=new_id("outbox"),
            tenant_id=tenant_id,
            event_id=event_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=redact(payload),
            trace_id=trace_id,
            status="pending",
            publish_attempts=0,
            created_at=now,
        )
    )
    return event_id


def claim_pending_events(session: Session, *, limit: int = 100) -> list[OutboxEvent]:
    """Fetch pending events for a publisher, skipping rows another one holds.

    ``FOR UPDATE SKIP LOCKED`` lets several publishers run without either
    blocking on each other or handing the same row to both.
    """
    return list(
        session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
    )


def mark_published(session: Session, outbox_id: str, *, now: dt.datetime) -> None:
    event = session.get(OutboxEvent, outbox_id)
    if event is None:
        return
    event.status = "published"
    event.published_at = now
    event.publish_attempts += 1


def mark_publish_failed(
    session: Session, outbox_id: str, *, error: str, max_attempts: int = 10
) -> None:
    """Record a failed publish attempt.

    The row stays ``pending`` until the attempt budget is spent, because a
    transient broker outage should be retried rather than parked. Only then
    does it become ``failed`` and stop being claimed.
    """
    event = session.get(OutboxEvent, outbox_id)
    if event is None:
        return
    event.publish_attempts += 1
    # Truncated and redacted: a broker error can echo the payload back.
    event.last_error = error[:500]
    if event.publish_attempts >= max_attempts:
        event.status = "failed"


def already_processed(session: Session, *, consumer: str, event_id: str) -> bool:
    return (
        session.scalar(
            select(InboxEvent.inbox_id).where(
                InboxEvent.consumer == consumer, InboxEvent.event_id == event_id
            )
        )
        is not None
    )


def mark_processed(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    consumer: str,
    event_id: str,
    event_type: str,
    now: dt.datetime,
) -> None:
    """Claim an event for a consumer.

    Relies on the UNIQUE constraint rather than a prior read: checking first and
    inserting second lets two deliveries both pass the check. The caller treats
    an IntegrityError here as "already handled".
    """
    session.execute(
        insert(InboxEvent).values(
            inbox_id=new_id("inbox"),
            tenant_id=tenant_id,
            consumer=consumer,
            event_id=event_id,
            event_type=event_type,
            processed_at=now,
        )
    )


@dataclass(frozen=True, slots=True)
class OutboxDispositionAuthority:
    """Verified operator authority for S04-DB O6 outbox disposition.

    Carries the tenant and actor derived from a trusted authentication source
    (either a verified OIDC :class:`Principal` or a DBA-bound PostgreSQL system
    role). Every execution re-verifies this authority inside PostgreSQL before
    touching ``outbox_events`` or ``audit_events``.
    """

    tenant_id: uuid.UUID
    actor_type: str
    actor_id: str
    authority_source: str


def authorize_user_outbox_disposition(principal: Principal) -> OutboxDispositionAuthority:
    """Derive human operator disposition authority from a verified Principal."""
    if not isinstance(principal, Principal):
        raise TypeError("principal must be a verified Principal instance")
    if not isinstance(principal.user_id, str) or not principal.user_id.strip():
        raise InvError(AUTH_INVALID_CREDENTIAL, "verified principal has no user_id", status=401)
    return OutboxDispositionAuthority(
        tenant_id=principal.tenant_id,
        actor_type="user",
        actor_id=principal.user_id.strip(),
        authority_source="oidc_principal",
    )


_SYSTEM_ROLE_AUTH_SQL = text(
    """
    SELECT current_user AS role_name,
           pg_catalog.pg_has_role(
               current_user,
               (SELECT c.relowner
                  FROM pg_catalog.pg_class c
                  JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public' AND c.relname = 'outbox_events'),
               'member'
           ) AS holds_owner_role,
           coalesce(
               (SELECT array_agg(cfg)
                  FROM pg_catalog.pg_db_role_setting s
                  JOIN pg_catalog.pg_roles r ON r.oid = s.setrole,
                  LATERAL unnest(s.setconfig) AS cfg
                 WHERE r.rolname = current_user
                   AND (s.setdatabase = 0 OR s.setdatabase = (
                       SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database()
                   ))),
               ARRAY[]::text[]
           ) AS role_settings
    """
)


def _extract_role_bound_tenant(role_settings: list[str] | tuple[str, ...]) -> uuid.UUID:
    prefix = f"{OUTBOX_SYSTEM_TENANT_ROLE_SETTING}="
    matches: list[str] = []
    for entry in role_settings:
        if isinstance(entry, str) and entry.startswith(prefix):
            matches.append(entry[len(prefix) :].strip())
    if len(matches) != 1:
        raise InvError(
            AUTH_TENANT_SCOPE,
            "system database role is not uniquely bound to one authorized tenant",
            status=403,
            retryable=False,
        )
    try:
        return uuid.UUID(matches[0])
    except ValueError:
        raise InvError(
            AUTH_TENANT_SCOPE,
            "system database role tenant binding is not a valid UUID",
            status=403,
            retryable=False,
        ) from None


def resolve_system_outbox_disposition_authority(session: Session) -> OutboxDispositionAuthority:
    """Derive system disposition authority exclusively from PostgreSQL role metadata.

    Requires:
    * The authenticated database login (``current_user``) is not ``inv_app`` and
      holds membership in the owner role of ``public.outbox_events``.
    * ``pg_catalog.pg_db_role_setting`` binds ``current_user`` to exactly one
      tenant UUID via ``ALTER ROLE <role> SET inv.outbox_disposition_tenant = '<uuid>'``
      (which cannot be spoofed by session-level ``SET`` / ``SET LOCAL``).
    * That tenant exists in ``public.tenants``.
    """
    row = session.execute(_SYSTEM_ROLE_AUTH_SQL).mappings().one()
    role_name = str(row["role_name"])
    holds_owner_role = bool(row["holds_owner_role"])
    if role_name == "inv_app" or not holds_owner_role:
        raise InvError(
            AUTH_PROJECT_SCOPE,
            "database role is not authorized for system outbox disposition",
            status=403,
            retryable=False,
        )
    bound_tenant = _extract_role_bound_tenant(row["role_settings"] or ())
    exists = session.execute(
        text("SELECT 1 FROM public.tenants WHERE tenant_id = :tenant_id"),
        {"tenant_id": bound_tenant},
    ).scalar_one_or_none()
    if exists is None:
        raise InvError(
            AUTH_TENANT_SCOPE,
            "system database role tenant binding does not match an existing tenant",
            status=403,
            retryable=False,
        )
    return OutboxDispositionAuthority(
        tenant_id=bound_tenant,
        actor_type="system",
        actor_id=f"db-role:{role_name}",
        authority_source="pg_role_binding",
    )


def _verify_disposition_authority_in_tx(
    session: Session, *, authority: OutboxDispositionAuthority
) -> OutboxDispositionAuthority:
    """Re-verify tenant scope and operator authority inside the active DB transaction."""
    if not isinstance(authority, OutboxDispositionAuthority):
        raise TypeError("authority must be an OutboxDispositionAuthority instance")
    if authority.actor_type not in OUTBOX_DISPOSITION_ACTOR_TYPES:
        raise ValueError(f"unsupported disposition actor_type: {authority.actor_type!r}")

    scoped = session.execute(text(f"SELECT nullif(current_setting('{TENANT_GUC}', true), '')")).scalar_one()
    if scoped != str(authority.tenant_id):
        raise InvError(
            AUTH_TENANT_SCOPE,
            "transaction tenant scope does not match verified authority",
            status=403,
            retryable=False,
        )

    if authority.actor_type == "user":
        actor_id = authority.actor_id.strip() if isinstance(authority.actor_id, str) else ""
        if not actor_id:
            raise InvError(AUTH_INVALID_CREDENTIAL, "verified user authority requires actor_id", status=403)
        settings_service.require_global_administrator(
            session,
            tenant_id=authority.tenant_id,
            user_id=actor_id,
            permission=OUTBOX_DISPOSITION_ADMIN_PERMISSION,
        )
        with actor_scope(session, actor_id):
            pass
        return OutboxDispositionAuthority(
            tenant_id=authority.tenant_id,
            actor_type="user",
            actor_id=actor_id,
            authority_source=authority.authority_source,
        )

    verified_system = resolve_system_outbox_disposition_authority(session)
    if verified_system.tenant_id != authority.tenant_id:
        raise InvError(
            AUTH_TENANT_SCOPE,
            "system database role is not authorized for the requested tenant",
            status=403,
            retryable=False,
        )
    if verified_system.actor_id != authority.actor_id:
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            "system actor identity does not match authenticated database role",
            status=403,
            retryable=False,
        )
    return verified_system


@dataclass(frozen=True, slots=True)
class OutboxDispositionResult:
    """Structured receipt for one O6 outbox disposition operation.

    Excludes raw ``payload``, raw ``last_error``, and raw ``idempotency_key``
    (S04-DB §2-2 / ADR-014).
    """

    outbox_id: str
    event_id: str
    event_type: str
    tenant_id: str
    disposition: str
    root_cause: str
    disposition_cycle: int
    previous_status: str
    status: str
    publish_attempts: int
    audit_event_id: str
    audit_action: str
    actor_type: str
    actor_id: str
    decision_digest: str
    replayed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "outboxId": self.outbox_id,
            "eventId": self.event_id,
            "eventType": self.event_type,
            "tenantId": self.tenant_id,
            "disposition": self.disposition,
            "rootCause": self.root_cause,
            "dispositionCycle": self.disposition_cycle,
            "previousStatus": self.previous_status,
            "status": self.status,
            "publishAttempts": self.publish_attempts,
            "auditEventId": self.audit_event_id,
            "auditAction": self.audit_action,
            "actorType": self.actor_type,
            "actorId": self.actor_id,
            "decisionDigest": self.decision_digest,
            "replayed": self.replayed,
        }


def _validate_outbox_lock_timeout(timeout_ms: object) -> int:
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int):
        raise ValueError("lock_timeout_ms must be an integer number of milliseconds")
    if not (
        MIN_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS
        <= timeout_ms
        <= MAX_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS
    ):
        raise ValueError(
            "lock_timeout_ms must be between "
            f"{MIN_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS} and {MAX_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS}"
        )
    return timeout_ms


def _disposition_advisory_lock_key(*, tenant_id: uuid.UUID, outbox_id: str) -> int:
    material = "\x1f".join([OUTBOX_DISPOSITION_LOCK_NAMESPACE, str(tenant_id), outbox_id])
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _decision_key_digest(idempotency_key: str) -> str:
    return hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()


def _decision_ledger_key(outbox_id: str, decision_digest: str) -> str:
    return f"outbox:{outbox_id}:decision:{decision_digest}"


def _state_ledger_key(outbox_id: str) -> str:
    return f"outbox:{outbox_id}:state"


def _disposition_request_digest(
    *, outbox_id: str, event_id: str, disposition: str, root_cause: str
) -> str:
    return canonical_sha256(
        {
            "outbox_id": outbox_id,
            "event_id": event_id,
            "disposition": disposition,
            "root_cause": root_cause,
        }
    )


def _apply_outbox_lock_timeout(session: Session, *, lock_timeout_ms: int) -> None:
    session.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout_ms}ms'"))


def _lock_outbox_for_disposition(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    outbox_id: str,
) -> OutboxEvent | None:
    """Acquire per-row advisory lock and ``FOR UPDATE`` row lock under the active timeout."""
    lock_key = _disposition_advisory_lock_key(tenant_id=tenant_id, outbox_id=outbox_id)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
    return session.scalar(
        select(OutboxEvent)
        .where(OutboxEvent.tenant_id == tenant_id, OutboxEvent.outbox_id == outbox_id)
        .with_for_update()
    )


def _load_ledger_record(
    session: Session, *, tenant_id: uuid.UUID, ledger_key: str
) -> IdempotencyRecord | None:
    return session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.tenant_id == tenant_id,
            IdempotencyRecord.project_id.is_(None),
            IdempotencyRecord.endpoint == OUTBOX_DISPOSITION_ENDPOINT,
            IdempotencyRecord.idempotency_key == ledger_key,
        )
    )


def dispose_failed_outbox_event(
    session: Session,
    *,
    authority: OutboxDispositionAuthority,
    outbox_id: str,
    disposition: str,
    idempotency_key: str,
    root_cause: str = "",
    now: dt.datetime,
    trace_id: str | None = None,
    lock_timeout_ms: int = DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
) -> OutboxDispositionResult:
    """Dispose one parked (``failed``) outbox row inside the caller's transaction (S04-DB O6).

    Invariants enforced atomically in the caller's transaction:
    * Unconditional finite lock bound: ``SET LOCAL lock_timeout`` is always
      applied before acquiring any lock (authorization, advisory, or row lock),
      and SQLSTATE ``55P03`` / ``40P01`` maps to retryable ``RES-LOCK-TIMEOUT/503``.
    * Trusted authority verification inside PostgreSQL: human operators must
      hold an active ``resources.manage`` grant in ``inv.business_admin_grants``
      via ``public.business_admin_allowed``; system operators must authenticate
      as an authorized PostgreSQL role bound to the tenant in
      ``pg_catalog.pg_db_role_setting``.
    * Decision idempotency vs multi-cycle failure episodes:
      - Repeating the same ``idempotency_key`` with the same disposition and
        ``root_cause`` replays that decision's receipt (``replayed=True``) with
        zero additional audit rows and zero state mutations (even after a later
        failure cycle).
      - Reusing an ``idempotency_key`` with a different disposition or
        ``root_cause`` raises ``GRAPH-IDEMPOTENCY-CONFLICT/409``.
      - After a ``requeue`` followed by a genuine new exhausted retry cycle
        (``status='failed'`` again), a new ``idempotency_key`` initiates cycle
        ``N + 1`` (``requeue`` or ``discard``), writing one new audit row while
        preserving ``event_id``.
      - ``discard`` is terminal: once discarded, any new disposition decision is
        refused with ``GRAPH-IDEMPOTENCY-CONFLICT/409``.
    """
    if not isinstance(authority, OutboxDispositionAuthority):
        raise TypeError("authority must be an OutboxDispositionAuthority instance")
    if disposition not in OUTBOX_DISPOSITIONS:
        raise InvError(
            VAL_SCHEMA,
            f"unsupported outbox disposition: {disposition!r}",
            cause_ref=outbox_id,
        )
    if not isinstance(outbox_id, str) or not outbox_id.strip():
        raise InvError(VAL_SCHEMA, "outbox_id must be a non-empty string")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise InvError(
            VAL_SCHEMA,
            "idempotency_key must be a non-empty string",
            cause_ref=outbox_id,
        )
    normalized_key = idempotency_key.strip()
    if len(normalized_key) > MAX_OUTBOX_DISPOSITION_KEY_LEN:
        raise InvError(
            VAL_SCHEMA,
            f"idempotency_key exceeds {MAX_OUTBOX_DISPOSITION_KEY_LEN} characters",
            cause_ref=outbox_id,
        )
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not isinstance(root_cause, str):
        raise InvError(VAL_SCHEMA, "root_cause must be a string", cause_ref=outbox_id)
    normalized_root_cause = root_cause.strip()
    if disposition == "discard" and not normalized_root_cause:
        raise InvError(
            VAL_SCHEMA,
            "discard disposition requires a non-empty root_cause",
            cause_ref=outbox_id,
        )
    if len(normalized_root_cause) > MAX_OUTBOX_DISPOSITION_ROOT_CAUSE_LEN:
        raise InvError(
            VAL_SCHEMA,
            f"root_cause exceeds {MAX_OUTBOX_DISPOSITION_ROOT_CAUSE_LEN} characters",
            cause_ref=outbox_id,
        )
    if trace_id is not None and not _TRACE_ID_RE.match(trace_id):
        raise InvError(VAL_SCHEMA, "trace_id must be 32 lowercase hex characters")
    validated_timeout = _validate_outbox_lock_timeout(lock_timeout_ms)

    try:
        _apply_outbox_lock_timeout(session, lock_timeout_ms=validated_timeout)
        verified_authority = _verify_disposition_authority_in_tx(session, authority=authority)
        event = _lock_outbox_for_disposition(
            session,
            tenant_id=verified_authority.tenant_id,
            outbox_id=outbox_id,
        )
    except OperationalError as error:
        state = getattr(getattr(error, "orig", None), "sqlstate", None)
        if state in _LOCK_WAIT_SQLSTATES:
            raise InvError(
                RES_LOCK_TIMEOUT,
                _LOCK_WAIT_DETAIL,
                status=503,
                retryable=True,
                cause_ref=outbox_id,
            ) from None
        raise

    if event is None:
        raise InvError(
            RES_OUTBOX_NOT_FOUND,
            f"outbox event not found: {outbox_id}",
            status=404,
            retryable=False,
            cause_ref=outbox_id,
        )

    decision_digest = _decision_key_digest(normalized_key)
    decision_ledger_key = _decision_ledger_key(event.outbox_id, decision_digest)
    state_ledger_key = _state_ledger_key(event.outbox_id)
    request_digest_value = _disposition_request_digest(
        outbox_id=event.outbox_id,
        event_id=event.event_id,
        disposition=disposition,
        root_cause=normalized_root_cause,
    )

    existing_decision = _load_ledger_record(
        session,
        tenant_id=verified_authority.tenant_id,
        ledger_key=decision_ledger_key,
    )
    if existing_decision is not None:
        if existing_decision.request_sha256 != request_digest_value:
            raise InvError(
                GRAPH_IDEMPOTENCY_CONFLICT,
                "idempotency key was already used with a different disposition or root cause",
                status=409,
                retryable=False,
                cause_ref=event.outbox_id,
            )
        stored = existing_decision.response_body or {}
        return OutboxDispositionResult(
            outbox_id=str(stored.get("outboxId", event.outbox_id)),
            event_id=str(stored.get("eventId", event.event_id)),
            event_type=str(stored.get("eventType", event.event_type)),
            tenant_id=str(stored.get("tenantId", str(verified_authority.tenant_id))),
            disposition=str(stored.get("disposition", disposition)),
            root_cause=str(stored.get("rootCause", normalized_root_cause)),
            disposition_cycle=int(stored.get("dispositionCycle", 1)),
            previous_status=str(stored.get("previousStatus", "failed")),
            status=event.status,
            publish_attempts=int(event.publish_attempts),
            audit_event_id=str(stored["auditEventId"]),
            audit_action=str(stored["auditAction"]),
            actor_type=str(stored.get("actorType", verified_authority.actor_type)),
            actor_id=str(stored.get("actorId", verified_authority.actor_id)),
            decision_digest=str(stored.get("decisionDigest", decision_digest)),
            replayed=True,
        )

    state_record = _load_ledger_record(
        session,
        tenant_id=verified_authority.tenant_id,
        ledger_key=state_ledger_key,
    )
    if state_record is not None and bool((state_record.response_body or {}).get("terminal")):
        prior_cycle = int((state_record.response_body or {}).get("cycle", 1))
        raise InvError(
            GRAPH_IDEMPOTENCY_CONFLICT,
            f"outbox event was already discarded in cycle {prior_cycle} and cannot be disposed again",
            status=409,
            retryable=False,
            cause_ref=event.outbox_id,
        )

    if event.status != "failed":
        raise InvError(
            GRAPH_INVALID_TRANSITION,
            f"only failed outbox events can be disposed (current status: {event.status})",
            status=409,
            retryable=False,
            cause_ref=event.outbox_id,
        )

    cycle = int((state_record.response_body or {}).get("cycle", 0)) + 1 if state_record else 1
    previous_status = event.status
    previous_publish_attempts = int(event.publish_attempts)
    audit_action = OUTBOX_DISPOSITION_AUDIT_ACTIONS[disposition]

    if disposition == "requeue":
        event.status = "pending"
        event.publish_attempts = 0
        event.last_error = None
        event.published_at = None
        new_status = "pending"
        terminal = False
    else:
        new_status = "failed"
        terminal = True

    audit_event_id = record_event(
        session,
        now=now,
        actor_type=verified_authority.actor_type,
        actor_id=verified_authority.actor_id,
        action=audit_action,
        outcome="allow",
        tenant_id=verified_authority.tenant_id,
        trace_id=trace_id,
        target_type="outbox_event",
        target_id=event.outbox_id,
        detail={
            "outboxId": event.outbox_id,
            "eventId": event.event_id,
            "eventType": event.event_type,
            "disposition": disposition,
            "dispositionCycle": cycle,
            "decisionDigest": decision_digest,
            "authoritySource": verified_authority.authority_source,
            "rootCause": normalized_root_cause,
            "previousStatus": previous_status,
            "newStatus": new_status,
            "previousPublishAttempts": previous_publish_attempts,
        },
    )

    result = OutboxDispositionResult(
        outbox_id=event.outbox_id,
        event_id=event.event_id,
        event_type=event.event_type,
        tenant_id=str(verified_authority.tenant_id),
        disposition=disposition,
        root_cause=normalized_root_cause,
        disposition_cycle=cycle,
        previous_status=previous_status,
        status=new_status,
        publish_attempts=int(event.publish_attempts),
        audit_event_id=audit_event_id,
        audit_action=audit_action,
        actor_type=verified_authority.actor_type,
        actor_id=verified_authority.actor_id,
        decision_digest=decision_digest,
        replayed=False,
    )

    session.execute(
        insert(IdempotencyRecord).values(
            record_id=new_id("idempotency"),
            tenant_id=verified_authority.tenant_id,
            project_id=None,
            endpoint=OUTBOX_DISPOSITION_ENDPOINT,
            idempotency_key=decision_ledger_key,
            request_sha256=request_digest_value,
            response_status=200,
            response_body=result.to_dict(),
            created_at=now,
            expires_at=now + _OUTBOX_DISPOSITION_LEDGER_TTL,
        )
    )

    state_body = {
        "cycle": cycle,
        "lastDisposition": disposition,
        "lastAuditEventId": audit_event_id,
        "lastDecisionDigest": decision_digest,
        "terminal": terminal,
    }
    if state_record is None:
        session.execute(
            insert(IdempotencyRecord).values(
                record_id=new_id("idempotency"),
                tenant_id=verified_authority.tenant_id,
                project_id=None,
                endpoint=OUTBOX_DISPOSITION_ENDPOINT,
                idempotency_key=state_ledger_key,
                request_sha256=request_digest_value,
                response_status=200,
                response_body=state_body,
                created_at=now,
                expires_at=now + _OUTBOX_DISPOSITION_LEDGER_TTL,
            )
        )
    else:
        state_record.request_sha256 = request_digest_value
        state_record.response_body = state_body
        state_record.expires_at = now + _OUTBOX_DISPOSITION_LEDGER_TTL

    session.flush()
    return result
