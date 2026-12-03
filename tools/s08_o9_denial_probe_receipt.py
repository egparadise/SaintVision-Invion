"""Standalone O9/T6 denial-probe receipt producer and verifier.

This tool implements the O9/T6 synthetic denial-probe reconciliation contract
against the canonical denial audit path established in
``tests/integration/test_canonical_denial_audit_real_pg.py`` (revision
``38346780``) without modifying the shared S04/S08 operational collector,
operational task registration, or any integration ref.

Design invariants (O9 / T6):

* **Response-captured denominator.** The denominator is the exact list of
  denial HTTP responses captured by the probe (each carrying a canonical
  problem ``traceId`` and matching ``traceparent`` header), never an access
  log and never a raw SQL count of ``audit_events``.
* **Exact 1:1 trace and identity matching.** Every captured probe denial must
  match **exactly one** ``public.audit_events`` row with ``outcome = 'deny'``
  on the same ``trace_id`` AND matching expected ``tenant_id`` (caller tenant,
  or ``NULL`` for anonymous), ``actor_type``, ``actor_id``, ``target_type``,
  ``target_id``, ``reason_code``, bounded identifier-free ``action``
  (``<= 64`` chars), and empty ``detail``.
* **Adversarial controls.**
  - Duplicates (duplicate audit rows for one probe trace, or duplicate traceId
    across two probe responses) -> ``MEASURED_FAIL``.
  - Omissions (zero ``outcome = 'deny'`` audit rows for a captured probe
    trace, including when only a non-deny row shares the trace) ->
    ``MEASURED_FAIL``.
  - Equal-count substitutions (swapped traces with identical total deny row
    counts, or same-trace identity/detail tampering) -> ``MEASURED_FAIL``.
  - Unrelated traffic (background ``outcome = 'deny'`` or ``outcome != 'deny'``
    rows on distinct traceIds) -> tracked transparently in metrics without
    causing false failures or disguising omissions.
* **Strict redaction & bounded categories.** A per-run 32-byte random salt
  (never persisted) keys all HMAC-SHA256 fingerprints. Response error codes
  outside the closed canonical error-code catalog are collapsed to
  ``UNEXPECTED_NON_CANONICAL_CODE`` / ``MISSING_OR_INVALID_CODE`` before
  entering any receipt object, invalid actions are redacted, every nested
  metadata object (including ``source.database``) has a closed schema, and CLI
  diagnostics emit only bounded error categories (never raw database/server
  error text).
* **Pre-connection & pre-write disposable loopback enforcement.** CLI ``probe``
  requires ``--disposable-loopback-fixture`` and ``--authorize-fixture-db``
  matching a disposable database-name prefix on an explicit loopback host
  BEFORE opening any connection, and re-verifies loopback peer/server
  addresses and database name BEFORE the first write.
* **Explicit timing separation.** Real per-response capture timestamps are
  recorded in ``cases[*].observedAt`` inside ``source.probeWindow``, separated
  from ``source.auditSnapshotWindow`` (which occurs at or after
  ``probeWindow.finishedAt``), and ``source.auditQueryScope`` explicitly marks
  that unrelated audit counts span all retained ``public.audit_events`` rows
  in the disposable fixture database.
* **Disposable fixture boundary.** Operational O9 remains ``NOT_REGISTERED`` in
  the shared collector; this standalone producer emits ``RECORDED_ONLY``
  (``verdict = "NOT_OBSERVED"``, ``acceptanceClaim = False``, ``doneEvidence =
  False``, exit code 3) for a clean disposable loopback match, and
  ``MEASURED_FAIL`` (``verdict = "FAIL"``, exit code 1) for any violation.
  Exit code 0 (operational ``PASS``) is unreachable by design.
* **Database-clock upper bound of the audit read (schema 2).** The audit
  snapshot window is the producer host's wall clock and ``source.database.
  observedAt`` is a whole-second ``clock_timestamp()`` sampled *inside* the read,
  so neither bounds when the read finished on the database clock.  Schema 2
  records ``source.auditDatabaseUpperBoundAt``: a microsecond
  ``clock_timestamp()`` read on the same connection and transaction after the
  audit rows were fetched.  A consumer can compare it with a later database
  snapshot of the same database.  Schema 1 receipts stay verifiable but carry
  no such bound; nothing here supplies one for them.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
import datetime as dt
import hmac
import importlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any, Callable, Iterable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
CONTROL_PLANE_SRC_ROOT = REPO_ROOT / "services" / "control-plane" / "src"
for _bootstrap_path in (REPO_ROOT, CONTROL_PLANE_SRC_ROOT, SRC_ROOT):
    if _bootstrap_path.is_dir() and str(_bootstrap_path) not in sys.path:
        sys.path.insert(0, str(_bootstrap_path))

from saintvision import errors as sv_errors  # noqa: E402
from saintvision.api import problem as sv_problem  # noqa: E402
from saintvision.ids import is_trace_id  # noqa: E402
from tools.operational_evidence import (  # noqa: E402
    COMMIT_PATTERN,
    EXIT_BY_VERDICT,
    LABEL_PATTERN,
    SHA256_PATTERN,
    assert_no_secrets,
    collect_provenance_at_root as _collect_provenance_at_root,
    collector_sha256,
    database_identity as _database_identity,
    default_label,
    input_binding_sha256,
    normalise_dsn,
    overall_verdict,
    parse_timestamp,
    validate_common,
    write_evidence as _write_evidence_pair,
)


SCHEMA_VERSION = "s08-o9-denial-probe-receipt:2"
# Receipts written before the database-clock upper bound existed; verifiable,
# but without ``source.auditDatabaseUpperBoundAt``.
LEGACY_SCHEMA_VERSION = "s08-o9-denial-probe-receipt:1"
SCHEMA_VERSIONS = (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION)
DATABASE_UPPER_BOUND_KEY = "auditDatabaseUpperBoundAt"
MICROSECOND_UTC_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z"
)
CRITERIA_VERSION = "1.3.1"
CRITERIA_HEAD = "1efda4ed328599b8ca4165c6f5aaf7fbe21ca303"
CRITERIA_PATH = "docs/vault/30_Development/S04-DB_S08-DB_운영_판정_기준.md"
CRITERIA = {
    "version": CRITERIA_VERSION,
    "sourceHead": CRITERIA_HEAD,
    "path": CRITERIA_PATH,
}
SOURCE_KIND = "postgresql-o9-denial-probe-disposable-loopback"
TARGET_CLASS = "disposable_fixture"
AUDIT_QUERY_SCOPE = "all_retained_audit_events"
REQUIRED_OBSERVATIONS = ("O9",)
APP_ROLE_DEFAULT = "inv_app"
MAX_ACTION_LENGTH = 64

REDACTED_INVALID_ACTION = "[REDACTED_INVALID_ACTION]"
MISSING_OR_INVALID_CODE = "MISSING_OR_INVALID_CODE"
UNEXPECTED_NON_CANONICAL_CODE = "UNEXPECTED_NON_CANONICAL_CODE"

#: Closed set of canonical SaintVision error codes imported directly from
#: ``saintvision.errors`` and ``saintvision.api.problem``. Any response ``code``
#: outside this closed set is collapsed to ``UNEXPECTED_NON_CANONICAL_CODE`` so
#: unregistered private text from a buggy/hostile server can never enter output.
_CANONICAL_CODE_PATTERN = re.compile(
    r"^(?:AUTH|SEC|VAL|RES|GRAPH|VERIFY|BUDGET|CTX|SYS)-[A-Z0-9][A-Z0-9-]{1,48}$"
)


def _load_known_canonical_error_codes() -> frozenset[str]:
    codes: set[str] = set()
    for module in (sv_errors, sv_problem):
        for name, value in vars(module).items():
            if name.isupper() and isinstance(value, str) and _CANONICAL_CODE_PATTERN.fullmatch(value):
                codes.add(value)
    return frozenset(codes)


KNOWN_CANONICAL_ERROR_CODES: frozenset[str] = _load_known_canonical_error_codes()
KNOWN_DENIAL_ERROR_CODES: frozenset[str] = frozenset(
    code for code in KNOWN_CANONICAL_ERROR_CODES if code.startswith(("AUTH-", "SEC-"))
)
ALLOWED_CAPTURED_CODES: frozenset[str] = KNOWN_CANONICAL_ERROR_CODES | frozenset(
    {MISSING_OR_INVALID_CODE, UNEXPECTED_NON_CANONICAL_CODE}
)

ALLOWED_HTTP_STATUSES = frozenset({401, 403})
ALLOWED_ACTOR_TYPES = frozenset({"user", "node", "agent", "system", "anonymous"})
ALLOWED_OUTCOMES = frozenset({"allow", "deny", "error"})
ALLOWED_TARGET_TYPES = frozenset({"project", "run", "workspace", "node", "artifact", "release"})
TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
RAW_ID_IN_ACTION_PATTERN = re.compile(
    r"(?:^|[^A-Za-z0-9_])(?:prj|usr|mdl|ver|run|stp|apr|aud|obx|evd|idm|nod|wks)_[0-9A-Za-z]{16,}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
DISPOSABLE_DB_NAME_PATTERN = re.compile(
    r"^(?:o9_|inv_test_|inv_backend_test_|disposable_|fixture_)[a-z0-9_]{4,55}$"
)
DIGITS_PATTERN = re.compile(r"^[0-9]{1,20}$")
SERVER_VERSION_NUM_PATTERN = re.compile(r"^[0-9]{5,8}$")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")

NO_PROBES_REASON = "no denial probe responses were captured"
RECORDED_REASON = (
    "all captured denial response traces matched exactly one expected denial audit row "
    "on a disposable loopback fixture; operational O9 remains unregistered"
)

CASE_STATUSES = frozenset(
    {
        "MATCHED",
        "OMITTED",
        "DUPLICATE_AUDIT_TRACE",
        "IDENTITY_MISMATCH",
        "PROBE_INTEGRITY_ERROR",
    }
)

MISMATCH_FIELDS = frozenset(
    {
        "tenant",
        "actorType",
        "actor",
        "targetType",
        "target",
        "reasonCode",
        "action",
        "detailNotEmpty",
    }
)

_TOP_LEVEL_KEYS = frozenset(
    {
        "schemaVersion",
        "taskIds",
        "criteria",
        "acceptanceClaim",
        "verdict",
        "doneEvidence",
        "codeSha",
        "provenance",
        "source",
        "observations",
    }
)
_CRITERIA_KEYS = frozenset({"version", "sourceHead", "path"})
_PROVENANCE_KEYS = frozenset(
    {"branch", "workingTreeClean", "contentClean", "executor", "collectorSha256"}
)
_SOURCE_KEYS = frozenset(
    {
        "kind",
        "targetClass",
        "dsnEnvironment",
        "auditQueryScope",
        "sourceStartedAt",
        "sourceFinishedAt",
        "probeWindow",
        "auditSnapshotWindow",
        "database",
        "reader",
        "inputBindingSha256",
    }
)
_SOURCE_KEYS_V2 = _SOURCE_KEYS | {DATABASE_UPPER_BOUND_KEY}
_WINDOW_KEYS = frozenset({"startedAt", "finishedAt"})
_DATABASE_KEYS = frozenset(
    {
        "databaseIdentitySha256",
        "databaseNameSha256",
        "systemIdentifierObserved",
        "databaseOid",
        "serverVersionNum",
        "migrationHead",
        "transactionIsolation",
        "transactionReadOnly",
        "snapshotSha256",
        "observedAt",
    }
)
_READER_KEYS = frozenset({"isSuperuser", "bypassRls", "appRoleMember"})
_O9_KEYS = frozenset(
    {
        "status",
        "reason",
        "recordOnly",
        "probeMatchPassed",
        "metrics",
        "cases",
    }
)
_METRICS_KEYS = frozenset(
    {
        "capturedProbeCount",
        "distinctProbeTraceCount",
        "duplicateProbeTraceCount",
        "invalidProbeTraceCount",
        "unexpectedProbeResponseCount",
        "actionViolationCount",
        "auditDenyRowCount",
        "auditNonDenyRowCount",
        "matchedProbeCount",
        "omittedProbeCount",
        "duplicateAuditTraceCount",
        "excessAuditRowsForProbeTraces",
        "identityMismatchCount",
        "detailRedactionViolationCount",
        "nonDenyRowsOnProbeTraceCount",
        "unrelatedDenialAuditCount",
        "unrelatedNonDenyAuditCount",
        "equalCountSubstitutionDetected",
    }
)
_CASE_KEYS = frozenset(
    {
        "caseId",
        "observedAt",
        "traceFingerprint",
        "expectedHttpStatus",
        "capturedHttpStatus",
        "expectedReasonCode",
        "capturedReasonCode",
        "expectedActorType",
        "expectedTenantPresent",
        "expectedActorPresent",
        "expectedTargetType",
        "expectedTargetPresent",
        "expectedAction",
        "traceIdValid",
        "traceparentMatched",
        "statusMatched",
        "codeMatched",
        "actionBoundedAndClean",
        "duplicateProbeTrace",
        "matchingDenyRowCount",
        "nonDenyRowsOnTrace",
        "mismatchFields",
        "status",
    }
)

AUDIT_READ_SQL = """
SELECT event_id,
       occurred_at,
       tenant_id,
       actor_type,
       actor_id,
       target_type,
       target_id,
       reason_code,
       action,
       trace_id,
       outcome,
       detail
  FROM public.audit_events
 ORDER BY occurred_at, event_id
