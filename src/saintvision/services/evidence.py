"""Evidence and outbox writes (S03-DB).

Neither function opens a transaction. That is the point: they are called from
inside the caller's transaction so the Evidence, the state change and the event
commit together or not at all (ADR-008). A helper that committed on its own
would quietly break the invariant it exists to serve.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import case, func, insert, or_, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..adapters.reference import redact_text
from ..db.models import EvidenceEnvelope, IdempotencyRecord, InboxEvent, OutboxEvent
from ..db.session import TENANT_GUC, actor_scope, tenant_scope
from ..errors import (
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
from ..identity.oidc import TokenVerifier, principal_for_subject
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


#: How long a publish claim keeps other publishers off a row.  The lease is fixed
#: when the claim is issued and stored with it (``publish_claim_expires_at``);
#: only then may the row be claimed again with a new token, which makes the old
#: one stale.
DEFAULT_PUBLISH_CLAIM_LEASE_SECONDS: Final = 300
MAX_PUBLISH_CLAIM_LEASE_SECONDS: Final = 86_400


def _publish_claim_lease(lease_seconds: object) -> dt.timedelta:
    if (
        isinstance(lease_seconds, bool)
        or not isinstance(lease_seconds, int)
        or not 0 <= lease_seconds <= MAX_PUBLISH_CLAIM_LEASE_SECONDS
    ):
        raise InvError(
            VAL_SCHEMA,
            f"lease_seconds must be an integer from 0 to {MAX_PUBLISH_CLAIM_LEASE_SECONDS}",
        )
    return dt.timedelta(seconds=lease_seconds)


@dataclass(frozen=True, slots=True)
class PublishClaim:
    """One delivery attempt handed to a publisher: an immutable, detached value.

    It is built from the claimed row at claim time and keeps no link to the
    session, so neither a later claim nor a settlement through the same session
    can change it.  A delayed report made with a retained handle therefore
    presents the token that attempt was issued -- stale once the row has been
    settled, claimed again or requeued -- never whatever the row carries now.

    ``delivery_no`` is the attempt number this claim would record (attempts so
    far + 1).  ``payload`` is a deep copy of the stored (already redacted)
    payload, not the session's object.
    """

    outbox_id: str
    event_id: str
    tenant_id: uuid.UUID
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: Any
    trace_id: str | None
    created_at: dt.datetime
    claim_id: str
    claimed_at: dt.datetime
    claim_expires_at: dt.datetime
    delivery_no: int


def claim_pending_events(
    session: Session,
    *,
    limit: int = 100,
    lease_seconds: int = DEFAULT_PUBLISH_CLAIM_LEASE_SECONDS,
) -> list[PublishClaim]:
    """Claim pending events for a publisher; return one ``PublishClaim`` per row.

    ``FOR UPDATE SKIP LOCKED`` lets several publishers run without either
    blocking on each other or handing the same row to both.  A row is eligible
    when it has no claim or when the lease **issued to its current claimant**
    has expired (``publish_claim_expires_at``, database time).  The contender's
    own ``lease_seconds`` plays no part in that decision: it only sets the
    expiry of the claim this call issues.

    Every returned claim carries a new random token.  The publisher must present
    it to ``mark_published`` / ``mark_publish_failed``.  Claiming again -- once
    the stored lease has expired -- replaces the token, so a report from the
    earlier claim no longer settles anything.  If the claiming transaction rolls
    back, the token is never stored and the row keeps its previous claim state.
    """
    lease = _publish_claim_lease(lease_seconds)
    events = list(
        session.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending")
            .where(
                or_(
                    OutboxEvent.publish_claim_id.is_(None),
                    OutboxEvent.publish_claim_expires_at <= func.clock_timestamp(),
                )
            )
            .order_by(OutboxEvent.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).all()
    )
    if not events:
        return []
    claimed_at = session.scalar(select(func.clock_timestamp()))
    expires_at = claimed_at + lease
    claims = []
    for event in events:
        token = uuid.uuid4().hex
        event.publish_claim_id = token
        event.publish_claimed_at = claimed_at
        event.publish_claim_expires_at = expires_at
        claims.append(
            PublishClaim(
                outbox_id=event.outbox_id,
                event_id=event.event_id,
                tenant_id=event.tenant_id,
                event_type=event.event_type,
                aggregate_type=event.aggregate_type,
                aggregate_id=event.aggregate_id,
                payload=copy.deepcopy(event.payload),
                trace_id=event.trace_id,
                created_at=event.created_at,
                claim_id=token,
                claimed_at=claimed_at,
                claim_expires_at=expires_at,
                delivery_no=int(event.publish_attempts) + 1,
            )
        )
    session.flush()
    return claims


#: Stored broker error text is cut to this many characters after redaction.
LAST_ERROR_MAX_CHARS: Final = 500


def _require_claim_id(claim_id: object) -> str:
    # ``publish_claim_id == None`` would match every unclaimed row, so a missing
    # token is a caller error rather than a settlement of nothing.
    if not isinstance(claim_id, str) or not claim_id:
        raise InvError(VAL_SCHEMA, "a settlement must present the publish claim it settles")
    return claim_id


def _settle_claimed(
    session: Session, outbox_id: str, claim_id: str, values: dict[str, Any]
) -> bool:
    """Apply ``values`` to the row only while ``claim_id`` is its current claim.

    One ``UPDATE`` both checks and consumes the claim (``publish_claim_id`` is
    cleared in the same statement), so of two reports carrying the same token
    exactly one matches: PostgreSQL re-evaluates the predicate on the row a
    concurrent settlement committed, and that row no longer carries the token.
    A report that waits on a concurrent claim, settlement or disposition
    likewise sees the committed row.
    """
    settled = session.execute(
        update(OutboxEvent)
        .where(
            OutboxEvent.outbox_id == outbox_id,
            OutboxEvent.status == "pending",
            OutboxEvent.publish_claim_id == claim_id,
        )
        .values(
            **values,
            publish_claim_id=None,
            publish_claimed_at=None,
            publish_claim_expires_at=None,
        )
        .returning(OutboxEvent.outbox_id)
        .execution_options(synchronize_session="fetch")
    ).first()
    return settled is not None


def mark_published(session: Session, outbox_id: str, *, claim_id: str, now: dt.datetime) -> bool:
    """Settle the claimed ``pending`` event as published; return whether this call did.

    The report must carry the row's current claim token, which this consumes.
    A stale report -- a duplicate callback, a claim another publisher has since
    replaced, or a claim from before an audited requeue -- changes nothing and
    returns ``False``, as does a report for an already ``published`` or unknown
    row.  A parked ``failed`` row leaves that state only through the audited
    disposition command (O6), so a success report for it is refused.
    """
    _require_claim_id(claim_id)
    if _settle_claimed(
        session,
        outbox_id,
        claim_id,
        {
            "status": "published",
            "published_at": now,
            "publish_attempts": OutboxEvent.publish_attempts + 1,
        },
    ):
        return True
    status = session.scalar(select(OutboxEvent.status).where(OutboxEvent.outbox_id == outbox_id))
    if status == "failed":
        raise InvError(
            GRAPH_INVALID_TRANSITION,
            "a failed outbox event leaves that state only through the audited "
            "disposition command",
            status=409,
            retryable=False,
            cause_ref=outbox_id,
        )
    return False


def mark_publish_failed(
    session: Session,
    outbox_id: str,
    *,
    claim_id: str,
    error: str,
    max_attempts: int = 10,
) -> bool:
    """Record a failed publish attempt for the claimed event; return whether it was recorded.

    The row stays ``pending`` until the attempt budget is spent, because a
    transient broker outage should be retried rather than parked. Only then
    does it become ``failed`` and stop being claimed.  Either way the claim
    token is consumed: the next attempt needs a new claim.

    A stale report (see ``mark_published``) changes nothing and returns
    ``False``.  It cannot unpublish a delivered event, add attempts to a parked
    row whose count the disposition audit records, or count against the budget
    of a later claim or a requeued episode.
    """
    _require_claim_id(claim_id)
    attempts = OutboxEvent.publish_attempts + 1
    return _settle_claimed(
        session,
        outbox_id,
        claim_id,
        {
            "publish_attempts": attempts,
            # A broker error can echo the payload or a credential back: redact the
            # whole text first (ADR-014 first pass), then truncate, so a secret cut
            # at the boundary cannot slip past the patterns.
            "last_error": redact_text(error)[0][:LAST_ERROR_MAX_CHARS],
            "status": case((attempts >= max_attempts, "failed"), else_="pending"),
        },
    )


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
class _VerifiedOutboxAuthority:
    """Internal-only verified operator authority resolved inside the service boundary."""

    tenant_id: uuid.UUID
    actor_type: str
    actor_id: str
    authority_source: str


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


def _ensure_matching_tenant_scope(session: Session, *, expected_tenant_id: uuid.UUID) -> None:
    """Bind or verify transaction-local ``inv.tenant_id`` against the verified tenant."""
    scoped = session.execute(
        text(f"SELECT nullif(current_setting('{TENANT_GUC}', true), '')")
    ).scalar_one()
    if scoped is None:
        with tenant_scope(session, expected_tenant_id):
            pass
        return
    if scoped != str(expected_tenant_id):
        raise InvError(
            AUTH_TENANT_SCOPE,
            "transaction tenant scope does not match verified authority",
            status=403,
            retryable=False,
        )


def _resolve_system_authority_in_tx(session: Session) -> _VerifiedOutboxAuthority:
    """Derive system disposition authority exclusively from PostgreSQL role metadata.

    Requires an active bounded ``lock_timeout`` set before calling.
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
    _ensure_matching_tenant_scope(session, expected_tenant_id=bound_tenant)
    return _VerifiedOutboxAuthority(
        tenant_id=bound_tenant,
        actor_type="system",
        actor_id=f"db-role:{role_name}",
        authority_source="pg_role_binding",
    )


