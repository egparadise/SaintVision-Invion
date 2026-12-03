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
* **Strict redaction.** A per-run 32-byte random salt (never persisted) keys
  all HMAC-SHA256 fingerprints (``traceFingerprint``, ``tenantFingerprint``,
  ``actorFingerprint``, ``targetFingerprint``). No raw bearer token, raw
  ``Idempotency-Key``, raw ``traceId``, raw ``event_id``, raw ``tenant_id``,
  raw ``actor_id``, raw ``target_id``, raw request/response body, DSN, host,
  database name, or secret ever enters JSON or Markdown output.
* **Disposable fixture boundary.** Operational O9 remains ``NOT_REGISTERED`` in
  the shared collector; this standalone producer emits ``RECORDED_ONLY``
  (``verdict = "NOT_OBSERVED"``, ``acceptanceClaim = False``, ``doneEvidence =
  False``, exit code 3) for a clean disposable loopback match, and
  ``MEASURED_FAIL`` (``verdict = "FAIL"``, exit code 1) for any violation.
  Exit code 0 (operational ``PASS``) is unreachable by design.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sys
from typing import Any, Iterable, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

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
    iso,
    normalise_dsn,
    overall_verdict,
    parse_timestamp,
    validate_common,
    write_evidence as _write_evidence_pair,
)


SCHEMA_VERSION = "s08-o9-denial-probe-receipt:1"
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
REQUIRED_OBSERVATIONS = ("O9",)
APP_ROLE_DEFAULT = "inv_app"
MAX_ACTION_LENGTH = 64