"""


class DisposableTargetError(ValueError):
    """Raised when a target DSN or connected DB fails disposable loopback enforcement."""

    def __init__(self, category: str, detail: str) -> None:
        super().__init__(detail)
        self.category = category


class ProbeDependencyError(RuntimeError):
    """Raised when a required runtime dependency for probe execution is unavailable."""

    def __init__(self, category: str = "missing_probe_dependency") -> None:
        super().__init__(category)
        self.category = category


_REQUIRED_PROBE_DEPENDENCIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("inv", ()),
    ("inv.contracts", ("catalog", "validate_contract")),
    ("inv.errors", ("DomainError",)),
    ("inv.identity", ("AccessTokens", "strict_object")),
    ("fastapi.testclient", ("TestClient",)),
    ("sqlalchemy", ("create_engine",)),
    ("psycopg", ("connect",)),
)


def verify_probe_runtime_dependencies() -> None:
    """Verify probe runtime dependencies before opening connections or executing probes.

    Prevents missing lazy runtime dependencies (such as ``inv`` or
    ``jsonschema[format]``) from surfacing as synthetic HTTP 500 responses and
    publishing spurious ``MEASURED_FAIL`` receipts.
    """
    for module_name, attr_names in _REQUIRED_PROBE_DEPENDENCIES:
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            raise ProbeDependencyError("missing_probe_dependency") from exc
        for attr_name in attr_names:
            if not hasattr(module, attr_name):
                raise ProbeDependencyError("missing_probe_dependency")
    try:
        contracts_mod = importlib.import_module("inv.contracts")
        contracts_mod.catalog()
    except Exception as exc:  # noqa: BLE001
        raise ProbeDependencyError("missing_probe_dependency") from exc


def iso_precise(value: dt.datetime) -> str:
    """Render timezone-aware UTC timestamp with microsecond precision."""
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(dt.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_loopback_ip(host: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not host or not isinstance(host, str):
        return None
    stripped = host.strip()
    if not stripped:
        return None
    if stripped.startswith("[") and stripped.endswith("]"):
        stripped = stripped[1:-1]
    try:
        addr = ipaddress.ip_address(stripped)
    except ValueError:
        return None
    return addr if addr.is_loopback else None


def _is_loopback_host(host: str | None) -> bool:
    if not host or not isinstance(host, str):
        return False
    stripped = host.strip().lower()
    if not stripped:
        return False
    if stripped == "localhost":
        return True
    return _parse_loopback_ip(stripped) is not None


def validate_disposable_loopback_dsn(dsn: str, *, authorized_fixture_db: str) -> tuple[str, str]:
    """Validate a disposable loopback target BEFORE opening any network connection.

    Enforces:
    1. ``authorized_fixture_db`` matches ``DISPOSABLE_DB_NAME_PATTERN``.
    2. DSN specifies explicit loopback host(s) only (no remote hosts, no empty
       socket host, no non-loopback ``hostaddr``).
    3. DSN database name exactly equals ``authorized_fixture_db``.

    Returns ``(sqlalchemy_dsn, libpq_dsn)``.
    """
    if not isinstance(authorized_fixture_db, str) or not DISPOSABLE_DB_NAME_PATTERN.fullmatch(
        authorized_fixture_db
    ):
        raise DisposableTargetError(
            "unauthorized_target_database",
            "authorized fixture database name must match a disposable prefix",
        )
    if not isinstance(dsn, str) or not dsn.strip():
        raise DisposableTargetError("invalid_target_dsn", "target DSN is empty")

    from urllib.parse import parse_qsl, urlsplit
    from psycopg.conninfo import conninfo_to_dict
    from sqlalchemy.engine import make_url

    sqlalchemy_dsn = dsn.strip()
    if sqlalchemy_dsn.startswith("postgresql://"):
        sqlalchemy_dsn = "postgresql+psycopg://" + sqlalchemy_dsn[len("postgresql://") :]
    elif not sqlalchemy_dsn.startswith("postgresql+psycopg://"):
        raise DisposableTargetError(
            "invalid_target_dsn", "target DSN must use postgresql:// or postgresql+psycopg://"
        )

    libpq_dsn = normalise_dsn(sqlalchemy_dsn)
    try:
        url = make_url(sqlalchemy_dsn)
        info = conninfo_to_dict(libpq_dsn)
        query_pairs = parse_qsl(urlsplit(libpq_dsn).query, keep_blank_values=True)
    except Exception as exc:  # noqa: BLE001
        raise DisposableTargetError("invalid_target_dsn", "target DSN could not be parsed") from exc

    # Refuse indirect service-file redirection (in DSN or ambient env) before opening any connection.
    query_keys_lower = {k.lower() for k, _ in query_pairs}
    if (
        query_keys_lower & {"service", "servicefile"}
        or any(info.get(k) for k in ("service", "servicefile"))
        or any(os.environ.get(k) for k in ("PGSERVICE", "PGSERVICEFILE"))
    ):
        raise DisposableTargetError(
            "invalid_target_dsn",
            "service/servicefile redirection is not permitted for disposable loopback targets",
        )

    # Collect every host / hostaddr representation across URL, query params, and libpq resolution.
    hosts: list[str] = []
    explicit_hostaddrs: list[str] = []
    if url.host:
        hosts.extend(part.strip() for part in str(url.host).split(","))
    for qk, qv in query_pairs:
        key_l = qk.lower()
        if key_l in ("host", "hostaddr"):
            if not qv.strip():
                raise DisposableTargetError(
                    "non_loopback_target",
                    "empty host or hostaddr query parameter is not permitted",
                )
            parts = [part.strip() for part in qv.split(",")]
            hosts.extend(parts)
            if key_l == "hostaddr":
                explicit_hostaddrs.extend(parts)
    for key in ("host", "hostaddr"):
        raw = info.get(key)
        if raw is not None:
            parts = [part.strip() for part in str(raw).split(",")]
            hosts.extend(parts)
            if key == "hostaddr":
                explicit_hostaddrs.extend(parts)
    if not hosts or any(not _is_loopback_host(h) for h in hosts):
        raise DisposableTargetError(
            "non_loopback_target",
            "disposable O9 probe refuses any non-loopback or unspecified host",
        )
    if any(_parse_loopback_ip(addr) is None for addr in explicit_hostaddrs):
        raise DisposableTargetError(
            "non_loopback_target",
            "hostaddr parameter must be an explicit loopback IP address",
        )

    # Ensure ambient PGHOSTADDR cannot redirect the fixture connection (libpq honors
    # PGHOSTADDR over a DSN host= whenever hostaddr= is absent from the DSN).
    ambient_hostaddr = os.environ.get("PGHOSTADDR")
    if ambient_hostaddr is not None and ambient_hostaddr != "":
        ambient_parts = [part.strip() for part in ambient_hostaddr.split(",")]
        ambient_ips = [_parse_loopback_ip(part) for part in ambient_parts]
        if not ambient_ips or any(ip is None for ip in ambient_ips):
            raise DisposableTargetError(
                "non_loopback_target",
                "ambient PGHOSTADDR must not redirect to a non-loopback or invalid address",
            )
        explicit_ips = {ip for ip in (_parse_loopback_ip(h) for h in hosts) if ip is not None}
        if explicit_ips and any(ip not in explicit_ips for ip in ambient_ips):
            raise DisposableTargetError(
                "non_loopback_target",
                "ambient PGHOSTADDR conflicts with explicit DSN loopback IP",
            )

    # Collect every database-name representation across URL path, query params, and libpq resolution.
    # Reject any conflicting representation (e.g. /o9_path_db?dbname=o9_query_db) before connecting.
    db_candidates: list[str] = []
    if url.database is not None and str(url.database) != "":
        db_candidates.append(str(url.database))
    for qk, qv in query_pairs:
        if qk.lower() == "dbname":
            if not qv.strip():
                raise DisposableTargetError(
                    "unauthorized_target_database",
                    "empty dbname query parameter is not permitted",
                )
            db_candidates.append(qv.strip())
    effective_dbname = info.get("dbname")
    if effective_dbname is not None and str(effective_dbname) != "":
        db_candidates.append(str(effective_dbname))

    if not db_candidates or len(set(db_candidates)) != 1:
        raise DisposableTargetError(
            "unauthorized_target_database",
            "conflicting or missing database names across URL path and connection parameters",
        )
    resolved_db = db_candidates[0]
    if resolved_db != authorized_fixture_db:
        raise DisposableTargetError(
            "unauthorized_target_database",
            "effective DSN database name does not match the explicitly authorized disposable fixture database",
        )
    if not DISPOSABLE_DB_NAME_PATTERN.fullmatch(resolved_db):
        raise DisposableTargetError(
            "unauthorized_target_database",
            "effective DSN database name is not a disposable fixture database",
        )
    return sqlalchemy_dsn, libpq_dsn


def verify_connected_disposable_loopback(conn: Any, *, authorized_fixture_db: str) -> None:
    """Verify server/client loopback addresses and database name BEFORE the first write."""
    from sqlalchemy import text as sa_text

    row = conn.execute(
        sa_text(
            "SELECT current_database() AS db_name, "
            "       host(inet_server_addr()) AS server_addr, "
            "       host(inet_client_addr()) AS client_addr"
        )
    ).mappings().fetchone()
    if row is None or str(row["db_name"]) != authorized_fixture_db:
        raise DisposableTargetError(
            "unauthorized_target_database",
            "connected database does not match authorized disposable fixture database",
        )
    server_addr = row["server_addr"]
    client_addr = row["client_addr"]
    if not _is_loopback_host(server_addr) or not _is_loopback_host(client_addr):
        raise DisposableTargetError(
            "non_loopback_target",
            "connected PostgreSQL server or client peer is not a loopback address",
        )


class ProbeRedactor:
    """Per-run salted HMAC fingerprinter and raw-secret leakage guard.

    The 32-byte random salt stays strictly in memory and is never serialized.
    Every raw identifier or credential observed during a run is registered so
    serialized JSON and Markdown outputs fail closed if any raw value appears.
    """

    def __init__(self, *, salt: bytes | None = None) -> None:
        self._salt = secrets.token_bytes(32) if salt is None else bytes(salt)
        if len(self._salt) < 16:
            raise ValueError("redactor salt must be at least 16 bytes")
        self._forbidden: set[str] = set()

    def register_secret(self, value: Any) -> None:
        if value is None:
            return
        text = str(value).strip()
        if len(text) >= 6:
            self._forbidden.add(text)

    def fingerprint(self, domain: str, value: Any) -> str | None:
        if value is None:
            return None
        raw = str(value)
        if not raw:
            raise ValueError(f"empty value cannot be fingerprinted for domain {domain!r}")
        self.register_secret(raw)
        message = f"{domain}\x1f{raw}".encode("utf-8")
        return hmac.digest(self._salt, message, "sha256").hex()

    def assert_redacted(self, rendered: str) -> None:
        assert_no_secrets(rendered)
        if self._salt.hex() in rendered:
            raise ValueError("receipt leaked redactor salt")
        for secret in self._forbidden:
            if secret in rendered:
                raise ValueError("receipt leaked a raw identifier, traceId, or credential")


@dataclass(frozen=True)
class ExpectedDenial:
    """Expected denial contract pinned by the synthetic probe before sending."""

    case_id: str
    http_status: int
    reason_code: str
    actor_type: str
    tenant_id: Any | None
    actor_id: str | None
    target_type: str | None
    target_id: str | None
    action: str

    def __post_init__(self) -> None:
        if not LABEL_PATTERN.fullmatch(self.case_id):
            raise ValueError(f"invalid case_id: {self.case_id!r}")
        if self.http_status not in ALLOWED_HTTP_STATUSES:
            raise ValueError(
                f"expected denial http_status must be 401 or 403, got {self.http_status!r}"
            )
        if self.reason_code not in KNOWN_DENIAL_ERROR_CODES:
            raise ValueError(
                f"expected denial reason_code must be a known canonical AUTH/SEC code, got {self.reason_code!r}"
            )
        if self.actor_type not in ALLOWED_ACTOR_TYPES:
            raise ValueError(f"unsupported actor_type: {self.actor_type!r}")
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("action must be non-empty")
        if (self.target_type is None) != (self.target_id is None):
            raise ValueError("target_type and target_id must both be None or both set")
        if self.target_type is not None and self.target_type not in ALLOWED_TARGET_TYPES:
            raise ValueError(f"unsupported target_type: {self.target_type!r}")


def _extract_traceparent_trace_id(header_value: str | None) -> str | None:
    if not header_value:
        return None
    match = TRACEPARENT_PATTERN.fullmatch(header_value.strip())
    if not match:
        return None
    trace_id = match.group(1)
    if trace_id == "0" * 32:
        return None
    return trace_id


def _action_is_bounded_and_clean(action: str, raw_forbidden: Iterable[str]) -> bool:
    if not isinstance(action, str) or not action or len(action) > MAX_ACTION_LENGTH:
        return False
    if action == REDACTED_INVALID_ACTION:
        return False
    if RAW_ID_IN_ACTION_PATTERN.search(action):
        return False
    for raw in raw_forbidden:
        if raw and len(raw) >= 6 and raw in action:
            return False
    return True


def _classify_captured_code(raw_code: Any) -> str:
    """Collapse any response ``code`` outside the closed canonical set into a safe category."""
    if not isinstance(raw_code, str) or not raw_code.strip():
        return MISSING_OR_INVALID_CODE
    if raw_code in KNOWN_CANONICAL_ERROR_CODES:
        return raw_code
    return UNEXPECTED_NON_CANONICAL_CODE


def _detail_is_empty(detail: Any) -> bool:
    if detail is None:
        return True
    if isinstance(detail, Mapping):
        return len(detail) == 0
    if isinstance(detail, str):
        stripped = detail.strip()
        if stripped in ("", "{}"):
            return True
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return False
        return isinstance(parsed, dict) and len(parsed) == 0
    return False


def capture_denial_response(
    response: Any,
    *,
    expected: ExpectedDenial,
    observed_at: dt.datetime,
    redactor: ProbeRedactor,
    raw_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Capture an actual HTTP denial response and redact all sensitive identifiers."""
    for secret in raw_secrets:
        redactor.register_secret(secret)

    req = getattr(response, "request", None)
    req_headers = getattr(req, "headers", None) or {}
    for hdr_name in ("authorization", "Authorization", "idempotency-key", "Idempotency-Key"):
        hdr_val = req_headers.get(hdr_name)
        if hdr_val:
            redactor.register_secret(hdr_val)
            if isinstance(hdr_val, str) and hdr_val.lower().startswith("bearer "):
                redactor.register_secret(hdr_val[7:].strip())

    try:
        body = response.json()
    except Exception:  # noqa: BLE001
        body = None

    raw_trace = body.get("traceId") if isinstance(body, Mapping) else None
    raw_code = body.get("code") if isinstance(body, Mapping) else None
    traceparent_header = response.headers.get("traceparent") if hasattr(response, "headers") else None
    header_trace = _extract_traceparent_trace_id(traceparent_header)

    if isinstance(raw_trace, str) and raw_trace:
        redactor.register_secret(raw_trace)
    if header_trace:
        redactor.register_secret(header_trace)

    # Collapse any unknown/private response code into a bounded category BEFORE
    # it can enter the captured record. Because raw_code is discarded here and
    # never persisted, do not register arbitrary response text in redactor
    # (otherwise common words like "denial" would false-match fixed schema text
    # and block publishing genuine MEASURED_FAIL receipts).
    captured_code = _classify_captured_code(raw_code)

    trace_valid = isinstance(raw_trace, str) and is_trace_id(raw_trace) and raw_trace != "0" * 32
    traceparent_matched = bool(trace_valid and header_trace == raw_trace)
    captured_status = int(response.status_code)
    status_matched = captured_status == expected.http_status
    code_matched = captured_code == expected.reason_code

    raw_ids = [
        str(x)
        for x in (expected.tenant_id, expected.actor_id, expected.target_id, *raw_secrets)
        if x is not None
    ]
    action_clean = _action_is_bounded_and_clean(expected.action, raw_ids)
    safe_expected_action = expected.action if action_clean else REDACTED_INVALID_ACTION

    trace_fp = redactor.fingerprint("trace", raw_trace) if trace_valid else None
    tenant_fp = redactor.fingerprint("tenant", expected.tenant_id)
    actor_fp = redactor.fingerprint("actor", expected.actor_id)
    target_fp = redactor.fingerprint("target", expected.target_id)

    return {
        "caseId": expected.case_id,
        "observedAt": iso_precise(observed_at),
        "traceFingerprint": trace_fp,
        "expectedHttpStatus": expected.http_status,
        "capturedHttpStatus": captured_status,
        "expectedReasonCode": expected.reason_code,
        "capturedReasonCode": captured_code,
        "expectedActorType": expected.actor_type,
        "expectedTenantFingerprint": tenant_fp,
        "expectedActorFingerprint": actor_fp,
        "expectedTargetType": expected.target_type,
        "expectedTargetFingerprint": target_fp,
        "expectedAction": safe_expected_action,
        "traceIdValid": trace_valid,
        "traceparentMatched": traceparent_matched,
        "statusMatched": status_matched,
        "codeMatched": code_matched,
        "actionBoundedAndClean": action_clean,
    }