def _verify_bearer_token_offline(
    token_verifier: TokenVerifier, bearer_token: str
) -> tuple[uuid.UUID, str]:
    """Verify the signed bearer token before any DB access and return ``(tenant_id, subject)``."""
    from inv.errors import DomainError
    from inv.identity import AccessTokens

    if not isinstance(token_verifier, AccessTokens):
        raise TypeError("token_verifier must be an inv.identity.AccessTokens instance")
    if not isinstance(bearer_token, str) or not bearer_token.strip():
        raise InvError(
            AUTH_MISSING_CREDENTIAL,
            "operator bearer token is required",
            status=401,
            retryable=False,
        )
    try:
        identity = token_verifier.verify(bearer_token.strip())
    except DomainError:
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            "credential is not recognised",
            public=False,
            status=401,
            retryable=False,
        ) from None
    principal_obj = getattr(identity, "principal", None)
    raw_tenant = getattr(principal_obj, "tenant_id", None)
    subject = getattr(principal_obj, "subject_id", None)
    if not isinstance(subject, str) or not subject.strip() or not raw_tenant:
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            "credential is not recognised",
            public=False,
            status=401,
            retryable=False,
        )
    try:
        tenant_id = uuid.UUID(str(raw_tenant))
    except ValueError:
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            "credential is not recognised",
            public=False,
            status=401,
            retryable=False,
        ) from None
    return tenant_id, subject.strip()


