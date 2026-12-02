"""Bounded, idempotent, audited operator command for S04-DB O6 outbox disposition.

Disposes parked (``failed``) ``public.outbox_events`` rows through the canonical
transactional service :func:`saintvision.services.evidence.dispose_failed_outbox_event`
inside a tenant-scoped transaction with ``SET LOCAL lock_timeout``.

* ``requeue`` returns a ``failed`` row to ``pending`` preserving the exact
  ``event_id``, resets ``publish_attempts`` to ``0``, clears ``last_error``,
  and writes one ``outbox.disposition.requeue`` audit row.
* ``discard`` requires a non-empty ``--root-cause``, keeps the row parked
  (``status='failed'``) with its ``event_id`` intact, and writes one
  ``outbox.disposition.discard`` audit row.
* Repeated calls with the same disposition and root cause replay the stored
  receipt (``replayed=true``) without writing duplicate audit rows.
* Raw ``payload``, ``last_error``, and database credentials are never emitted.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from saintvision.db.session import make_session_factory, tenant_scope
from saintvision.errors import RES_LOCK_TIMEOUT, VAL_SCHEMA, InvError
from saintvision.services.evidence import (
    DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
    MAX_OUTBOX_DISPOSITION_BATCH_SIZE,
    OUTBOX_DISPOSITION_ACTOR_TYPES,
    OUTBOX_DISPOSITIONS,
    dispose_failed_outbox_event,
)

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_INVALID_INPUT = 2
EXIT_LOCK_TIMEOUT = 3


def _sqlalchemy_dsn(raw_dsn: str) -> str:
    value = raw_dsn.strip()
    if value.startswith("postgresql+psycopg://"):
        return value
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://") :]
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value[len("postgres://") :]
    raise ValueError("database DSN must use postgresql:// or postgresql+psycopg:// scheme")


def _parse_iso_utc(raw: str | None) -> dt.datetime:
    if raw is None:
        return dt.datetime.now(dt.timezone.utc)
    parsed = dt.datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        raise ValueError("--now must include a timezone offset")
    return parsed.astimezone(dt.timezone.utc)


def _normalise_batch(raw_ids: list[str] | None) -> list[str]:
    if not raw_ids:
        raise ValueError("at least one --outbox-id is required")
    unique = sorted({item.strip() for item in raw_ids if item and item.strip()})
    if not unique:
        raise ValueError("at least one non-empty --outbox-id is required")
    if len(unique) > MAX_OUTBOX_DISPOSITION_BATCH_SIZE:
        raise ValueError(
            f"batch size {len(unique)} exceeds maximum bounded limit "
            f"{MAX_OUTBOX_DISPOSITION_BATCH_SIZE}"
        )
    return unique


def execute_disposition_batch(
    *,
    dsn: str,
    tenant_id: uuid.UUID,
    outbox_ids: list[str],
    disposition: str,
    root_cause: str,
    actor_type: str,
    actor_id: str | None,
    trace_id: str,
    lock_timeout_ms: int,
    now: dt.datetime,
) -> tuple[int, dict[str, Any]]:
    """Run bounded per-row transactions and return ``(exit_code, json_receipt)``."""
    engine = create_engine(_sqlalchemy_dsn(dsn), future=True)
    factory = make_session_factory(engine)
    results: list[dict[str, Any]] = []
    applied = 0
    replayed = 0
    failed = 0
    saw_lock_timeout = False
    saw_invalid = False
    try:
        for outbox_id in outbox_ids:
            try:
                with factory() as session:
                    with session.begin():
                        with tenant_scope(session, tenant_id):
                            outcome = dispose_failed_outbox_event(
                                session,
                                tenant_id=tenant_id,
                                outbox_id=outbox_id,
                                disposition=disposition,
                                root_cause=root_cause,
                                now=now,
                                actor_type=actor_type,
                                actor_id=actor_id,
                                trace_id=trace_id,
                                lock_timeout_ms=lock_timeout_ms,
                            )
                entry = outcome.to_dict()
                entry["ok"] = True
                results.append(entry)
                if outcome.replayed:
                    replayed += 1
                else:
                    applied += 1
            except InvError as error:
                failed += 1
                if error.code == RES_LOCK_TIMEOUT:
                    saw_lock_timeout = True
                elif error.code == VAL_SCHEMA:
                    saw_invalid = True
                results.append(
                    {
                        "ok": False,
                        "outboxId": outbox_id,
                        "errorCode": error.code,
                        "status": error.status,
                        "retryable": error.retryable,
                        "detail": error.message if error.public else "request rejected",
                    }
                )
    finally:
        engine.dispose()

    if failed == 0:
        exit_code = EXIT_OK
    elif saw_invalid:
        exit_code = EXIT_INVALID_INPUT
    elif saw_lock_timeout and failed == sum(
        1 for item in results if not item.get("ok") and item.get("errorCode") == RES_LOCK_TIMEOUT
    ):
        exit_code = EXIT_LOCK_TIMEOUT
    else:
        exit_code = EXIT_FAILURE

    receipt: dict[str, Any] = {
        "schemaVersion": 1,
        "command": "dispose_outbox_events",
        "executedAt": now.isoformat(),
        "tenantId": str(tenant_id),
        "disposition": disposition,
        "actorType": actor_type,
        "actorId": actor_id,
        "traceId": trace_id,
        "lockTimeoutMs": lock_timeout_ms,
        "boundedBatchLimit": MAX_OUTBOX_DISPOSITION_BATCH_SIZE,
        "summary": {
            "requested": len(outbox_ids),
            "applied": applied,
            "replayed": replayed,
            "failed": failed,
        },
        "results": results,
    }
    return exit_code, receipt


def _write_receipt(receipt: dict[str, Any], output: Path | None) -> None:
    rendered = json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        temp = output.with_name(output.name + ".tmp")
        temp.write_text(rendered, encoding="utf-8")
        temp.replace(output)
    print(rendered, end="")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bounded, idempotent, audited operator command for failed outbox rows (S04-DB O6).",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--dsn-env",
        default="INV_OUTBOX_DISPOSITION_DSN",
        help="environment variable holding the PostgreSQL DSN (default: INV_OUTBOX_DISPOSITION_DSN)",
    )
    parser.add_argument("--tenant-id", required=True, help="target tenant UUID")
    parser.add_argument(
        "--outbox-id",
        action="append",
        required=True,
        help=f"target outbox_id (repeatable; max {MAX_OUTBOX_DISPOSITION_BATCH_SIZE} unique IDs)",
    )
    parser.add_argument(
        "--disposition",
        required=True,
        choices=OUTBOX_DISPOSITIONS,
        help="disposition action: requeue (failed->pending, same event_id) or discard (root cause + audit)",
    )
    parser.add_argument(
        "--root-cause",
        default="",
        help="root cause description (required for discard; <= 500 chars)",
    )
    parser.add_argument(
        "--actor-type",
        default="user",
        choices=OUTBOX_DISPOSITION_ACTOR_TYPES,
        help="actor type for canonical audit row (default: user)",
    )
    parser.add_argument(
        "--actor-id",
        default=None,
        help="actor identifier (required when --actor-type=user)",
    )
    parser.add_argument(
        "--trace-id",
        default=None,
        help="optional 32-hex W3C trace ID (generated if omitted)",
    )
    parser.add_argument(
        "--lock-timeout-ms",
        type=int,
        default=DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
        help=f"SET LOCAL lock_timeout budget in ms (default: {DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS})",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="optional ISO-8601 UTC timestamp for deterministic execution",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="optional path to write structured JSON receipt atomically",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        tenant_id = uuid.UUID(args.tenant_id)
        outbox_ids = _normalise_batch(args.outbox_id)
        now = _parse_iso_utc(args.now)
        if args.disposition == "discard" and not args.root_cause.strip():
            raise ValueError("--root-cause is required when --disposition=discard")
        if args.actor_type != "system" and not (args.actor_id and args.actor_id.strip()):
            raise ValueError(f"--actor-id is required when --actor-type={args.actor_type}")
        if args.lock_timeout_ms < 1 or args.lock_timeout_ms > 600_000:
            raise ValueError("--lock-timeout-ms must be between 1 and 600000")
        trace_id = args.trace_id if args.trace_id is not None else secrets.token_hex(16)
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            raise ValueError(f"environment variable {args.dsn_env!r} is not set")
        _sqlalchemy_dsn(dsn)
    except ValueError as error:
        error_receipt = {
            "schemaVersion": 1,
            "command": "dispose_outbox_events",
            "ok": False,
            "errorCode": VAL_SCHEMA,
            "detail": str(error),
        }
        _write_receipt(error_receipt, args.output)
        return EXIT_INVALID_INPUT

    exit_code, receipt = execute_disposition_batch(
        dsn=dsn,
        tenant_id=tenant_id,
        outbox_ids=outbox_ids,
        disposition=args.disposition,
        root_cause=args.root_cause,
        actor_type=args.actor_type,
        actor_id=args.actor_id.strip() if isinstance(args.actor_id, str) else None,
        trace_id=trace_id,
        lock_timeout_ms=args.lock_timeout_ms,
        now=now,
    )
    _write_receipt(receipt, args.output)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