def redact_audit_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    redactor: ProbeRedactor,
    raw_forbidden: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Redact raw ``public.audit_events`` rows into salted fingerprints and safe fields."""
    forbidden = list(raw_forbidden)
    redacted: list[dict[str, Any]] = []
    for row in rows:
        event_id = row.get("event_id")
        if event_id is not None:
            redactor.register_secret(event_id)
        trace_id = row.get("trace_id")
        tenant_id = row.get("tenant_id")
        actor_id = row.get("actor_id")
        target_id = row.get("target_id")
        action = str(row.get("action") or "")
        row_forbidden = [
            *forbidden,
            *[str(v) for v in (tenant_id, actor_id, target_id) if v is not None],
        ]
        occurred = row.get("occurred_at")
        occurred_iso = iso_precise(occurred) if isinstance(occurred, dt.datetime) else str(occurred or "")
        redacted.append(
            {
                "occurredAt": occurred_iso,
                "outcome": str(row.get("outcome") or ""),
                "traceFingerprint": redactor.fingerprint("trace", trace_id) if trace_id else None,
                "tenantFingerprint": redactor.fingerprint("tenant", tenant_id),
                "actorType": str(row.get("actor_type") or ""),
                "actorFingerprint": redactor.fingerprint("actor", actor_id),
                "targetType": row.get("target_type"),
                "targetFingerprint": redactor.fingerprint("target", target_id),
                "reasonCode": row.get("reason_code"),
                "action": action,
                "actionBoundedAndClean": _action_is_bounded_and_clean(action, row_forbidden),
                "detailEmpty": _detail_is_empty(row.get("detail")),
            }
        )
    return redacted


def read_audit_snapshot(
    conn: Any,
    *,
    redactor: ProbeRedactor,
    app_role: str = APP_ROLE_DEFAULT,
    raw_forbidden: Iterable[str] = (),
    wall_clock: Callable[[], dt.datetime] | None = None,
) -> dict[str, Any]:
    """Read complete ``public.audit_events`` snapshot with strict reader-boundary checks.

    Refuses any login that is a member of ``app_role`` (``inv_app``) via
    recursive ``pg_auth_members`` lookup and switches ``row_security = off`` in
    a ``REPEATABLE READ, READ ONLY`` transaction so an incomplete RLS-filtered
    view fails closed instead of silently omitting rows.
    """
    now_fn = wall_clock or (lambda: dt.datetime.now(dt.timezone.utc))
    started_at = now_fn()
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '300s'")
    conn.execute("SET LOCAL TimeZone = 'UTC'")
    role_row = conn.execute(
        """
        WITH RECURSIVE memberships(roleid) AS (
            SELECT m.roleid
              FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
             WHERE r.rolname = current_user
            UNION
            SELECT m.roleid FROM pg_auth_members m JOIN memberships ms ON m.member = ms.roleid
        )
        SELECT r.rolsuper AS is_superuser,
               r.rolbypassrls AS bypass_rls,
               (current_user = %(app_role)s OR EXISTS (
                    SELECT 1 FROM memberships JOIN pg_roles g ON g.oid = memberships.roleid
                     WHERE g.rolname = %(app_role)s)) AS app_role_member
          FROM pg_roles r
         WHERE r.rolname = current_user
        """,
        {"app_role": app_role},
    ).fetchone()
    if role_row is None:
        raise RuntimeError("could not resolve current_user in pg_roles")
    if bool(role_row["app_role_member"]):
        raise PermissionError(f"audit reader must not be a member of {app_role!r}")

    conn.execute("SET LOCAL row_security = off")
    identity = _database_identity(conn)
    raw_rows = list(conn.execute(AUDIT_READ_SQL).fetchall())
    # Database clock, same connection and transaction, after every audit row
    # was fetched: an upper bound for the read that a later snapshot of this
    # database can be ordered against.  The host clock above cannot do that.
    upper_bound = conn.execute("SELECT clock_timestamp() AS value").fetchone()["value"]
    redacted_rows = redact_audit_rows(raw_rows, redactor=redactor, raw_forbidden=raw_forbidden)
    finished_at = now_fn()
    if finished_at < started_at:
        finished_at = started_at
    conn.rollback()

    return {
        "database": identity,
        "reader": {
            "isSuperuser": bool(role_row["is_superuser"]),
            "bypassRls": bool(role_row["bypass_rls"]),
            "appRoleMember": False,
        },
        "auditSnapshotWindow": {
            "startedAt": iso_precise(started_at),
            "finishedAt": iso_precise(finished_at),
        },
        "auditQueryScope": AUDIT_QUERY_SCOPE,
        DATABASE_UPPER_BOUND_KEY: iso_precise(upper_bound),
        "auditRows": redacted_rows,
    }


def _identity_mismatches(probe: Mapping[str, Any], audit_row: Mapping[str, Any]) -> list[str]:
    mismatches: list[str] = []
    if audit_row["tenantFingerprint"] != probe["expectedTenantFingerprint"]:
        mismatches.append("tenant")
    if audit_row["actorType"] != probe["expectedActorType"]:
        mismatches.append("actorType")
    if audit_row["actorFingerprint"] != probe["expectedActorFingerprint"]:
        mismatches.append("actor")
    if audit_row["targetType"] != probe["expectedTargetType"]:
        mismatches.append("targetType")
    if audit_row["targetFingerprint"] != probe["expectedTargetFingerprint"]:
        mismatches.append("target")
    if audit_row["reasonCode"] != probe["expectedReasonCode"]:
        mismatches.append("reasonCode")
    if audit_row["action"] != probe["expectedAction"] or not audit_row["actionBoundedAndClean"]:
        mismatches.append("action")
    if not audit_row["detailEmpty"]:
        mismatches.append("detailNotEmpty")
    return mismatches


def _compose_o9_outcome(
    *,
    metrics: dict[str, Any],
    cases: list[dict[str, Any]],
) -> dict[str, Any]:
    if metrics["capturedProbeCount"] == 0:
        return {
            "status": "NOT_OBSERVED",
            "reason": NO_PROBES_REASON,
            "recordOnly": True,
            "probeMatchPassed": False,
            "metrics": metrics,
            "cases": cases,
        }

    problems: list[str] = []
    if metrics["invalidProbeTraceCount"]:
        problems.append(
            f"{metrics['invalidProbeTraceCount']} captured probe responses had invalid or mismatched traceparent/traceId"
        )
    if metrics["duplicateProbeTraceCount"]:
        problems.append(
            f"{metrics['duplicateProbeTraceCount']} captured probe responses reused a duplicate traceId"
        )
    if metrics["unexpectedProbeResponseCount"]:
        problems.append(
            f"{metrics['unexpectedProbeResponseCount']} captured probe responses had unexpected HTTP status or error code"
        )
    if metrics["actionViolationCount"]:
        problems.append(
            f"{metrics['actionViolationCount']} probe cases violated bounded identifier-free action rules"
        )
    if metrics["omittedProbeCount"]:
        problems.append(
            f"{metrics['omittedProbeCount']} captured denial traces had no matching deny audit row"
        )
    if metrics["duplicateAuditTraceCount"]:
        problems.append(
            f"{metrics['duplicateAuditTraceCount']} captured denial traces matched multiple deny audit rows"
        )
    if metrics["identityMismatchCount"]:
        problems.append(
            f"{metrics['identityMismatchCount']} matched denial audit rows failed expected identity verification"
        )
    if metrics["detailRedactionViolationCount"]:
        problems.append(
            f"{metrics['detailRedactionViolationCount']} matched denial audit rows contained non-empty detail"
        )
    if metrics["equalCountSubstitutionDetected"]:
        problems.append(
            "equal-count substitution detected: unrelated deny rows equalled or exceeded probe count while probe traces were omitted"
        )

    if problems:
        return {
            "status": "MEASURED_FAIL",
            "reason": "; ".join(problems),
            "recordOnly": True,
            "probeMatchPassed": False,
            "metrics": metrics,
            "cases": cases,
        }

    return {
        "status": "RECORDED_ONLY",
        "reason": RECORDED_REASON,
        "recordOnly": True,
        "probeMatchPassed": True,
        "metrics": metrics,
        "cases": cases,
    }


def reconcile_denial_probes(
    captures: Sequence[Mapping[str, Any]],
    audit_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Match captured probe denial responses 1:1 to redacted ``audit_events`` rows.

    Independent of SQL ordering. Recomputes status/code/trace consistency from
    the captured fields and handles duplicates, omissions, equal-count
    substitutions, same-trace identity tampering, and unrelated deny/non-deny
    traffic.
    """
    seen_case_ids: set[str] = set()
    probe_trace_counts: dict[str, int] = defaultdict(int)
    for cap in captures:
        cid = cap["caseId"]
        if cid in seen_case_ids:
            raise ValueError(f"duplicate caseId in probe captures: {cid!r}")
        seen_case_ids.add(cid)
        tfp = cap.get("traceFingerprint")
        if bool(cap.get("traceIdValid")) and tfp is not None:
            probe_trace_counts[tfp] += 1

    valid_probe_traces = set(probe_trace_counts.keys())

    deny_rows = [row for row in audit_rows if row.get("outcome") == "deny"]
    non_deny_rows = [row for row in audit_rows if row.get("outcome") != "deny"]

    deny_by_trace: dict[str | None, list[Mapping[str, Any]]] = defaultdict(list)
    for row in deny_rows:
        deny_by_trace[row.get("traceFingerprint")].append(row)

    non_deny_by_trace: dict[str | None, list[Mapping[str, Any]]] = defaultdict(list)
    for row in non_deny_rows:
        non_deny_by_trace[row.get("traceFingerprint")].append(row)

    unrelated_deny_count = sum(
        len(rows) for tfp, rows in deny_by_trace.items() if tfp is None or tfp not in valid_probe_traces
    )
    non_deny_on_probe_trace_count = sum(
        len(rows) for tfp, rows in non_deny_by_trace.items() if tfp is not None and tfp in valid_probe_traces
    )
    unrelated_non_deny_count = len(non_deny_rows) - non_deny_on_probe_trace_count

    duplicate_probe_trace_count = 0
    invalid_probe_trace_count = 0
    unexpected_probe_response_count = 0
    action_violation_count = 0
    matched_probe_count = 0
    omitted_probe_count = 0
    duplicate_audit_trace_count = 0
    excess_audit_rows = 0
    identity_mismatch_count = 0
    detail_redaction_violation_count = 0

    case_records: list[dict[str, Any]] = []
    counted_dup_audit_traces: set[str] = set()

    for cap in captures:
        tfp = cap.get("traceFingerprint")
        trace_valid = bool(cap["traceIdValid"]) and tfp is not None
        traceparent_matched = bool(cap["traceparentMatched"]) and trace_valid
        captured_code = _classify_captured_code(cap.get("capturedReasonCode"))
        status_matched = int(cap["capturedHttpStatus"]) == int(cap["expectedHttpStatus"])
        code_matched = captured_code == cap["expectedReasonCode"]
        action_clean = bool(cap["actionBoundedAndClean"]) and _action_is_bounded_and_clean(
            str(cap["expectedAction"]), ()
        )
        safe_action = str(cap["expectedAction"]) if action_clean else REDACTED_INVALID_ACTION

        is_dup_probe = bool(trace_valid and probe_trace_counts[tfp] > 1)
        if is_dup_probe:
            duplicate_probe_trace_count += 1
        if not trace_valid or not traceparent_matched:
            invalid_probe_trace_count += 1
        if not status_matched or not code_matched:
            unexpected_probe_response_count += 1
        if not action_clean:
            action_violation_count += 1

        matching_denies = deny_by_trace.get(tfp, []) if trace_valid else []
        matching_non_denies = non_deny_by_trace.get(tfp, []) if trace_valid else []

        mismatch_fields: list[str] = []
        probe_integrity_ok = (
            trace_valid
            and traceparent_matched
            and status_matched
            and code_matched
            and action_clean
            and not is_dup_probe
        )

        if not probe_integrity_ok:
            case_status = "PROBE_INTEGRITY_ERROR"
            if len(matching_denies) == 0 and trace_valid:
                omitted_probe_count += 1
            elif len(matching_denies) > 1 and trace_valid and tfp not in counted_dup_audit_traces:
                counted_dup_audit_traces.add(tfp)
                duplicate_audit_trace_count += 1
                excess_audit_rows += len(matching_denies) - 1
        elif len(matching_denies) == 0:
            case_status = "OMITTED"
            omitted_probe_count += 1
        elif len(matching_denies) > 1:
            case_status = "DUPLICATE_AUDIT_TRACE"
            if tfp not in counted_dup_audit_traces:
                counted_dup_audit_traces.add(tfp)
                duplicate_audit_trace_count += 1
                excess_audit_rows += len(matching_denies) - 1
            union_mismatches: set[str] = set()
            for row in matching_denies:
                union_mismatches.update(_identity_mismatches(cap, row))
            mismatch_fields = sorted(union_mismatches)
            if "detailNotEmpty" in union_mismatches:
                detail_redaction_violation_count += 1
            if union_mismatches - {"detailNotEmpty"}:
                identity_mismatch_count += 1
        else:
            mismatch_fields = _identity_mismatches(cap, matching_denies[0])
            if mismatch_fields:
                case_status = "IDENTITY_MISMATCH"
                if "detailNotEmpty" in mismatch_fields:
                    detail_redaction_violation_count += 1
                if set(mismatch_fields) - {"detailNotEmpty"}:
                    identity_mismatch_count += 1
            else:
                case_status = "MATCHED"
                matched_probe_count += 1

        case_records.append(
            {
                "caseId": cap["caseId"],
                "observedAt": cap["observedAt"],
                "traceFingerprint": tfp if trace_valid else None,
                "expectedHttpStatus": int(cap["expectedHttpStatus"]),
                "capturedHttpStatus": int(cap["capturedHttpStatus"]),
                "expectedReasonCode": cap["expectedReasonCode"],
                "capturedReasonCode": captured_code,
                "expectedActorType": cap["expectedActorType"],
                "expectedTenantPresent": cap["expectedTenantFingerprint"] is not None,
                "expectedActorPresent": cap["expectedActorFingerprint"] is not None,
                "expectedTargetType": cap["expectedTargetType"],
                "expectedTargetPresent": cap["expectedTargetFingerprint"] is not None,
                "expectedAction": safe_action,
                "traceIdValid": trace_valid,
                "traceparentMatched": traceparent_matched,
                "statusMatched": status_matched,
                "codeMatched": code_matched,
                "actionBoundedAndClean": action_clean,
                "duplicateProbeTrace": is_dup_probe,
                "matchingDenyRowCount": len(matching_denies),
                "nonDenyRowsOnTrace": len(matching_non_denies),
                "mismatchFields": sorted(mismatch_fields),
                "status": case_status,
            }
        )

    equal_count_substitution = bool(
        len(captures) > 0
        and len(deny_rows) >= len(captures)
        and omitted_probe_count > 0
        and unrelated_deny_count > 0
    )

    metrics = {
        "capturedProbeCount": len(captures),
        "distinctProbeTraceCount": len(valid_probe_traces),
        "duplicateProbeTraceCount": duplicate_probe_trace_count,
        "invalidProbeTraceCount": invalid_probe_trace_count,
        "unexpectedProbeResponseCount": unexpected_probe_response_count,
        "actionViolationCount": action_violation_count,
        "auditDenyRowCount": len(deny_rows),
        "auditNonDenyRowCount": len(non_deny_rows),
        "matchedProbeCount": matched_probe_count,
        "omittedProbeCount": omitted_probe_count,
        "duplicateAuditTraceCount": duplicate_audit_trace_count,
        "excessAuditRowsForProbeTraces": excess_audit_rows,
        "identityMismatchCount": identity_mismatch_count,
        "detailRedactionViolationCount": detail_redaction_violation_count,
        "nonDenyRowsOnProbeTraceCount": non_deny_on_probe_trace_count,
        "unrelatedDenialAuditCount": unrelated_deny_count,
        "unrelatedNonDenyAuditCount": unrelated_non_deny_count,
        "equalCountSubstitutionDetected": equal_count_substitution,
    }
    return _compose_o9_outcome(metrics=metrics, cases=case_records)