ALLOWED_HTTP_STATUSES = frozenset({401, 403})
ALLOWED_ACTOR_TYPES = frozenset({"user", "node", "agent", "system", "anonymous"})
ALLOWED_OUTCOMES = frozenset({"allow", "deny", "error"})
TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
RAW_ID_IN_ACTION_PATTERN = re.compile(
    r"(?:^|[^A-Za-z0-9_])(?:prj|usr|mdl|ver|run|stp|apr|aud|obx|evd|idm|nod|wks)_[0-9A-Za-z]{16,}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)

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
_PROVENANCE_KEYS = frozenset(
    {"branch", "workingTreeClean", "contentClean", "executor", "collectorSha256"}
)
_SOURCE_KEYS = frozenset(
    {
        "kind",
        "targetClass",
        "dsnEnvironment",
        "sourceStartedAt",
        "sourceFinishedAt",
        "database",
        "reader",
        "inputBindingSha256",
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
            raise ValueError(f"expected denial http_status must be 401 or 403, got {self.http_status!r}")
        if not isinstance(self.reason_code, str) or not self.reason_code.strip():
            raise ValueError("reason_code must be non-empty")
        if self.actor_type not in ALLOWED_ACTOR_TYPES:
            raise ValueError(f"unsupported actor_type: {self.actor_type!r}")
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("action must be non-empty")
        if (self.target_type is None) != (self.target_id is None):
            raise ValueError("target_type and target_id must both be None or both set")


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
    if RAW_ID_IN_ACTION_PATTERN.search(action):
        return False
    for raw in raw_forbidden:
        if raw and len(raw) >= 6 and raw in action:
            return False
    return True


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

    # Also register Authorization / Idempotency-Key headers from the actual request if present.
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
    captured_code = body.get("code") if isinstance(body, Mapping) else None
    traceparent_header = response.headers.get("traceparent") if hasattr(response, "headers") else None
    header_trace = _extract_traceparent_trace_id(traceparent_header)

    if isinstance(raw_trace, str) and raw_trace:
        redactor.register_secret(raw_trace)
    if header_trace:
        redactor.register_secret(header_trace)

    trace_valid = isinstance(raw_trace, str) and is_trace_id(raw_trace) and raw_trace != "0" * 32
    traceparent_matched = bool(trace_valid and header_trace == raw_trace)
    captured_status = int(response.status_code)
    status_matched = captured_status == expected.http_status
    code_matched = isinstance(captured_code, str) and captured_code == expected.reason_code

    raw_ids = [
        str(x)
        for x in (expected.tenant_id, expected.actor_id, expected.target_id, *raw_secrets)
        if x is not None
    ]
    action_clean = _action_is_bounded_and_clean(expected.action, raw_ids)

    trace_fp = redactor.fingerprint("trace", raw_trace) if trace_valid else None
    tenant_fp = redactor.fingerprint("tenant", expected.tenant_id)
    actor_fp = redactor.fingerprint("actor", expected.actor_id)
    target_fp = redactor.fingerprint("target", expected.target_id)

    return {
        "caseId": expected.case_id,
        "observedAt": iso(observed_at),
        "traceFingerprint": trace_fp,
        "expectedHttpStatus": expected.http_status,
        "capturedHttpStatus": captured_status,
        "expectedReasonCode": expected.reason_code,
        "capturedReasonCode": captured_code if isinstance(captured_code, str) else "",
        "expectedActorType": expected.actor_type,
        "expectedTenantFingerprint": tenant_fp,
        "expectedActorFingerprint": actor_fp,
        "expectedTargetType": expected.target_type,
        "expectedTargetFingerprint": target_fp,
        "expectedAction": expected.action,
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
        occurred_iso = iso(occurred) if isinstance(occurred, dt.datetime) else str(occurred or "")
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
) -> dict[str, Any]:
    """Read complete ``public.audit_events`` snapshot with strict reader-boundary checks.

    Refuses any login that is a member of ``app_role`` (``inv_app``) and
    switches ``row_security = off`` in a read-only transaction so an incomplete
    RLS-filtered view fails closed instead of silently omitting rows.
    """
    started_at = dt.datetime.now(dt.timezone.utc)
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
    redacted_rows = redact_audit_rows(raw_rows, redactor=redactor, raw_forbidden=raw_forbidden)
    finished_at = dt.datetime.now(dt.timezone.utc)
    conn.rollback()

    return {
        "database": identity,
        "reader": {
            "isSuperuser": bool(role_row["is_superuser"]),
            "bypassRls": bool(role_row["bypass_rls"]),
            "appRoleMember": False,
        },
        "sourceStartedAt": iso(started_at),
        "sourceFinishedAt": iso(finished_at),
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

    Independent of SQL ordering. Handles duplicates, omissions, equal-count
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
        if tfp is not None:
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
        is_dup_probe = bool(tfp is not None and probe_trace_counts[tfp] > 1)
        if is_dup_probe:
            duplicate_probe_trace_count += 1
        if not cap["traceIdValid"] or not cap["traceparentMatched"]:
            invalid_probe_trace_count += 1
        if not cap["statusMatched"] or not cap["codeMatched"]:
            unexpected_probe_response_count += 1
        if not cap["actionBoundedAndClean"]:
            action_violation_count += 1

        matching_denies = deny_by_trace.get(tfp, []) if tfp is not None else []
        matching_non_denies = non_deny_by_trace.get(tfp, []) if tfp is not None else []

        mismatch_fields: list[str] = []
        probe_integrity_ok = (
            cap["traceIdValid"]
            and cap["traceparentMatched"]
            and cap["statusMatched"]
            and cap["codeMatched"]
            and cap["actionBoundedAndClean"]
            and not is_dup_probe
        )

        if not probe_integrity_ok:
            case_status = "PROBE_INTEGRITY_ERROR"
            if len(matching_denies) == 0 and tfp is not None:
                omitted_probe_count += 1
            elif len(matching_denies) > 1 and tfp is not None and tfp not in counted_dup_audit_traces:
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
            # Still inspect all duplicate rows for identity/detail violations.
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
                "traceFingerprint": tfp,
                "expectedHttpStatus": cap["expectedHttpStatus"],
                "capturedHttpStatus": cap["capturedHttpStatus"],
                "expectedReasonCode": cap["expectedReasonCode"],
                "capturedReasonCode": cap["capturedReasonCode"],
                "expectedActorType": cap["expectedActorType"],
                "expectedTenantPresent": cap["expectedTenantFingerprint"] is not None,
                "expectedActorPresent": cap["expectedActorFingerprint"] is not None,
                "expectedTargetType": cap["expectedTargetType"],
                "expectedTargetPresent": cap["expectedTargetFingerprint"] is not None,
                "expectedAction": cap["expectedAction"],
                "traceIdValid": bool(cap["traceIdValid"]),
                "traceparentMatched": bool(cap["traceparentMatched"]),
                "statusMatched": bool(cap["statusMatched"]),
                "codeMatched": bool(cap["codeMatched"]),
                "actionBoundedAndClean": bool(cap["actionBoundedAndClean"]),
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
    return {
        "codeSha": receipt["codeSha"],
        "collectorSha256": receipt["provenance"]["collectorSha256"],
        "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
        "snapshotSha256": source["database"]["snapshotSha256"],
        "targetClass": source["targetClass"],
        "sourceStartedAt": source["sourceStartedAt"],
        "sourceFinishedAt": source["sourceFinishedAt"],
        "reader": source["reader"],
        "cases": o9["cases"],
        "auditDenyRowCount": o9["metrics"]["auditDenyRowCount"],
        "auditNonDenyRowCount": o9["metrics"]["auditNonDenyRowCount"],
        "unrelatedDenialAuditCount": o9["metrics"]["unrelatedDenialAuditCount"],
        "unrelatedNonDenyAuditCount": o9["metrics"]["unrelatedNonDenyAuditCount"],
    }


def build_receipt(
    *,
    captures: Sequence[Mapping[str, Any]],
    snapshot: Mapping[str, Any],
    provenance: Mapping[str, Any],
    dsn_environment: str,
) -> dict[str, Any]:
    """Assemble and validate a closed-schema standalone O9/T6 receipt."""
    o9 = reconcile_denial_probes(captures, snapshot["auditRows"])
    observations = {"O9": o9}
    verdict = overall_verdict(observations, REQUIRED_OBSERVATIONS)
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
            "sourceStartedAt": snapshot["sourceStartedAt"],
            "sourceFinishedAt": snapshot["sourceFinishedAt"],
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


def validate_receipt(receipt: Mapping[str, Any]) -> None:
    """Fail-closed closed-schema validator recomputing all counts, status, and binding."""
    _require_keys(receipt, _TOP_LEVEL_KEYS, "receipt")
    if receipt["taskIds"] != ["S08-DB"]:
        raise ValueError("taskIds must be ['S08-DB']")
    if receipt["doneEvidence"] is not False:
        raise ValueError("standalone disposable O9 receipt cannot claim doneEvidence=True")

    validate_common(
        dict(receipt),
        schema_version=SCHEMA_VERSION,
        criteria=CRITERIA,
        required=REQUIRED_OBSERVATIONS,
    )
    if receipt["acceptanceClaim"] is not False or receipt["verdict"] == "PASS":
        raise ValueError("standalone disposable O9 receipt cannot claim operational PASS")

    prov = _require_keys(receipt["provenance"], _PROVENANCE_KEYS, "provenance")
    if not SHA256_PATTERN.fullmatch(str(prov["collectorSha256"] or "")):
        raise ValueError("collectorSha256 must be a 64-hex SHA-256")

    source = _require_keys(receipt["source"], _SOURCE_KEYS, "source")
    if source["kind"] != SOURCE_KIND:
        raise ValueError("unexpected source.kind")
    if source["targetClass"] != TARGET_CLASS:
        raise ValueError("only disposable_fixture targetClass is supported by this standalone tool")
    if not LABEL_PATTERN.fullmatch(str(source["dsnEnvironment"] or "")):
        raise ValueError("invalid source.dsnEnvironment")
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

    seen_cases: set[str] = set()
    trace_counts: dict[str, int] = defaultdict(int)
    for idx, raw_case in enumerate(cases):
        c = _require_keys(raw_case, _CASE_KEYS, f"cases[{idx}]")
        if not LABEL_PATTERN.fullmatch(str(c["caseId"] or "")):
            raise ValueError(f"cases[{idx}].caseId is invalid")
        if c["caseId"] in seen_cases:
            raise ValueError(f"duplicate caseId: {c['caseId']!r}")
        seen_cases.add(c["caseId"])
        if parse_timestamp(c["observedAt"]) is None:
            raise ValueError(f"cases[{idx}].observedAt is invalid")
        tfp = c["traceFingerprint"]
        if tfp is not None:
            if not SHA256_PATTERN.fullmatch(str(tfp)):
                raise ValueError(f"cases[{idx}].traceFingerprint must be 64-hex or null")
            trace_counts[tfp] += 1
        if c["expectedHttpStatus"] not in ALLOWED_HTTP_STATUSES:
            raise ValueError(f"cases[{idx}].expectedHttpStatus must be 401 or 403")
        _require_nonneg_int(c["capturedHttpStatus"], f"cases[{idx}].capturedHttpStatus")
        if c["expectedActorType"] not in ALLOWED_ACTOR_TYPES:
            raise ValueError(f"cases[{idx}].expectedActorType invalid")
        if not isinstance(c["expectedAction"], str) or not c["expectedAction"]:
            raise ValueError(f"cases[{idx}].expectedAction must be non-empty")
        if c["status"] not in CASE_STATUSES:
            raise ValueError(f"cases[{idx}].status invalid: {c['status']!r}")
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
        _require_nonneg_int(c["matchingDenyRowCount"], f"cases[{idx}].matchingDenyRowCount")
        _require_nonneg_int(c["nonDenyRowsOnTrace"], f"cases[{idx}].nonDenyRowsOnTrace")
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
            raise ValueError(f"cases[{idx}].status mismatch: stored={c['status']!r} expected={want_status!r}")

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
    lines = [
        "# S08-DB O9/T6 Standalone Denial Probe Receipt",
        "",
        f"- **Schema Version**: `{receipt['schemaVersion']}`",
        f"- **Verdict**: `{receipt['verdict']}` (`acceptanceClaim={receipt['acceptanceClaim']}`, `doneEvidence={receipt['doneEvidence']}`)",
        f"- **O9 Status**: `{o9['status']}` (`probeMatchPassed={o9['probeMatchPassed']}`)",
        f"- **O9 Reason**: {o9['reason']}",
        f"- **Target Class**: `{src['targetClass']}`",
        f"- **Code SHA**: `{receipt['codeSha']}`",
        f"- **Collector SHA-256**: `{receipt['provenance']['collectorSha256']}`",
        f"- **Database Identity SHA-256**: `{src['database']['databaseIdentitySha256']}`",
        f"- **Input Binding SHA-256**: `{src['inputBindingSha256']}`",
        f"- **Observed Window (UTC)**: `{src['sourceStartedAt']}` .. `{src['sourceFinishedAt']}`",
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
        f"| Unrelated deny audit rows | {m['unrelatedDenialAuditCount']} |",
        f"| Unrelated non-deny audit rows | {m['unrelatedNonDenyAuditCount']} |",
        f"| Non-deny rows sharing probe trace | {m['nonDenyRowsOnProbeTraceCount']} |",
        f"| Equal-count substitution detected | {m['equalCountSubstitutionDetected']} |",
        "",
        "## Per-Case Disposition (Salted Fingerprints Only)",
        "",
        "| Case | HTTP | Code | Action | Match Rows | Mismatches | Status |",
        "| --- | --- | --- | --- | ---: | --- | --- |",
    ]
    for c in o9["cases"]:
        mm = ", ".join(c["mismatchFields"]) if c["mismatchFields"] else "none"
        lines.append(
            f"| `{c['caseId']}` | {c['capturedHttpStatus']} (exp {c['expectedHttpStatus']}) | "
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
) -> dict[str, Any]:
    """Execute the canonical 38346780 denial scenarios against disposable loopback PG.

    Reuses the caller-supplied helpers from
    ``tests/integration/test_canonical_denial_audit_real_pg.py`` and
    ``tests/integration/test_model_release_real_pg.py`` to run the real FastAPI
    app, real principal verifier, and real out-of-band denial audit writer.
    """
    from sqlalchemy import text as sa_text
    from saintvision.ids import new_id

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
            observed_at=now,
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
            observed_at=now,
            redactor=redactor,
            raw_secrets=(token, idem_rev),
        )
    )

    # 3, 4, 5. Foreign-tenant project, same-tenant nonmember project, absent project -> 403 AUTH-0030 (caller's tenant!)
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
                observed_at=now,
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
            observed_at=now,
            redactor=redactor,
            raw_secrets=(),
        )
    )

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
        snapshot = read_audit_snapshot(pconn, redactor=redactor, raw_forbidden=raw_forbidden)

    return build_receipt(
        captures=captures,
        snapshot=snapshot,
        provenance=provenance,
        dsn_environment=dsn_environment,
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
        help="Run the canonical disposable loopback denial probe against an already-migrated disposable PostgreSQL DB.",
    )
    probe_p.add_argument(
        "--disposable-loopback-fixture",
        action="store_true",
        required=True,
        help="Acknowledge that this standalone producer targets only a disposable loopback fixture.",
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
        except Exception as exc:  # noqa: BLE001
            print(f"O9 receipt verification failed: {exc}", file=sys.stderr)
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
            print(f"Environment variable {args.dsn_env!r} is not set", file=sys.stderr)
            return 2
        try:
            from sqlalchemy import create_engine, text as sa_text
            import uuid

            tests_root = REPO_ROOT / "tests"
            integration_root = tests_root / "integration"
            for p in (tests_root, integration_root):
                if str(p) not in sys.path:
                    sys.path.insert(0, str(p))

            from db_login import application_test_engine
            from saintvision.db.partitions import ensure_partitions
            from test_canonical_denial_audit_real_pg import RELEASE_ACTION, TOKEN, _client
            from test_model_release_real_pg import DECLARATION, _observation, _path, _seed

            sqlalchemy_dsn = dsn_raw
            if sqlalchemy_dsn.startswith("postgresql://"):
                sqlalchemy_dsn = "postgresql+psycopg://" + sqlalchemy_dsn[len("postgresql://") :]

            owner_engine = create_engine(sqlalchemy_dsn, future=True)
            redactor = ProbeRedactor()
            now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
            tenant_a = uuid.uuid4()
            tenant_b = uuid.uuid4()
            try:
                with owner_engine.begin() as conn:
                    ensure_partitions(conn, now=now, lead_months=2)
                    for tid, slug in ((tenant_a, f"o9-a-{secrets.token_hex(4)}"), (tenant_b, f"o9-b-{secrets.token_hex(4)}")):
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
        except Exception as exc:  # noqa: BLE001
            print(f"O9 probe failed: {exc}", file=sys.stderr)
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
