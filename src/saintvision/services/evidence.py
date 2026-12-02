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
from ..errors import (
    GRAPH_IDEMPOTENCY_CONFLICT,
    GRAPH_INVALID_TRANSITION,
    RES_LOCK_TIMEOUT,
    RES_OUTBOX_NOT_FOUND,
    VAL_SCHEMA,
    InvError,
)
from ..ids import new_id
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
DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 5_000
MIN_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 1
MAX_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS: Final[int] = 600_000
MAX_OUTBOX_DISPOSITION_ROOT_CAUSE_LEN: Final[int] = 500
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
class OutboxDispositionResult:
    """Structured receipt for one O6 outbox disposition operation.

    Excludes raw ``payload`` and ``last_error`` (S04-DB §2-2 / ADR-014).
    """

    outbox_id: str
    event_id: str
    event_type: str
    tenant_id: str
    disposition: str
    root_cause: str
    previous_status: str
    status: str
    publish_attempts: int
    audit_event_id: str
    audit_action: str
    replayed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "outboxId": self.outbox_id,
            "eventId": self.event_id,
            "eventType": self.event_type,
            "tenantId": self.tenant_id,
            "disposition": self.disposition,
            "rootCause": self.root_cause,
            "previousStatus": self.previous_status,
            "status": self.status,
            "publishAttempts": self.publish_attempts,
            "auditEventId": self.audit_event_id,
            "auditAction": self.audit_action,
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


def _disposition_ledger_key(outbox_id: str) -> str:
    return f"outbox:{outbox_id}"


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


def _lock_outbox_for_disposition(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    outbox_id: str,
    lock_timeout_ms: int,
    apply_lock_timeout: bool,
) -> OutboxEvent | None:
    """Acquire bounded transaction lock timeout, advisory lock, and row FOR UPDATE lock."""
    try:
        if apply_lock_timeout:
            session.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout_ms}ms'"))
        lock_key = _disposition_advisory_lock_key(tenant_id=tenant_id, outbox_id=outbox_id)
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
        return session.scalar(
            select(OutboxEvent)
            .where(OutboxEvent.tenant_id == tenant_id, OutboxEvent.outbox_id == outbox_id)
            .with_for_update()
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


def _load_disposition_record(
    session: Session, *, tenant_id: uuid.UUID, outbox_id: str
) -> IdempotencyRecord | None:
    return session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.tenant_id == tenant_id,
            IdempotencyRecord.project_id.is_(None),
            IdempotencyRecord.endpoint == OUTBOX_DISPOSITION_ENDPOINT,
            IdempotencyRecord.idempotency_key == _disposition_ledger_key(outbox_id),
        )
    )