def _binding_payload(receipt: Mapping[str, Any]) -> dict[str, Any]:
    source = receipt["source"]
    o9 = receipt["observations"]["O9"]
    payload = {
        "codeSha": receipt["codeSha"],
        "collectorSha256": receipt["provenance"]["collectorSha256"],
        "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
        "snapshotSha256": source["database"]["snapshotSha256"],
        "targetClass": source["targetClass"],
        "auditQueryScope": source["auditQueryScope"],
        "sourceStartedAt": source["sourceStartedAt"],
        "sourceFinishedAt": source["sourceFinishedAt"],
        "probeWindow": source["probeWindow"],
        "auditSnapshotWindow": source["auditSnapshotWindow"],
        "reader": source["reader"],
        "cases": o9["cases"],
        "auditDenyRowCount": o9["metrics"]["auditDenyRowCount"],
        "auditNonDenyRowCount": o9["metrics"]["auditNonDenyRowCount"],
        "unrelatedDenialAuditCount": o9["metrics"]["unrelatedDenialAuditCount"],
        "unrelatedNonDenyAuditCount": o9["metrics"]["unrelatedNonDenyAuditCount"],
    }
    # Schema 1 receipts never had the key; their binding stays byte-identical.
    if DATABASE_UPPER_BOUND_KEY in source:
        payload[DATABASE_UPPER_BOUND_KEY] = source[DATABASE_UPPER_BOUND_KEY]
    return payload


