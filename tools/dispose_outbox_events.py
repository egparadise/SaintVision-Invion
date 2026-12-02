"""Bounded, idempotent, audited operator command for S04-DB O6 outbox disposition.

Disposes parked (``failed``) ``public.outbox_events`` rows through the
authenticated transactional service entry points:
* :func:`saintvision.services.evidence.dispose_failed_outbox_event_with_token`
  (``--auth-mode oidc``, default): verifies a signed bearer token from
  ``--token-env`` against the offline OIDC trust bundle, applies the finite
  ``lock_timeout`` before the first DB identity lookup, resolves the active
  user, enforces ``public.business_admin_allowed(..., 'resources.manage')``,
  and commits state, audit, and idempotency ledger atomically.
* :func:`saintvision.services.evidence.dispose_failed_outbox_event_as_system`
  (``--auth-mode system``): applies the finite ``lock_timeout`` before the first
  catalog lookup and derives both tenant and actor identity strictly from
  PostgreSQL ``current_user`` and DBA-configured ``pg_catalog.pg_db_role_setting``
  (``inv.outbox_disposition_tenant``), refusing ``inv_app`` and unpinned roles.

No separate pre-flight unbounded DB identity transaction is opened, and the
engine also sets connection-level ``lock_timeout`` as defense-in-depth.
Raw ``payload``, ``last_error``, ``idempotency_key``, bearer tokens, and
database credentials are never emitted.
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
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
CONTROL_PLANE_SRC = REPO_ROOT / "services" / "control-plane" / "src"
for candidate in (SRC_ROOT, CONTROL_PLANE_SRC):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from saintvision.config import SettingUnresolved
from saintvision.db.session import make_session_factory
from saintvision.errors import (
    AUTH_INVALID_CREDENTIAL,
    AUTH_MISSING_CREDENTIAL,
    ErrorCategory,
    RES_LOCK_TIMEOUT,
    VAL_SCHEMA,
    InvError,
)
from saintvision.identity.oidc import TokenVerifier, load_access_tokens
from saintvision.services.evidence import (
    DEFAULT_OUTBOX_DISPOSITION_LOCK_TIMEOUT_MS,
    MAX_OUTBOX_DISPOSITION_BATCH_SIZE,
    MAX_OUTBOX_DISPOSITION_KEY_LEN,
    OUTBOX_DISPOSITIONS,
    dispose_failed_outbox_event_as_system,
    dispose_failed_outbox_event_with_token,
)

AUTH_MODES = ("oidc", "system")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_INVALID_INPUT = 2
EXIT_LOCK_TIMEOUT = 3
EXIT_UNAUTHORIZED = 4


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


def _load_offline_oidc_verifier(*, token_env: str) -> tuple[TokenVerifier, str]:
    """Load the offline OIDC trust bundle and bearer token with zero DB queries."""
    from jwt import PyJWTError

    token = os.environ.get(token_env, "").strip()
    if not token:
        raise InvError(
            AUTH_MISSING_CREDENTIAL,
            f"operator bearer token environment variable {token_env!r} is not set",
            status=401,
            retryable=False,
        )
    raw_tenant = os.environ.get("INV_OIDC_TENANT_ID", "").strip()
    tenant_id: str | None = None
    if raw_tenant:
        try:
            tenant_id = str(uuid.UUID(raw_tenant))
        except ValueError:
            raise InvError(
                AUTH_INVALID_CREDENTIAL,
                "INV_OIDC_TENANT_ID must be a valid UUID",
                status=401,
                retryable=False,
            ) from None
    raw_clients = os.environ.get("INV_OIDC_CLIENT_IDS", "").strip()
    client_ids = [item.strip() for item in raw_clients.split(",") if item.strip()]
    oidc_settings = SimpleNamespace(
        tenant_id=tenant_id,
        oidc_issuer=os.environ.get("INV_OIDC_ISSUER", "").strip() or None,
        oidc_audience=os.environ.get("INV_OIDC_AUDIENCE", "").strip() or None,
        oidc_client_ids=client_ids or None,
        oidc_jwks_file=os.environ.get("INV_OIDC_JWKS_FILE", "").strip() or None,
    )
    try:
        verifier = load_access_tokens(oidc_settings)
    except SettingUnresolved as error:
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            str(error),
            status=401,
            retryable=False,
        ) from None
    except (ValueError, TypeError, KeyError, OSError, RecursionError, PyJWTError):
        raise InvError(
            AUTH_INVALID_CREDENTIAL,
            "offline OIDC verifier configuration or JWKS bundle is invalid",
            status=401,
            retryable=False,
        ) from None
    return verifier, token


def execute_disposition_batch(
    *,
    dsn: str,
    auth_mode: str,
    token_env: str,
    outbox_ids: list[str],
    disposition: str,
    idempotency_key: str,
    root_cause: str,
    trace_id: str,
    lock_timeout_ms: int,
    now: dt.datetime,
) -> tuple[int, dict[str, Any]]:
    """Run bounded per-row transactions through authenticated public service entry points."""
    token_verifier: TokenVerifier | None = None
    bearer_token: str | None = None
    if auth_mode == "oidc":
        try:
            token_verifier, bearer_token = _load_offline_oidc_verifier(token_env=token_env)
        except InvError as error:
            return EXIT_UNAUTHORIZED, {
                "schemaVersion": 1,
                "command": "dispose_outbox_events",
                "executedAt": now.isoformat(),
                "authMode": auth_mode,
                "ok": False,
                "errorCode": error.code,
                "status": error.status,
                "retryable": error.retryable,
                "detail": error.message if error.public else "authentication or authorization denied",
            }

    # Connection-level lock_timeout as defense-in-depth in addition to per-tx SET LOCAL.
    engine = create_engine(
        _sqlalchemy_dsn(dsn),
        future=True,
        connect_args={"options": f"-c lock_timeout={lock_timeout_ms}ms"},
    )
    factory = make_session_factory(engine)
    results: list[dict[str, Any]] = []
    applied = 0
    replayed = 0
    failed = 0
    saw_lock_timeout = False
    saw_invalid = False
    saw_auth = False
    observed_tenant_id: str | None = None
    observed_actor_type: str | None = None
    observed_actor_id: str | None = None
    observed_authority_source: str | None = None

    try:
        for outbox_id in outbox_ids:
            try:
                with factory() as session:
                    with session.begin():
                        if auth_mode == "oidc":
                            assert token_verifier is not None and bearer_token is not None
                            outcome = dispose_failed_outbox_event_with_token(
                                session,
                                token_verifier=token_verifier,
                                bearer_token=bearer_token,
                                outbox_id=outbox_id,
                                disposition=disposition,
                                idempotency_key=idempotency_key,
                                root_cause=root_cause,
                                now=now,
                                trace_id=trace_id,
                                lock_timeout_ms=lock_timeout_ms,
                            )
                        else:
                            outcome = dispose_failed_outbox_event_as_system(
                                session,
                                outbox_id=outbox_id,
                                disposition=disposition,
                                idempotency_key=idempotency_key,
                                root_cause=root_cause,
                                now=now,
                                trace_id=trace_id,
                                lock_timeout_ms=lock_timeout_ms,
                            )
                observed_tenant_id = outcome.tenant_id
                observed_actor_type = outcome.actor_type
                observed_actor_id = outcome.actor_id
                observed_authority_source = outcome.authority_source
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
                elif error.category == ErrorCategory.AUTH:
                    saw_auth = True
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
    elif saw_lock_timeout and failed == sum(
        1 for item in results if not item.get("ok") and item.get("errorCode") == RES_LOCK_TIMEOUT
    ):
        exit_code = EXIT_LOCK_TIMEOUT
    elif saw_auth:
        exit_code = EXIT_UNAUTHORIZED
    elif saw_invalid:
        exit_code = EXIT_INVALID_INPUT
    else:
        exit_code = EXIT_FAILURE

    receipt: dict[str, Any] = {
        "schemaVersion": 1,
        "command": "dispose_outbox_events",
        "executedAt": now.isoformat(),
        "authMode": auth_mode,
        "authoritySource": observed_authority_source,
        "tenantId": observed_tenant_id,
        "disposition": disposition,
        "actorType": observed_actor_type,
        "actorId": observed_actor_id,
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
    parser.add_argument(
        "--auth-mode",
        default="oidc",
        choices=AUTH_MODES,
        help="trusted authority source: oidc (verified JWT + business_admin_allowed) or system (DBA-bound PG role)",
    )
    parser.add_argument(
        "--token-env",
        default="INV_OUTBOX_DISPOSITION_TOKEN",
        help="environment variable holding the operator bearer JWT for --auth-mode=oidc",
    )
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
        "--idempotency-key",
        required=True,
        help=f"operator decision key for idempotent retry vs new failure cycle (1..{MAX_OUTBOX_DISPOSITION_KEY_LEN} chars)",
    )
    parser.add_argument(
        "--root-cause",
        default="",
        help="root cause description (required for discard; <= 500 chars)",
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
        outbox_ids = _normalise_batch(args.outbox_id)
        now = _parse_iso_utc(args.now)
        idempotency_key = args.idempotency_key.strip()
        if not idempotency_key or len(idempotency_key) > MAX_OUTBOX_DISPOSITION_KEY_LEN:
            raise ValueError(
                f"--idempotency-key must be 1..{MAX_OUTBOX_DISPOSITION_KEY_LEN} characters"
            )
        if args.disposition == "discard" and not args.root_cause.strip():
            raise ValueError("--root-cause is required when --disposition=discard")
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
        auth_mode=args.auth_mode,
        token_env=args.token_env,
        outbox_ids=outbox_ids,
        disposition=args.disposition,
        idempotency_key=idempotency_key,
        root_cause=args.root_cause,
        trace_id=trace_id,
        lock_timeout_ms=args.lock_timeout_ms,
        now=now,
    )
    _write_receipt(receipt, args.output)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