def dispose_failed_outbox_event(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    outbox_id: str,
    disposition: str,
    root_cause: str = "",
    now: dt.datetime,
    actor_type: str,
    actor_id: str | None,
    trace_id: str | None = None,
    lock_timeout_ms: int = DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
    apply_lock_timeout: bool = True,
) -> OutboxDispositionResult:
    """Dispose one parked (``failed``) outbox row inside the caller's transaction (S04-DB O6).

    Invariants enforced atomically in the caller's transaction:
    * Bounded lock wait (``SET LOCAL lock_timeout``) covers both the per-row
      advisory lock and the ``SELECT ... FOR UPDATE`` row lock; lock timeout or
      deadlock becomes retryable ``RES-LOCK-TIMEOUT/503``.
    * Requeue restores ``status='pending'`` with the **same** ``event_id``,
      resets ``publish_attempts=0`` and clears ``last_error``, writing one
      ``outbox.disposition.requeue`` audit row.
    * Discard requires a non-empty ``root_cause``, keeps the row parked
      (``status='failed'``) with its ``event_id`` intact, and writes one
      ``outbox.disposition.discard`` audit row.
    * Repeat calls with the same disposition and ``root_cause`` return the
      recorded receipt with ``replayed=True`` and write zero additional audit
      rows. Conflicting repeat calls raise ``GRAPH-IDEMPOTENCY-CONFLICT/409``.
    * Non-failed rows without a disposition record (including raw-SQL reverted
      break-glass rows) are refused with ``GRAPH-INVALID-TRANSITION/409`` and
      write zero audit rows.
    """
    if disposition not in OUTBOX_DISPOSITIONS:
        raise InvError(
            VAL_SCHEMA,
            f"unsupported outbox disposition: {disposition!r}",
            cause_ref=outbox_id,
        )
    if actor_type not in OUTBOX_DISPOSITION_ACTOR_TYPES:
        raise ValueError(f"unsupported disposition actor_type: {actor_type!r}")
    normalized_actor_id = actor_id.strip() if isinstance(actor_id, str) else None
    if actor_type != "system" and not normalized_actor_id:
        raise ValueError(f"{actor_type} disposition requires non-empty actor_id")
    if not isinstance(outbox_id, str) or not outbox_id.strip():
        raise InvError(VAL_SCHEMA, "outbox_id must be a non-empty string")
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

    event = _lock_outbox_for_disposition(
        session,
        tenant_id=tenant_id,
        outbox_id=outbox_id,
        lock_timeout_ms=validated_timeout,
        apply_lock_timeout=apply_lock_timeout,
    )
    if event is None:
        raise InvError(
            RES_OUTBOX_NOT_FOUND,
            f"outbox event not found: {outbox_id}",
            status=404,
            retryable=False,
            cause_ref=outbox_id,
        )

    digest = _disposition_request_digest(
        outbox_id=event.outbox_id,
        event_id=event.event_id,
        disposition=disposition,
        root_cause=normalized_root_cause,
    )
    existing = _load_disposition_record(session, tenant_id=tenant_id, outbox_id=event.outbox_id)
    if existing is not None:
        if existing.request_sha256 != digest:
            raise InvError(
                GRAPH_IDEMPOTENCY_CONFLICT,
                "outbox event was already disposed with a different disposition or root cause",
                status=409,
                retryable=False,
                cause_ref=event.outbox_id,
            )
        stored = existing.response_body or {}
        if stored.get("disposition") == "requeue" and event.status == "failed":
            raise InvError(
                GRAPH_IDEMPOTENCY_CONFLICT,
                "requeued outbox event returned to failed status; inspect prior disposition",
                status=409,
                retryable=False,
                cause_ref=event.outbox_id,
            )
        return OutboxDispositionResult(
            outbox_id=str(stored.get("outboxId", event.outbox_id)),
            event_id=str(stored.get("eventId", event.event_id)),
            event_type=str(stored.get("eventType", event.event_type)),
            tenant_id=str(stored.get("tenantId", str(tenant_id))),
            disposition=str(stored.get("disposition", disposition)),
            root_cause=str(stored.get("rootCause", normalized_root_cause)),
            previous_status=str(stored.get("previousStatus", "failed")),
            status=event.status,
            publish_attempts=int(event.publish_attempts),
            audit_event_id=str(stored["auditEventId"]),
            audit_action=str(stored["auditAction"]),
            replayed=True,
        )

    if event.status != "failed":
        raise InvError(
            GRAPH_INVALID_TRANSITION,
            f"only failed outbox events can be disposed (current status: {event.status})",
            status=409,
            retryable=False,
            cause_ref=event.outbox_id,
        )

    previous_status = event.status
    previous_publish_attempts = int(event.publish_attempts)
    audit_action = OUTBOX_DISPOSITION_AUDIT_ACTIONS[disposition]

    if disposition == "requeue":
        event.status = "pending"
        event.publish_attempts = 0
        event.last_error = None
        event.published_at = None
        new_status = "pending"
    else:
        new_status = "failed"

    audit_event_id = record_event(
        session,
        now=now,
        actor_type=actor_type,
        actor_id=normalized_actor_id,
        action=audit_action,
        outcome="allow",
        tenant_id=tenant_id,
        trace_id=trace_id,
        target_type="outbox_event",
        target_id=event.outbox_id,
        detail={
            "outboxId": event.outbox_id,
            "eventId": event.event_id,
            "eventType": event.event_type,
            "disposition": disposition,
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
        tenant_id=str(tenant_id),
        disposition=disposition,
        root_cause=normalized_root_cause,
        previous_status=previous_status,
        status=new_status,
        publish_attempts=int(event.publish_attempts),
        audit_event_id=audit_event_id,
        audit_action=audit_action,
        replayed=False,
    )

    session.execute(
        insert(IdempotencyRecord).values(
            record_id=new_id("idempotency"),
            tenant_id=tenant_id,
            project_id=None,
            endpoint=OUTBOX_DISPOSITION_ENDPOINT,
            idempotency_key=_disposition_ledger_key(event.outbox_id),
            request_sha256=digest,
            response_status=200,
            response_body=result.to_dict(),
            created_at=now,
            expires_at=now + _OUTBOX_DISPOSITION_LEDGER_TTL,
        )
    )
    session.flush()
    return result