def _derive_probe_window(
    captures: Sequence[Mapping[str, Any]],
    explicit_window: Mapping[str, str] | None,
) -> dict[str, str] | None:
    if not captures:
        if explicit_window is not None:
            raise ValueError("probeWindow must be null when no probe captures exist")
        return None
    if explicit_window is not None:
        return {
            "startedAt": str(explicit_window["startedAt"]),
            "finishedAt": str(explicit_window["finishedAt"]),
        }
    parsed = [parse_timestamp(str(c["observedAt"])) for c in captures]
    if any(ts is None for ts in parsed):
        raise ValueError("every capture must carry a timezone-aware observedAt")
    return {
        "startedAt": iso_precise(min(parsed)),  # type: ignore[type-var]
        "finishedAt": iso_precise(max(parsed)),  # type: ignore[type-var]
    }


def build_receipt(
    *,
    captures: Sequence[Mapping[str, Any]],
    snapshot: Mapping[str, Any],
    provenance: Mapping[str, Any],
    dsn_environment: str,
    probe_window: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Assemble and validate a closed-schema standalone O9/T6 receipt."""
    o9 = reconcile_denial_probes(captures, snapshot["auditRows"])
    observations = {"O9": o9}
    verdict = overall_verdict(observations, REQUIRED_OBSERVATIONS)

    audit_window = deepcopy(snapshot["auditSnapshotWindow"])
    resolved_probe_window = _derive_probe_window(captures, probe_window)
    source_started_at = (
        resolved_probe_window["startedAt"]
        if resolved_probe_window is not None
        else audit_window["startedAt"]
    )
    source_finished_at = audit_window["finishedAt"]
    upper_bound = snapshot.get(DATABASE_UPPER_BOUND_KEY)
    if upper_bound is None:
        raise ValueError(
            "snapshot lacks the database-clock upper bound of its audit read; "
            "use read_audit_snapshot"
        )

    receipt: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "taskIds": ["S08-DB"],
        "criteria": dict(CRITERIA),
        "acceptanceClaim": verdict == "PASS",
        "verdict": verdict,
        "doneEvidence": False,
        "codeSha": provenance.get("commit_sha"),
        "provenance": {
            "branch": provenance.get("branch"),
            "workingTreeClean": provenance.get("working_tree_clean_status"),
            "contentClean": provenance.get("content_clean_diff"),
            "executor": provenance.get("executor"),
            "collectorSha256": collector_sha256(__file__),
        },
        "source": {
            "kind": SOURCE_KIND,
            "targetClass": TARGET_CLASS,
            "dsnEnvironment": dsn_environment,
            "auditQueryScope": snapshot.get("auditQueryScope", AUDIT_QUERY_SCOPE),
            "sourceStartedAt": source_started_at,
            "sourceFinishedAt": source_finished_at,
            "probeWindow": resolved_probe_window,
            "auditSnapshotWindow": audit_window,
            DATABASE_UPPER_BOUND_KEY: upper_bound,
            "database": deepcopy(snapshot["database"]),
            "reader": deepcopy(snapshot["reader"]),
            "inputBindingSha256": "",
        },
        "observations": observations,
    }
    receipt["source"]["inputBindingSha256"] = input_binding_sha256(_binding_payload(receipt))
    validate_receipt(receipt)
    return receipt


def _require_keys(obj: Any, expected: frozenset[str], label: str) -> Mapping[str, Any]:
    if not isinstance(obj, Mapping):
        raise ValueError(f"{label} must be a JSON object")
    actual = set(obj.keys())
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise ValueError(f"{label} key mismatch: missing={missing} extra={extra}")
    return obj


def _require_nonneg_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def _require_window(obj: Any, label: str) -> tuple[dt.datetime, dt.datetime]:
    win = _require_keys(obj, _WINDOW_KEYS, label)
    started = parse_timestamp(win["startedAt"])
    finished = parse_timestamp(win["finishedAt"])
    if started is None or finished is None or started > finished:
        raise ValueError(f"{label} timestamps are invalid or reversed")
    return started, finished


def _validate_database_metadata(db: Any) -> None:
    checked = _require_keys(db, _DATABASE_KEYS, "source.database")
    for sha_key in ("databaseIdentitySha256", "databaseNameSha256", "snapshotSha256"):
        if not SHA256_PATTERN.fullmatch(str(checked[sha_key] or "")):
            raise ValueError(f"source.database.{sha_key} must be 64-hex SHA-256")
    if checked["systemIdentifierObserved"] is not True:
        raise ValueError("source.database.systemIdentifierObserved must be True")
    if not isinstance(checked["databaseOid"], str) or not DIGITS_PATTERN.fullmatch(checked["databaseOid"]):
        raise ValueError("source.database.databaseOid must be a numeric OID string")
    if not isinstance(checked["serverVersionNum"], str) or not SERVER_VERSION_NUM_PATTERN.fullmatch(
        checked["serverVersionNum"]
    ):
        raise ValueError("source.database.serverVersionNum must be a numeric version string")
    if not isinstance(checked["migrationHead"], str) or not LABEL_PATTERN.fullmatch(
        checked["migrationHead"]
    ):
        raise ValueError("source.database.migrationHead is invalid")
    if checked["transactionIsolation"] != "repeatable read":
        raise ValueError("source.database.transactionIsolation must be 'repeatable read'")
    if checked["transactionReadOnly"] != "on":
        raise ValueError("source.database.transactionReadOnly must be 'on'")
    if parse_timestamp(checked["observedAt"]) is None:
        raise ValueError("source.database.observedAt must be a timezone-aware ISO timestamp")


def validate_receipt(receipt: Mapping[str, Any]) -> None:
    """Fail-closed closed-schema validator recomputing all flags, counts, windows, and binding."""
    _require_keys(receipt, _TOP_LEVEL_KEYS, "receipt")
    if receipt["taskIds"] != ["S08-DB"]:
        raise ValueError("taskIds must be ['S08-DB']")
    if receipt["doneEvidence"] is not False:
        raise ValueError("standalone disposable O9 receipt cannot claim doneEvidence=True")
    _require_keys(receipt["criteria"], _CRITERIA_KEYS, "criteria")
    version = receipt["schemaVersion"]
    if version not in SCHEMA_VERSIONS:
        raise ValueError(f"schemaVersion must be one of {', '.join(SCHEMA_VERSIONS)}")

    validate_common(
        dict(receipt),
        schema_version=version,
        criteria=CRITERIA,
        required=REQUIRED_OBSERVATIONS,
    )
    if receipt["acceptanceClaim"] is not False or receipt["verdict"] == "PASS":
        raise ValueError("standalone disposable O9 receipt cannot claim operational PASS")

    prov = _require_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
    branch = prov["branch"]
    detached_label = f"(detached@{str(receipt['codeSha'])[:12]})"
    if branch is not None and branch != detached_label and (
        not isinstance(branch, str) or not BRANCH_PATTERN.fullmatch(branch)
    ):
        raise ValueError("provenance.branch is invalid")
    if not isinstance(prov["executor"], str) or not LABEL_PATTERN.fullmatch(prov["executor"]):
        raise ValueError("provenance.executor is invalid")
    if not SHA256_PATTERN.fullmatch(str(prov["collectorSha256"] or "")):
        raise ValueError("collectorSha256 must be a 64-hex SHA-256")

    source = _require_keys(
        receipt["source"],
        _SOURCE_KEYS if version == LEGACY_SCHEMA_VERSION else _SOURCE_KEYS_V2,
        "source",
    )
    if source["kind"] != SOURCE_KIND:
        raise ValueError("unexpected source.kind")
    if source["targetClass"] != TARGET_CLASS:
        raise ValueError("only disposable_fixture targetClass is supported by this standalone tool")
    if source["auditQueryScope"] != AUDIT_QUERY_SCOPE:
        raise ValueError("unexpected source.auditQueryScope")
    if not LABEL_PATTERN.fullmatch(str(source["dsnEnvironment"] or "")):
        raise ValueError("invalid source.dsnEnvironment")
    _validate_database_metadata(source["database"])
    if version == SCHEMA_VERSION:
        upper_raw = source[DATABASE_UPPER_BOUND_KEY]
        if type(upper_raw) is not str or not MICROSECOND_UTC_PATTERN.fullmatch(upper_raw):
            raise ValueError(
                f"source.{DATABASE_UPPER_BOUND_KEY} must be a UTC timestamp with six "
                "fractional digits"
            )
        upper = dt.datetime.fromisoformat(upper_raw[:-1] + "+00:00")
        # observedAt is the same clock, sampled inside the read and truncated
        # down to a second, so it can never be later than the upper bound.
        if parse_timestamp(source["database"]["observedAt"]) > upper:
            raise ValueError(
                f"source.{DATABASE_UPPER_BOUND_KEY} precedes source.database.observedAt"
            )

    audit_started, audit_finished = _require_window(
        source["auditSnapshotWindow"], "source.auditSnapshotWindow"
    )
    probe_win_raw = source["probeWindow"]
    probe_started: dt.datetime | None = None
    probe_finished: dt.datetime | None = None
    if probe_win_raw is not None:
        probe_started, probe_finished = _require_window(probe_win_raw, "source.probeWindow")
        if probe_finished > audit_started:
            raise ValueError("source.probeWindow.finishedAt must not be later than auditSnapshotWindow.startedAt")

    reader = _require_keys(source["reader"], _READER_KEYS, "source.reader")
    _require_bool(reader["isSuperuser"], "source.reader.isSuperuser")
    _require_bool(reader["bypassRls"], "source.reader.bypassRls")
    if _require_bool(reader["appRoleMember"], "source.reader.appRoleMember") is not False:
        raise ValueError("audit reader must never be a member of inv_app")

    observations = receipt["observations"]
    if not isinstance(observations, Mapping) or set(observations.keys()) != {"O9"}:
        raise ValueError("observations must contain exactly {'O9'}")
    o9 = _require_keys(observations["O9"], _O9_KEYS, "observations.O9")
    if o9["recordOnly"] is not True:
        raise ValueError("observations.O9.recordOnly must be True")
    _require_bool(o9["probeMatchPassed"], "observations.O9.probeMatchPassed")

    metrics = _require_keys(o9["metrics"], _METRICS_KEYS, "observations.O9.metrics")
    for k in _METRICS_KEYS - {"equalCountSubstitutionDetected"}:
        _require_nonneg_int(metrics[k], f"metrics.{k}")
    _require_bool(metrics["equalCountSubstitutionDetected"], "metrics.equalCountSubstitutionDetected")

    cases = o9["cases"]
    if not isinstance(cases, list):
        raise ValueError("observations.O9.cases must be a list")

    # Enforce source window consistency with probe presence.
    if len(cases) == 0:
        if probe_win_raw is not None:
            raise ValueError("source.probeWindow must be null when cases is empty")
        if source["sourceStartedAt"] != source["auditSnapshotWindow"]["startedAt"]:
            raise ValueError("sourceStartedAt must equal auditSnapshotWindow.startedAt when cases is empty")
    else:
        if probe_win_raw is None:
            raise ValueError("source.probeWindow is required when cases are present")
        if source["sourceStartedAt"] != probe_win_raw["startedAt"]:
            raise ValueError("sourceStartedAt must equal probeWindow.startedAt")
    if source["sourceFinishedAt"] != source["auditSnapshotWindow"]["finishedAt"]:
        raise ValueError("sourceFinishedAt must equal auditSnapshotWindow.finishedAt")

    seen_cases: set[str] = set()
    trace_counts: dict[str, int] = defaultdict(int)
    for idx, raw_case in enumerate(cases):
        c = _require_keys(raw_case, _CASE_KEYS, f"cases[{idx}]")
        if not LABEL_PATTERN.fullmatch(str(c["caseId"] or "")):
            raise ValueError(f"cases[{idx}].caseId is invalid")
        if c["caseId"] in seen_cases:
            raise ValueError(f"duplicate caseId: {c['caseId']!r}")
        seen_cases.add(c["caseId"])

        case_ts = parse_timestamp(c["observedAt"])
        if case_ts is None:
            raise ValueError(f"cases[{idx}].observedAt is invalid")
        if probe_started is not None and probe_finished is not None:
            if not (probe_started <= case_ts <= probe_finished):
                raise ValueError(f"cases[{idx}].observedAt lies outside source.probeWindow")

        for bkey in (
            "expectedTenantPresent",
            "expectedActorPresent",
            "expectedTargetPresent",
            "traceIdValid",
            "traceparentMatched",
            "statusMatched",
            "codeMatched",
            "actionBoundedAndClean",
            "duplicateProbeTrace",
        ):
            _require_bool(c[bkey], f"cases[{idx}].{bkey}")

        tfp = c["traceFingerprint"]
        if tfp is not None:
            if not SHA256_PATTERN.fullmatch(str(tfp)):
                raise ValueError(f"cases[{idx}].traceFingerprint must be 64-hex or null")
            trace_counts[tfp] += 1

        # Recompute traceIdValid vs traceFingerprint and traceparentMatched contradictions.
        if c["traceIdValid"] is True and tfp is None:
            raise ValueError(f"cases[{idx}].traceIdValid=True requires non-null traceFingerprint")
        if c["traceIdValid"] is False and tfp is not None:
            raise ValueError(f"cases[{idx}].traceIdValid=False requires null traceFingerprint")
        if c["traceIdValid"] is False and c["traceparentMatched"] is True:
            raise ValueError(f"cases[{idx}].traceparentMatched cannot be True when traceIdValid=False")

        if c["expectedHttpStatus"] not in ALLOWED_HTTP_STATUSES:
            raise ValueError(f"cases[{idx}].expectedHttpStatus must be 401 or 403")
        cap_status = _require_nonneg_int(c["capturedHttpStatus"], f"cases[{idx}].capturedHttpStatus")
        if not (100 <= cap_status <= 599):
            raise ValueError(f"cases[{idx}].capturedHttpStatus must be a valid HTTP status 100..599")

        # Recompute statusMatched directly from capturedHttpStatus vs expectedHttpStatus.
        want_status_matched = cap_status == c["expectedHttpStatus"]
        if c["statusMatched"] is not want_status_matched:
            raise ValueError(
                f"cases[{idx}].statusMatched contradicts capturedHttpStatus={cap_status} vs expectedHttpStatus={c['expectedHttpStatus']}"
            )

        # Enforce closed canonical error codes and recompute codeMatched directly.
        if c["expectedReasonCode"] not in KNOWN_DENIAL_ERROR_CODES:
            raise ValueError(f"cases[{idx}].expectedReasonCode is not a known canonical denial code")
        if c["capturedReasonCode"] not in ALLOWED_CAPTURED_CODES:
            raise ValueError(f"cases[{idx}].capturedReasonCode is not a bounded known code or category")
        want_code_matched = c["capturedReasonCode"] == c["expectedReasonCode"]
        if c["codeMatched"] is not want_code_matched:
            raise ValueError(f"cases[{idx}].codeMatched contradicts capturedReasonCode vs expectedReasonCode")

        if c["expectedActorType"] not in ALLOWED_ACTOR_TYPES:
            raise ValueError(f"cases[{idx}].expectedActorType invalid")
        if c["expectedTargetType"] is not None and c["expectedTargetType"] not in ALLOWED_TARGET_TYPES:
            raise ValueError(f"cases[{idx}].expectedTargetType invalid")
        if (c["expectedTargetType"] is None) != (not c["expectedTargetPresent"]):
            raise ValueError(f"cases[{idx}].expectedTargetType contradicts expectedTargetPresent")

        # Enforce bounded, clean action or explicit redacted placeholder.
        exp_action = c["expectedAction"]
        if not isinstance(exp_action, str) or not exp_action:
            raise ValueError(f"cases[{idx}].expectedAction must be non-empty")
        if c["actionBoundedAndClean"] is True:
            if not _action_is_bounded_and_clean(exp_action, ()):
                raise ValueError(f"cases[{idx}].actionBoundedAndClean=True contradicts expectedAction")
        else:
            if exp_action != REDACTED_INVALID_ACTION:
                raise ValueError(
                    f"cases[{idx}].expectedAction must be {REDACTED_INVALID_ACTION!r} when actionBoundedAndClean=False"
                )

        if c["status"] not in CASE_STATUSES:
            raise ValueError(f"cases[{idx}].status invalid: {c['status']!r}")
        match_denies = _require_nonneg_int(c["matchingDenyRowCount"], f"cases[{idx}].matchingDenyRowCount")
        non_denies = _require_nonneg_int(c["nonDenyRowsOnTrace"], f"cases[{idx}].nonDenyRowsOnTrace")
        if tfp is None and (match_denies != 0 or non_denies != 0):
            raise ValueError(f"cases[{idx}] with null traceFingerprint cannot have matched audit rows")
        mf = c["mismatchFields"]
        if not isinstance(mf, list) or sorted(set(mf)) != mf or not set(mf).issubset(MISMATCH_FIELDS):
            raise ValueError(f"cases[{idx}].mismatchFields invalid")

    # Recompute every case status and aggregate metric from stored cases + total audit counts.
    recomputed_dup_probes = 0
    recomputed_invalid_traces = 0
    recomputed_unexpected_resp = 0
    recomputed_action_viol = 0
    recomputed_matched = 0
    recomputed_omitted = 0
    recomputed_dup_audit_traces = 0
    recomputed_excess_audit = 0
    recomputed_identity_mismatch = 0
    recomputed_detail_viol = 0
    counted_dup_audit: set[str] = set()
    counted_probe_deny_rows = 0
    counted_probe_non_deny_rows = 0
    seen_traces_for_row_sum: set[str] = set()

    for idx, c in enumerate(cases):
        tfp = c["traceFingerprint"]
        want_dup_probe = bool(tfp is not None and trace_counts[tfp] > 1)
        if c["duplicateProbeTrace"] is not want_dup_probe:
            raise ValueError(f"cases[{idx}].duplicateProbeTrace mismatch")
        if want_dup_probe:
            recomputed_dup_probes += 1
        if not c["traceIdValid"] or not c["traceparentMatched"]:
            recomputed_invalid_traces += 1
        if not c["statusMatched"] or not c["codeMatched"]:
            recomputed_unexpected_resp += 1
        if not c["actionBoundedAndClean"]:
            recomputed_action_viol += 1

        if tfp is not None and tfp not in seen_traces_for_row_sum:
            seen_traces_for_row_sum.add(tfp)
            counted_probe_deny_rows += c["matchingDenyRowCount"]
            counted_probe_non_deny_rows += c["nonDenyRowsOnTrace"]

        probe_ok = (
            c["traceIdValid"]
            and c["traceparentMatched"]
            and c["statusMatched"]
            and c["codeMatched"]
            and c["actionBoundedAndClean"]
            and not want_dup_probe
        )
        mf_set = set(c["mismatchFields"])
        if not probe_ok:
            want_status = "PROBE_INTEGRITY_ERROR"
            if c["matchingDenyRowCount"] == 0 and tfp is not None:
                recomputed_omitted += 1
            elif c["matchingDenyRowCount"] > 1 and tfp is not None and tfp not in counted_dup_audit:
                counted_dup_audit.add(tfp)
                recomputed_dup_audit_traces += 1
                recomputed_excess_audit += c["matchingDenyRowCount"] - 1
        elif c["matchingDenyRowCount"] == 0:
            want_status = "OMITTED"
            recomputed_omitted += 1
        elif c["matchingDenyRowCount"] > 1:
            want_status = "DUPLICATE_AUDIT_TRACE"
            if tfp not in counted_dup_audit:
                counted_dup_audit.add(tfp)
                recomputed_dup_audit_traces += 1
                recomputed_excess_audit += c["matchingDenyRowCount"] - 1
            if "detailNotEmpty" in mf_set:
                recomputed_detail_viol += 1
            if mf_set - {"detailNotEmpty"}:
                recomputed_identity_mismatch += 1
        elif mf_set:
            want_status = "IDENTITY_MISMATCH"
            if "detailNotEmpty" in mf_set:
                recomputed_detail_viol += 1
            if mf_set - {"detailNotEmpty"}:
                recomputed_identity_mismatch += 1
        else:
            want_status = "MATCHED"
            recomputed_matched += 1

        if c["status"] != want_status:
            raise ValueError(
                f"cases[{idx}].status mismatch: stored={c['status']!r} expected={want_status!r}"
            )

    if counted_probe_deny_rows + metrics["unrelatedDenialAuditCount"] != metrics["auditDenyRowCount"]:
        raise ValueError("auditDenyRowCount identity does not hold")
    if counted_probe_non_deny_rows + metrics["unrelatedNonDenyAuditCount"] != metrics["auditNonDenyRowCount"]:
        raise ValueError("auditNonDenyRowCount identity does not hold")

    expected_metrics = {
        "capturedProbeCount": len(cases),
        "distinctProbeTraceCount": len(trace_counts),
        "duplicateProbeTraceCount": recomputed_dup_probes,
        "invalidProbeTraceCount": recomputed_invalid_traces,
        "unexpectedProbeResponseCount": recomputed_unexpected_resp,
        "actionViolationCount": recomputed_action_viol,
        "auditDenyRowCount": metrics["auditDenyRowCount"],
        "auditNonDenyRowCount": metrics["auditNonDenyRowCount"],
        "matchedProbeCount": recomputed_matched,
        "omittedProbeCount": recomputed_omitted,
        "duplicateAuditTraceCount": recomputed_dup_audit_traces,
        "excessAuditRowsForProbeTraces": recomputed_excess_audit,
        "identityMismatchCount": recomputed_identity_mismatch,
        "detailRedactionViolationCount": recomputed_detail_viol,
        "nonDenyRowsOnProbeTraceCount": counted_probe_non_deny_rows,
        "unrelatedDenialAuditCount": metrics["unrelatedDenialAuditCount"],
        "unrelatedNonDenyAuditCount": metrics["unrelatedNonDenyAuditCount"],
        "equalCountSubstitutionDetected": bool(
            len(cases) > 0
            and metrics["auditDenyRowCount"] >= len(cases)
            and recomputed_omitted > 0
            and metrics["unrelatedDenialAuditCount"] > 0
        ),
    }
    if dict(metrics) != expected_metrics:
        raise ValueError("O9 metrics do not match recomputed case totals")

    recomputed_o9 = _compose_o9_outcome(metrics=expected_metrics, cases=cases)
    if dict(o9) != recomputed_o9:
        raise ValueError("O9 status, reason, or probeMatchPassed does not match recomputed outcome")

    expected_binding = input_binding_sha256(_binding_payload(receipt))
    if source["inputBindingSha256"] != expected_binding:
        raise ValueError("source.inputBindingSha256 mismatch")


def render_markdown(receipt: Mapping[str, Any]) -> str:
    """Render a redacted Markdown summary of the standalone O9/T6 receipt."""
    o9 = receipt["observations"]["O9"]
    m = o9["metrics"]
    src = receipt["source"]
    probe_win = src["probeWindow"]
    audit_win = src["auditSnapshotWindow"]
    probe_win_text = (
        f"`{probe_win['startedAt']}` .. `{probe_win['finishedAt']}`"
        if probe_win is not None
        else "none"
    )
    lines = [
        "# S08-DB O9/T6 Standalone Denial Probe Receipt",
        "",
        f"- **Schema Version**: `{receipt['schemaVersion']}`",
        f"- **Verdict**: `{receipt['verdict']}` (`acceptanceClaim={receipt['acceptanceClaim']}`, `doneEvidence={receipt['doneEvidence']}`)",
        f"- **O9 Status**: `{o9['status']}` (`probeMatchPassed={o9['probeMatchPassed']}`)",
        f"- **O9 Reason**: {o9['reason']}",
        f"- **Target Class**: `{src['targetClass']}`",
        f"- **Audit Query Scope**: `{src['auditQueryScope']}`",
        f"- **Code SHA**: `{receipt['codeSha']}`",
        f"- **Collector SHA-256**: `{receipt['provenance']['collectorSha256']}`",
        f"- **Database Identity SHA-256**: `{src['database']['databaseIdentitySha256']}`",
        f"- **Input Binding SHA-256**: `{src['inputBindingSha256']}`",
        f"- **Probe Request/Response Window (UTC)**: {probe_win_text}",
        f"- **Audit Snapshot Window (UTC)**: `{audit_win['startedAt']}` .. `{audit_win['finishedAt']}`",
        (
            f"- **Audit Read Upper Bound (database clock, UTC)**: `{src[DATABASE_UPPER_BOUND_KEY]}`"
            if DATABASE_UPPER_BOUND_KEY in src
            else "- **Audit Read Upper Bound (database clock)**: not recorded (schema 1)"
        ),
        "",
        "## Reconciliation Metrics",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Captured probes | {m['capturedProbeCount']} |",
        f"| Distinct probe traces | {m['distinctProbeTraceCount']} |",
        f"| Matched 1:1 | {m['matchedProbeCount']} |",
        f"| Omitted probe traces | {m['omittedProbeCount']} |",
        f"| Duplicate audit traces | {m['duplicateAuditTraceCount']} |",
        f"| Excess audit rows on probe traces | {m['excessAuditRowsForProbeTraces']} |",
        f"| Duplicate probe traces | {m['duplicateProbeTraceCount']} |",
        f"| Identity mismatches | {m['identityMismatchCount']} |",
        f"| Detail redaction violations | {m['detailRedactionViolationCount']} |",
        f"| Unrelated deny audit rows (retained scope) | {m['unrelatedDenialAuditCount']} |",
        f"| Unrelated non-deny audit rows (retained scope) | {m['unrelatedNonDenyAuditCount']} |",
        f"| Non-deny rows sharing probe trace | {m['nonDenyRowsOnProbeTraceCount']} |",
        f"| Equal-count substitution detected | {m['equalCountSubstitutionDetected']} |",
        "",
        "## Per-Case Disposition (Salted Fingerprints Only)",
        "",
        "| Case | Observed At (UTC) | HTTP | Code | Action | Match Rows | Mismatches | Status |",
        "| --- | --- | --- | --- | --- | ---: | --- | --- |",
    ]
    for c in o9["cases"]:
        mm = ", ".join(c["mismatchFields"]) if c["mismatchFields"] else "none"
        lines.append(
            f"| `{c['caseId']}` | `{c['observedAt']}` | {c['capturedHttpStatus']} (exp {c['expectedHttpStatus']}) | "
            f"`{c['capturedReasonCode']}` | `{c['expectedAction']}` | "
            f"{c['matchingDenyRowCount']} | {mm} | `{c['status']}` |"
        )
    lines.append("")
    return "\n".join(lines)


def write_receipt_pair(
    receipt: Mapping[str, Any],
    out_dir: Path,
    label: str,
    *,
    redactor: ProbeRedactor | None = None,
) -> tuple[Path, Path]:
    """Validate, verify zero raw-secret leakage, and atomically write JSON + Markdown."""
    if not LABEL_PATTERN.fullmatch(label):
        raise ValueError(f"invalid receipt label: {label!r}")
    validate_receipt(receipt)
    json_preview = json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    md_preview = render_markdown(receipt)
    if redactor is not None:
        redactor.assert_redacted(json_preview)
        redactor.assert_redacted(md_preview)
    return _write_evidence_pair(dict(receipt), out_dir, label, render_markdown=render_markdown)


def execute_canonical_disposable_probe(
    *,
    owner_engine: Any,
    app_engine: Any,
    tenant_a: Any,
    tenant_b: Any,
    now: dt.datetime,
    redactor: ProbeRedactor,
    provenance: Mapping[str, Any],
    dsn_environment: str,
    seed_fn: Any,
    observation_fn: Any,
    path_fn: Any,
    declaration: Mapping[str, Any],
    client_factory: Any,
    release_action: str,
    token: str,
    include_unrelated_traffic: bool = True,
    wall_clock: Callable[[], dt.datetime] | None = None,
) -> dict[str, Any]:
    """Execute the canonical 38346780 denial scenarios against disposable loopback PG.

    ``now`` drives the deterministic application/partition clock passed to the
    reused ``38346780`` fixtures, while ``wall_clock`` (defaulting to live UTC
    wall clock) records real per-response timestamps in ``probeWindow`` and the
    subsequent read-only ``auditSnapshotWindow``.
    """
    verify_probe_runtime_dependencies()

    from sqlalchemy import text as sa_text
    from saintvision.ids import new_id

    clock_fn = wall_clock or (lambda: dt.datetime.now(dt.timezone.utc))

    redactor.register_secret(token)
    auth_header = {"Authorization": f"Bearer {token}"}
    captures: list[dict[str, Any]] = []
    raw_forbidden: list[str] = [token]

    with owner_engine.begin() as conn:
        op_seed = seed_fn(conn, tenant_id=tenant_a, now=now, project_code="o9-op", role="operator")
        rev_seed = seed_fn(conn, tenant_id=tenant_a, now=now, project_code="o9-rev", role="approver")
        mine_seed = seed_fn(conn, tenant_id=tenant_a, now=now, project_code="o9-mine", role="approver")
        same_t_seed = seed_fn(conn, tenant_id=tenant_a, now=now, project_code="o9-other-same", role="approver")
        foreign_seed = seed_fn(conn, tenant_id=tenant_b, now=now, project_code="o9-foreign", role="approver")
        anon_seed = seed_fn(conn, tenant_id=tenant_a, now=now, project_code="o9-anon", role="approver")

    absent_project_id = new_id("project")
    raw_forbidden.extend(
        [
            str(tenant_a),
            str(tenant_b),
            absent_project_id,
            *[
                str(s[k])
                for s in (op_seed, rev_seed, mine_seed, same_t_seed, foreign_seed, anon_seed)
                for k in ("user_id", "project_id", "model_id")
            ],
        ]
    )

    probe_started_at = clock_fn()

    # 1. Operator missing canApprove grade -> 403 AUTH-0030
    op_client = client_factory(
        app_engine,
        tenant_id=tenant_a,
        user_id=op_seed["user_id"],
        now=now,
        observation=observation_fn(op_seed["project_id"], op_seed["model_id"], "1.0.0"),
    )
    idem_op = f"o9-idem-{secrets.token_hex(8)}"
    raw_forbidden.append(idem_op)
    resp_op = op_client.post(path_fn(op_seed), json=declaration, headers={**auth_header, "Idempotency-Key": idem_op})
    captures.append(
        capture_denial_response(
            resp_op,
            expected=ExpectedDenial(
                case_id="operator-missing-grade",
                http_status=403,
                reason_code="AUTH-0030",
                actor_type="user",
                tenant_id=tenant_a,
                actor_id=op_seed["user_id"],
                target_type="project",
                target_id=op_seed["project_id"],
                action=release_action,
            ),
            observed_at=clock_fn(),
            redactor=redactor,
            raw_secrets=(token, idem_op),
        )
    )

    # 2. Revocation caught by write-tx re-check -> 403 AUTH-0030
    rev_obs = observation_fn(rev_seed["project_id"], rev_seed["model_id"], "1.0.0")

    def _revoke_then_observe(**_kwargs: Any) -> Any:
        with owner_engine.begin() as conn:
            conn.execute(
                sa_text("DELETE FROM project_members WHERE tenant_id = :t AND project_id = :p AND user_id = :u"),
                {"t": tenant_a, "p": rev_seed["project_id"], "u": rev_seed["user_id"]},
            )
        return rev_obs

    rev_client = client_factory(
        app_engine,
        tenant_id=tenant_a,
        user_id=rev_seed["user_id"],
        now=now,
        observation=rev_obs,
    )
    rev_client.app.state.model_commitment_fetcher = _revoke_then_observe
    idem_rev = f"o9-idem-{secrets.token_hex(8)}"
    raw_forbidden.append(idem_rev)
    resp_rev = rev_client.post(path_fn(rev_seed), json=declaration, headers={**auth_header, "Idempotency-Key": idem_rev})
    captures.append(
        capture_denial_response(
            resp_rev,
            expected=ExpectedDenial(
                case_id="revoked-in-write-tx",
                http_status=403,
                reason_code="AUTH-0030",
                actor_type="user",
                tenant_id=tenant_a,
                actor_id=rev_seed["user_id"],
                target_type="project",
                target_id=rev_seed["project_id"],
                action=release_action,
            ),
            observed_at=clock_fn(),
            redactor=redactor,
            raw_secrets=(token, idem_rev),
        )
    )

    # 3, 4, 5. Foreign-tenant project, same-tenant nonmember project, absent project -> 403 AUTH-0030
    member_client = client_factory(
        app_engine,
        tenant_id=tenant_a,
        user_id=mine_seed["user_id"],
        now=now,
        observation=observation_fn(mine_seed["project_id"], mine_seed["model_id"], "1.0.0"),
    )
    for case_id, target_path, target_project_id in (
        ("foreign-tenant-project", path_fn(foreign_seed), foreign_seed["project_id"]),
        ("same-tenant-nonmember", path_fn(same_t_seed), same_t_seed["project_id"]),
        ("absent-project", path_fn(mine_seed, project_id=absent_project_id), absent_project_id),
    ):
        resp = member_client.post(target_path, json=declaration, headers=auth_header)
        captures.append(
            capture_denial_response(
                resp,
                expected=ExpectedDenial(
                    case_id=case_id,
                    http_status=403,
                    reason_code="AUTH-0030",
                    actor_type="user",
                    tenant_id=tenant_a,
                    actor_id=mine_seed["user_id"],
                    target_type="project",
                    target_id=target_project_id,
                    action=release_action,
                ),
                observed_at=clock_fn(),
                redactor=redactor,
                raw_secrets=(token,),
            )
        )

    # 6. Missing credential -> 401 AUTH-MISSING-CREDENTIAL (anonymous, NULL tenant)
    anon_client = client_factory(
        app_engine,
        tenant_id=tenant_a,
        user_id=anon_seed["user_id"],
        now=now,
        observation=observation_fn(anon_seed["project_id"], anon_seed["model_id"], "1.0.0"),
    )
    resp_anon = anon_client.post(path_fn(anon_seed), json=declaration)
    captures.append(
        capture_denial_response(
            resp_anon,
            expected=ExpectedDenial(
                case_id="anonymous-missing-credential",
                http_status=401,
                reason_code="AUTH-MISSING-CREDENTIAL",
                actor_type="anonymous",
                tenant_id=None,
                actor_id=None,
                target_type="project",
                target_id=anon_seed["project_id"],
                action=release_action,
            ),
            observed_at=clock_fn(),
            redactor=redactor,
            raw_secrets=(),
        )
    )

    probe_finished_at = clock_fn()
    if probe_finished_at < probe_started_at:
        probe_finished_at = probe_started_at

    if include_unrelated_traffic:
        unrelated_deny_trace = secrets.token_hex(16)
        unrelated_allow_trace = secrets.token_hex(16)
        raw_forbidden.extend([unrelated_deny_trace, unrelated_allow_trace])
        with owner_engine.begin() as conn:
            conn.execute(
                sa_text(
                    "INSERT INTO public.audit_events "
                    "(event_id, occurred_at, tenant_id, actor_type, actor_id, action, outcome, "
                    " reason_code, trace_id, target_type, target_id, detail) "
                    "VALUES (:eid1, :now, :tb, 'user', :ub, :act, 'deny', 'AUTH-0030', :td, 'project', :pb, '{}'::jsonb), "
                    "       (:eid2, :now, :ta, 'system', 'background-worker', 'run.cancel.requested', 'allow', NULL, :ta_tr, 'run', :rid, '{}'::jsonb)"
                ),
                {
                    "eid1": new_id("audit_event"),
                    "eid2": new_id("audit_event"),
                    "now": now,
                    "tb": tenant_b,
                    "ub": foreign_seed["user_id"],
                    "act": release_action,
                    "td": unrelated_deny_trace,
                    "pb": foreign_seed["project_id"],
                    "ta": tenant_a,
                    "ta_tr": unrelated_allow_trace,
                    "rid": new_id("run"),
                },
            )

    import psycopg
    from psycopg.rows import dict_row

    dsn = normalise_dsn(owner_engine.url.render_as_string(hide_password=False))
    with psycopg.connect(dsn, row_factory=dict_row) as pconn:
        snapshot = read_audit_snapshot(
            pconn,
            redactor=redactor,
            raw_forbidden=raw_forbidden,
            wall_clock=clock_fn,
        )

    return build_receipt(
        captures=captures,
        snapshot=snapshot,
        provenance=provenance,
        dsn_environment=dsn_environment,
        probe_window={
            "startedAt": iso_precise(probe_started_at),
            "finishedAt": iso_precise(probe_finished_at),
        },
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Standalone S08-DB O9/T6 denial probe receipt producer and verifier.",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    verify_p = sub.add_parser("verify", help="Validate an existing standalone O9/T6 receipt JSON file.")
    verify_p.add_argument("receipt", type=Path, help="Path to the receipt JSON file to validate.")

    probe_p = sub.add_parser(
        "probe",
        help="Run the canonical disposable loopback denial probe against an explicitly authorized disposable PostgreSQL DB.",
    )
    probe_p.add_argument(
        "--disposable-loopback-fixture",
        action="store_true",
        required=True,
        help="Acknowledge that this standalone producer targets only a disposable loopback fixture.",
    )
    probe_p.add_argument(
        "--authorize-fixture-db",
        required=True,
        help="Explicit disposable database name authorization (must match DSN database name and disposable prefix).",
    )
    probe_p.add_argument(
        "--dsn-env",
        default="INV_TEST_DATABASE_URL",
        help="Environment variable holding the disposable owner PostgreSQL DSN.",
    )
    probe_p.add_argument("--out-dir", type=Path, required=True, help="Output directory for JSON + Markdown receipts.")
    probe_p.add_argument("--label", default=None, help="Optional unique output filename stem.")
    probe_p.add_argument("--executor", default="local-disposable-o9-probe", help="Provenance executor label.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.subcommand == "verify":
        try:
            raw = args.receipt.read_text(encoding="utf-8")
            assert_no_secrets(raw)
            receipt = json.loads(raw)
            validate_receipt(receipt)
        except OSError:
            print("O9 receipt verification failed: receipt_read_error", file=sys.stderr)
            return 2
        except json.JSONDecodeError:
            print("O9 receipt verification failed: invalid_json", file=sys.stderr)
            return 2
        except ValueError:
            print("O9 receipt verification failed: schema_or_invariant_violation", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {
                    "ok": True,
                    "schemaVersion": receipt["schemaVersion"],
                    "verdict": receipt["verdict"],
                    "o9Status": receipt["observations"]["O9"]["status"],
                    "probeMatchPassed": receipt["observations"]["O9"]["probeMatchPassed"],
                    "inputBindingSha256": receipt["source"]["inputBindingSha256"],
                },
                sort_keys=True,
            )
        )
        return EXIT_BY_VERDICT[receipt["verdict"]]

    if args.subcommand == "probe":
        dsn_raw = os.environ.get(args.dsn_env)
        if not dsn_raw:
            print("O9 probe failed: missing_dsn_env", file=sys.stderr)
            return 2

        # Enforce loopback host + authorized disposable DB BEFORE creating any engine or socket.
        try:
            sqlalchemy_dsn, _libpq_dsn = validate_disposable_loopback_dsn(
                dsn_raw, authorized_fixture_db=args.authorize_fixture_db
            )
        except DisposableTargetError as err:
            print(f"O9 probe failed: {err.category}", file=sys.stderr)
            return 2
        except ImportError:
            print("O9 probe failed: missing_probe_dependency", file=sys.stderr)
            return 2

        if args.label is not None and not LABEL_PATTERN.fullmatch(args.label):
            print("O9 probe failed: invalid_label", file=sys.stderr)
            return 2

        try:
            verify_probe_runtime_dependencies()

            tests_root = REPO_ROOT / "tests"
            integration_root = tests_root / "integration"
            for p in (tests_root, integration_root):
                if p.is_dir() and str(p) not in sys.path:
                    sys.path.insert(0, str(p))

            try:
                from sqlalchemy import create_engine, text as sa_text
                import uuid
                from db_login import application_test_engine
                from saintvision.db.partitions import ensure_partitions
                from test_canonical_denial_audit_real_pg import RELEASE_ACTION, TOKEN, _client
                from test_model_release_real_pg import DECLARATION, _observation, _path, _seed
            except ImportError as exc:
                raise ProbeDependencyError("missing_probe_dependency") from exc

            owner_engine = create_engine(sqlalchemy_dsn, future=True)
            redactor = ProbeRedactor()
            now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
            tenant_a = uuid.uuid4()
            tenant_b = uuid.uuid4()
            try:
                # Verify live peer/server loopback & database identity BEFORE the first write.
                with owner_engine.connect() as pre_conn:
                    verify_connected_disposable_loopback(
                        pre_conn, authorized_fixture_db=args.authorize_fixture_db
                    )

                with owner_engine.begin() as conn:
                    ensure_partitions(conn, now=now, lead_months=2)
                    for tid, slug in (
                        (tenant_a, f"o9-a-{secrets.token_hex(4)}"),
                        (tenant_b, f"o9-b-{secrets.token_hex(4)}"),
                    ):
                        conn.execute(
                            sa_text(
                                "INSERT INTO public.tenants (tenant_id, slug, display_name, created_at) "
                                "VALUES (:t, :s, :d, :n)"
                            ),
                            {"t": tid, "s": slug, "d": slug, "n": now},
                        )

                provenance = _collect_provenance_at_root(executor=args.executor)
                with application_test_engine(sqlalchemy_dsn, owner_engine) as app_engine:
                    receipt = execute_canonical_disposable_probe(
                        owner_engine=owner_engine,
                        app_engine=app_engine,
                        tenant_a=tenant_a,
                        tenant_b=tenant_b,
                        now=now,
                        redactor=redactor,
                        provenance=provenance,
                        dsn_environment=args.dsn_env,
                        seed_fn=_seed,
                        observation_fn=_observation,
                        path_fn=_path,
                        declaration=DECLARATION,
                        client_factory=_client,
                        release_action=RELEASE_ACTION,
                        token=TOKEN,
                    )
            finally:
                owner_engine.dispose()

            label = args.label or default_label("s08-o9-denial-probe", str(receipt["codeSha"]))
            json_path, md_path = write_receipt_pair(receipt, args.out_dir, label, redactor=redactor)
        except DisposableTargetError as err:
            print(f"O9 probe failed: {err.category}", file=sys.stderr)
            return 2
        except ProbeDependencyError as err:
            print(f"O9 probe failed: {err.category}", file=sys.stderr)
            return 2
        except PermissionError:
            print("O9 probe failed: reader_boundary_rejected", file=sys.stderr)
            return 2
        except ValueError:
            print("O9 probe failed: receipt_validation_or_output_refused", file=sys.stderr)
            return 2
        except Exception:  # noqa: BLE001 -- never echo raw DB/server errors or DSN fragments
            print("O9 probe failed: database_or_probe_execution_error", file=sys.stderr)
            return 2

        print(
            json.dumps(
                {
                    "jsonPath": str(json_path),
                    "markdownPath": str(md_path),
                    "verdict": receipt["verdict"],
                    "o9Status": receipt["observations"]["O9"]["status"],
                    "probeMatchPassed": receipt["observations"]["O9"]["probeMatchPassed"],
                    "inputBindingSha256": receipt["source"]["inputBindingSha256"],
                },
                sort_keys=True,
            )
        )
        return EXIT_BY_VERDICT[receipt["verdict"]]

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