def _resolve_operator_authority_in_tx(
    session: Session,
    *,
    verified_tenant_id: uuid.UUID,
    verified_subject: str,
) -> _VerifiedOutboxAuthority:
    """Resolve active user + admin grant under the already-applied transaction lock timeout."""
    _ensure_matching_tenant_scope(session, expected_tenant_id=verified_tenant_id)
    principal = principal_for_subject(
        session,
        tenant_id=verified_tenant_id,
        subject=verified_subject,
    )
    settings_service.require_global_administrator(
        session,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        permission=OUTBOX_DISPOSITION_ADMIN_PERMISSION,
    )
    with actor_scope(session, principal.user_id):
        pass
    return _VerifiedOutboxAuthority(
        tenant_id=principal.tenant_id,
        actor_type="user",
        actor_id=principal.user_id,
        authority_source="oidc_token",
    )


@dataclass(frozen=True, slots=True)
class OutboxDispositionResult:
    """Structured receipt for one O6 outbox disposition operation.

    ``status`` and ``publish_attempts`` always reflect the immutable state
    recorded when this decision was applied. ``current_status`` and
    ``current_publish_attempts`` explicitly distinguish the live row state
    observed at return time (which may differ on a late idempotent replay).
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
    current_status: str
    current_publish_attempts: int
    audit_event_id: str
    audit_action: str
    actor_type: str
    actor_id: str
    authority_source: str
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
            "currentStatus": self.current_status,
            "currentPublishAttempts": self.current_publish_attempts,
            "auditEventId": self.audit_event_id,
            "auditAction": self.audit_action,
            "actorType": self.actor_type,
            "actorId": self.actor_id,
            "authoritySource": self.authority_source,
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


def _validate_disposition_inputs(
    *,
    outbox_id: str,
    disposition: str,
    idempotency_key: str,
    root_cause: str,
    now: dt.datetime,
    trace_id: str | None,
    lock_timeout_ms: int,
) -> tuple[str, str, int]:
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
    return normalized_key, normalized_root_cause, validated_timeout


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


def _dispose_failed_outbox_event_verified(
    session: Session,
    *,
    verified_authority: _VerifiedOutboxAuthority,
    outbox_id: str,
    disposition: str,
    normalized_key: str,
    normalized_root_cause: str,
    now: dt.datetime,
    trace_id: str | None,
) -> OutboxDispositionResult:
    """Internal mutation seam invoked only after lock timeout and identity verification."""
    event = _lock_outbox_for_disposition(
        session,
        tenant_id=verified_authority.tenant_id,
        outbox_id=outbox_id,
    )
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
        recorded_status = str(stored["status"])
        recorded_attempts = int(stored["publishAttempts"])
        return OutboxDispositionResult(
            outbox_id=str(stored.get("outboxId", event.outbox_id)),
            event_id=str(stored.get("eventId", event.event_id)),
            event_type=str(stored.get("eventType", event.event_type)),
            tenant_id=str(stored.get("tenantId", str(verified_authority.tenant_id))),
            disposition=str(stored.get("disposition", disposition)),
            root_cause=str(stored.get("rootCause", normalized_root_cause)),
            disposition_cycle=int(stored.get("dispositionCycle", 1)),
            previous_status=str(stored.get("previousStatus", "failed")),
            status=recorded_status,
            publish_attempts=recorded_attempts,
            current_status=event.status,
            current_publish_attempts=int(event.publish_attempts),
            audit_event_id=str(stored["auditEventId"]),
            audit_action=str(stored["auditAction"]),
            actor_type=str(stored.get("actorType", verified_authority.actor_type)),
            actor_id=str(stored.get("actorId", verified_authority.actor_id)),
            authority_source=str(
                stored.get("authoritySource", verified_authority.authority_source)
            ),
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
        # A parked row carries no claim (0068 check), and the requeued episode
        # starts without one: no report issued before this disposition can settle
        # the row; only a claim taken after it can.
        event.publish_claim_id = None
        event.publish_claimed_at = None
        event.publish_claim_expires_at = None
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

    recorded_attempts = int(event.publish_attempts)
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
        publish_attempts=recorded_attempts,
        current_status=new_status,
        current_publish_attempts=recorded_attempts,
        audit_event_id=audit_event_id,
        audit_action=audit_action,
        actor_type=verified_authority.actor_type,
        actor_id=verified_authority.actor_id,
        authority_source=verified_authority.authority_source,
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


def dispose_failed_outbox_event_with_token(
    session: Session,
    *,
    token_verifier: TokenVerifier,
    bearer_token: str,
    outbox_id: str,
    disposition: str,
    idempotency_key: str,
    root_cause: str = "",
    now: dt.datetime,
    trace_id: str | None = None,
    lock_timeout_ms: int = DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
) -> OutboxDispositionResult:
    """Authenticated human-operator public entry point for S04-DB O6 outbox disposition.

    Verifies ``bearer_token`` offline via ``token_verifier``, applies the finite
    ``SET LOCAL lock_timeout`` BEFORE the first database identity lookup, binds
    the verified tenant scope, resolves the active ``public.users`` row and
    enforces ``public.business_admin_allowed(..., 'resources.manage')``, then
    executes the bounded idempotent audited disposition in the same transaction.
    """
    normalized_key, normalized_root_cause, validated_timeout = _validate_disposition_inputs(
        outbox_id=outbox_id,
        disposition=disposition,
        idempotency_key=idempotency_key,
        root_cause=root_cause,
        now=now,
        trace_id=trace_id,
        lock_timeout_ms=lock_timeout_ms,
    )
    verified_tenant_id, verified_subject = _verify_bearer_token_offline(
        token_verifier, bearer_token
    )
    try:
        _apply_outbox_lock_timeout(session, lock_timeout_ms=validated_timeout)
        verified_authority = _resolve_operator_authority_in_tx(
            session,
            verified_tenant_id=verified_tenant_id,
            verified_subject=verified_subject,
        )
        return _dispose_failed_outbox_event_verified(
            session,
            verified_authority=verified_authority,
            outbox_id=outbox_id,
            disposition=disposition,
            normalized_key=normalized_key,
            normalized_root_cause=normalized_root_cause,
            now=now,
            trace_id=trace_id,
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


def dispose_failed_outbox_event_as_system(
    session: Session,
    *,
    outbox_id: str,
    disposition: str,
    idempotency_key: str,
    root_cause: str = "",
    now: dt.datetime,
    trace_id: str | None = None,
    lock_timeout_ms: int = DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
) -> OutboxDispositionResult:
    """Authenticated PostgreSQL-role public entry point for S04-DB O6 system disposition.

    Applies the finite ``SET LOCAL lock_timeout`` BEFORE the first PostgreSQL
    catalog lookup, verifies ``current_user`` ownership and DBA-configured
    ``pg_catalog.pg_db_role_setting`` tenant binding, binds the verified tenant
    scope, then executes the bounded idempotent audited disposition in the same
    transaction.
    """
    normalized_key, normalized_root_cause, validated_timeout = _validate_disposition_inputs(
        outbox_id=outbox_id,
        disposition=disposition,
        idempotency_key=idempotency_key,
        root_cause=root_cause,
        now=now,
        trace_id=trace_id,
        lock_timeout_ms=lock_timeout_ms,
    )
    try:
        _apply_outbox_lock_timeout(session, lock_timeout_ms=validated_timeout)
        verified_authority = _resolve_system_authority_in_tx(session)
        return _dispose_failed_outbox_event_verified(
            session,
            verified_authority=verified_authority,
            outbox_id=outbox_id,
            disposition=disposition,
            normalized_key=normalized_key,
            normalized_root_cause=normalized_root_cause,
            now=now,
            trace_id=trace_id,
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
