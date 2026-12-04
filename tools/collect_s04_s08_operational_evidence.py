"""Collect S04-DB retransmission and S08-DB retention operational evidence.

This collector implements the verdict boundaries registered by
``S04-DB_S08-DB_운영_판정_기준.md`` v1.1.1.  It directly measures only inputs
that are actually available in the target core PostgreSQL database:

* O1 outbox flow, when an explicit observation-window start is supplied; and
* O3/C1, the *core* approval boundary over ``public.approvals``,
  ``run_attempts``, ``workloads`` and ``runs``.

Optional O8 import compares two disposable captures over their explicit window.
The capture files are required again to validate or publish the aggregate receipt.

Optional O4 import reconciles the original disposable contribution receipt with an
explicit database name, tenant and half-open fixture-clock interval. It checks
name equality only: the producer supplies neither cluster identity nor database
clock ordering. Operational O4 remains NOT_OBSERVED.

Optional O6 import reads one original ``tools/collect_o6_window.py`` receipt of
a disposable fixture database.  The receipt, its tenant and its exact UTC window
(including whether the left endpoint is included) are required again, and the
receipt is revalidated against its committed producer, on build, validate and
write.  The O6 row it yields is record-only: a clean complete window is
RECORDED_ONLY, an incomplete one NOT_OBSERVED, and any raw transition of a failed
row by exit time (including rows carried over from before the window and rows
moved after an audited discard) or an undisposed episode in a complete window
MEASURED_FAIL.  The receipt must have finished at or before
``source.snapshotLowerBoundAt``: a microsecond ``clock_timestamp()`` read on the
collector connection, in its own autocommit statement, before the repeatable
read transaction that acquires the snapshot begins.  Operational O6 remains
NOT_REGISTERED.

Optional O7 import requires a reviewed v2 fixture receipt, its tenant and its
database-clock endpoints. Both reader observations belong to the producer's
single frozen snapshot. A later collector snapshot binds the same database.
Historical v1 receipts remain independently verifiable by the producer.

Optional O9 import reads one original ``tools/s08_o9_denial_probe_receipt.py``
receipt of a disposable loopback fixture.  The receipt, its exact audit-snapshot
window and its probe window (or the absence of one) are required again, and the
receipt is revalidated by the reviewed producer, whose committed hash is pinned,
on build, validate and write.  Its target class, source kind, audit query scope,
database identity, database name, OID and migration head must equal the
collector's.  Its ``source.auditDatabaseUpperBoundAt`` (producer schema 2: a
microsecond ``clock_timestamp()`` read on the audit connection after the audit
rows were fetched) must be strictly earlier than ``source.snapshotLowerBoundAt``
on the same database clock.  The producer host's audit window is another clock
and orders nothing here.  A schema 1 receipt is refused: its only database
time is a whole-second value sampled inside the read, which bounds neither the
end of the read nor its order against this snapshot.
The O9 row combines the receipt with the C1 result of this collector's own
snapshot: a failure of either half is MEASURED_FAIL, a receipt without probes or
a snapshot without core run attempts is NOT_OBSERVED, and only a matched receipt
with C1-clean attempts is RECORDED_ONLY.  It is never MEASURED_PASS and
operational O9 remains NOT_REGISTERED.

Everything else remains explicitly NOT_OBSERVED, NOT_REGISTERED or
BLOCKED_EXTERNAL until its independent input exists.  In particular this tool
does not claim the kernel C1-K recovery-epoch boundary, O8' continuous audit,
physical Node delivery, operational backup/PITR, or retention/GC execution.

The output contains aggregate counts only.  It binds them to a committed code
SHA, collector hash, database fingerprint, transaction snapshot and database
timestamps without recording a DSN, database name, host, row id or secret.

Exit codes: 0 PASS (all required observations measured; currently unreachable
without future input adapters), 1 FAIL, 2 UNAVAILABLE/invalid input, and
3 NOT_OBSERVED.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from uuid import UUID


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import collect_o6_window as o6  # noqa: E402
from tools import compare_s08_o8_record_only as o8  # noqa: E402
from tools.operational_evidence import (  # noqa: E402
    EXIT_BY_VERDICT,
    collect_provenance_at_root as _collect_provenance_at_root,
    collector_sha256,
    database_identity as _database_identity,
    input_binding_sha256,
    iso as _iso,
    normalise_dsn,
    parse_timestamp,
    sha256_text,
    validate_common,
    write_evidence as _write_evidence_pair,
)
from tools.operational_evidence import overall_verdict as _overall_verdict  # noqa: E402


O7_IMPORT_VERSION = "s04-s08-operational-evidence:1.7"
# The producer hashes checkout bytes. Both representations are blob 8db65fc9.
O7_PRODUCER_HASHES = frozenset({
    "879183a9521df3d02df292b317c9f2fdb4b44b6f0e59abb69a738d991d1d4b4d",  # LF
    "e9c65a75a305138d227656d82b916492bb5f5fec0aa99e166e702978bc76260d",  # CRLF
})
# Approved v2 originals from producer blob 7db94ff0 remain verifiable by the current
# producer. These hashes never authorize the code that performs verification.
O7_HISTORICAL_RECEIPT_HASHES = frozenset({
    "a218ee40f535315872168e8f2283c3c1301cc943b2333d79c0ba930f15ed3687",  # LF
    "85c53cf469c9924ddc3c54eeb3a3e3cd691c6c62afb3ccca0a1c40d8b2b86cbf",  # CRLF
})
O7_BASELINE_SHA256 = "d008abb77b1212c784f53067bbea867f6798ffec3d8b1b7851393611294c4e47"
REVIEWED_O4_PRODUCER_SHA256 = "dcdc663494dae05bb556a6dc5f1473e32fc1b000869782e49052049540dbf4ef"
O4_IMPORT_VERSION = "s04-s08-operational-evidence:1.6"
LEGACY_SCHEMA_VERSION = "s04-s08-operational-evidence:1.1"
SCHEMA_VERSION = "s04-s08-operational-evidence:1.2"
O8_IMPORT_VERSION = "s04-s08-operational-evidence:1.3"
# An O6 import (with or without an O8 pair) uses 1.4; 1.1-1.3 never carry one.
O6_IMPORT_VERSION = "s04-s08-operational-evidence:1.4"
# sha256 of tools/collect_o6_window.py as accepted at fb822590 (blob e61a1ce5).
REVIEWED_O6_PRODUCER_SHA256 = "a087a2e23f2e71f56cefe31a4a31a4af1b72788ac78a8110f0aa4c63f2efba45"
O6_TARGET_CLASS = "disposable_fixture"
O6_OPERATIONAL_STATUS = "NOT_REGISTERED"
# Any O9 import (alone or with O6 and/or O8) uses 1.5; 1.1-1.4 never carry one.
O9_IMPORT_VERSION = "s04-s08-operational-evidence:1.5"
# sha256 of tools/s08_o9_denial_probe_receipt.py: the 7dcd3c66 producer plus the
# schema 2 database-clock upper bound of the audit read.  Receipts of the
# 7dcd3c66 bytes (ac3a70e5...) are schema 1 and are refused before this check.
REVIEWED_O9_PRODUCER_SHA256 = "7ea0cb0b0dd6efcd76f1e90446bc5219f345f4f1afdb10c49fd8e72251f9093e"
O9_RECEIPT_SCHEMA = "s08-o9-denial-probe-receipt:2"
O9_LEGACY_RECEIPT_SCHEMA = "s08-o9-denial-probe-receipt:1"
O9_PRODUCER_MODULE = "tools.s08_o9_denial_probe_receipt"
O9_TARGET_CLASS = "disposable_fixture"
O9_SOURCE_KIND = "postgresql-o9-denial-probe-disposable-loopback"
O9_AUDIT_QUERY_SCOPE = "all_retained_audit_events"
O9_OPERATIONAL_STATUS = "NOT_REGISTERED"
O9_DATABASE_KEYS = ("databaseIdentitySha256", "databaseNameSha256", "databaseOid", "migrationHead")
CRITERIA_VERSION = "1.3.1"
CRITERIA_HEAD = "1efda4ed328599b8ca4165c6f5aaf7fbe21ca303"
CRITERIA_PATH = "docs/vault/30_Development/S04-DB_S08-DB_운영_판정_기준.md"
DEFAULT_OUT_DIR = REPO_ROOT / "docs/vault/30_Development/Evidence/s04-s08-operational"

REQUIRED_OBSERVATIONS = (
    "O1",
    "O2",
    "O3",
    "O4",
    "O5",
    "O6",
    "O7",
    "O8_PRIME",
    "O9",
    "O10",
    "O11",
    "O12",
    "O13",
)
C1_REASONS = frozenset(
    {
        "no_approved_before_attempt",
        "approval_expired",
        "approval_digest_mismatch",
        "cancelled_before_attempt",
    }
)
CANCEL_HISTORY_ACTION = "run.cancel.requested"
CANCEL_HISTORY_SOURCE = f"public.audit_events:{CANCEL_HISTORY_ACTION}"
CANCEL_HISTORY_BINDING_STATUS = "RECORDED_ONLY"


# C1 is intentionally public/core-only.  ``inv.approval_requests`` and every
# recovery-epoch field belong to the separate C1-K collector.
C1_SQL = """
WITH evaluated AS (
    SELECT ra.tenant_id,
           ra.attempt_id,
           ra.run_id,
           ra.started_at,
           CASE
             WHEN chosen.approval_id IS NULL THEN 'no_approved_before_attempt'
             WHEN chosen.expires_at <= ra.started_at THEN 'approval_expired'
             WHEN chosen.subject_sha256 <> w.spec_sha256 THEN 'approval_digest_mismatch'
             WHEN EXISTS (
                 SELECT 1
                   FROM public.audit_events ae
                  WHERE ae.tenant_id = ra.tenant_id
                    AND ae.target_type = 'run'
                    AND ae.target_id = ra.run_id
                    AND ae.action = 'run.cancel.requested'
                    AND ae.occurred_at <= ra.started_at
             ) THEN 'cancelled_before_attempt'
             ELSE NULL
           END AS violation_reason
      FROM public.run_attempts ra
      JOIN public.runs r
        ON r.tenant_id = ra.tenant_id AND r.run_id = ra.run_id
      JOIN public.workloads w
        ON w.tenant_id = r.tenant_id AND w.workload_id = r.workload_id
      LEFT JOIN LATERAL (
          SELECT a.approval_id, a.expires_at, a.subject_sha256
            FROM public.approvals a
           WHERE a.tenant_id = ra.tenant_id
             AND a.run_id = ra.run_id
             AND a.decision = 'approved'
             AND a.decided_at <= ra.started_at
           ORDER BY a.decided_at DESC, a.approval_id DESC
           LIMIT 1
      ) chosen ON true
)
SELECT count(*)::bigint AS attempt_count,
       count(*) FILTER (WHERE violation_reason IS NULL)::bigint AS valid_count,
       count(*) FILTER (WHERE violation_reason IS NOT NULL)::bigint AS violation_count,
       count(*) FILTER (WHERE violation_reason = 'no_approved_before_attempt')::bigint
           AS no_approved_before_attempt,
       count(*) FILTER (WHERE violation_reason = 'approval_expired')::bigint
           AS approval_expired,
       count(*) FILTER (WHERE violation_reason = 'approval_digest_mismatch')::bigint
           AS approval_digest_mismatch,
       count(*) FILTER (WHERE violation_reason = 'cancelled_before_attempt')::bigint
           AS cancelled_before_attempt
  FROM evaluated
"""

#: Matches ``interval '10 minutes'`` in OUTBOX_SQL's stale_pending_count.
STALE_PENDING_SECONDS = 600

OUTBOX_SQL = """
SELECT count(*)::bigint AS event_count,
       count(*) FILTER (WHERE status = 'published')::bigint AS published_count,
       count(*) FILTER (WHERE status = 'failed')::bigint AS failed_count,
       count(*) FILTER (
           WHERE status = 'pending' AND created_at < %(finished_at)s - interval '10 minutes'
       )::bigint AS stale_pending_count,
       coalesce(max(publish_attempts), 0)::bigint AS max_publish_attempts
  FROM public.outbox_events
 WHERE created_at >= %(started_at)s
   AND created_at <= %(finished_at)s
"""


def evaluate_c1_summary(summary: dict[str, int]) -> dict[str, Any]:
    """Turn aggregate C1 SQL counts into a fail-closed O3 observation."""
    attempt_count = int(summary.get("attempt_count", 0))
    violation_count = int(summary.get("violation_count", 0))
    valid_count = int(summary.get("valid_count", 0))
    reasons = {reason: int(summary.get(reason, 0)) for reason in sorted(C1_REASONS)}
    if min(attempt_count, valid_count, violation_count, *reasons.values()) < 0:
        raise ValueError("C1 counts cannot be negative")
    if valid_count + violation_count != attempt_count:
        raise ValueError("C1 count identity does not hold")
    if sum(reasons.values()) != violation_count:
        raise ValueError("C1 violation reasons do not sum to violation_count")
    metrics = {
        "attemptCount": attempt_count,
        "validCount": valid_count,
        "violationCount": violation_count,
        "violationsByReason": reasons,
        "cancelHistorySource": CANCEL_HISTORY_SOURCE,
        "cancelHistoryBindingStatus": CANCEL_HISTORY_BINDING_STATUS,
    }
    if attempt_count == 0:
        return {
            "status": "NOT_OBSERVED",
            "reason": "no core run_attempts rows were present; safety was not exercised",
            "metrics": metrics,
        }
    if violation_count:
        return {
            "status": "MEASURED_FAIL",
            "reason": "one or more attempts violated the core C1 approval boundary",
            "metrics": metrics,
        }
    return {
        "status": "RECORDED_ONLY",
        "reason": (
            "approval, digest and exact cancel-audit predicates were clean, but the "
            "producer deployment identity and observation window are not bound"
        ),
        "metrics": metrics,
    }


_OUTBOX_COUNTS = {
    "eventCount": "event_count",
    "publishedCount": "published_count",
    "failedCount": "failed_count",
    "stalePendingCount": "stale_pending_count",
    "maxPublishAttempts": "max_publish_attempts",
}


def evaluate_outbox_summary(summary: dict[str, int] | None) -> dict[str, Any]:
    """Record O1 without treating DB rows as deployed publisher evidence.

    A failed or stale row is a directly observed failure. A clean aggregate is
    reference-only until a publisher/consumer deployment identity is bound;
    the criteria document explicitly lists that producer as preceding O1.
    """
    if summary is None:
        return {
            "status": "NOT_OBSERVED",
            "reason": "no explicit observation window was supplied",
            "metrics": None,
        }
    metrics = {field: int(summary.get(column, 0)) for field, column in _OUTBOX_COUNTS.items()}
    if any(value < 0 for value in metrics.values()):
        raise ValueError("outbox counts cannot be negative")
    classified = metrics["publishedCount"] + metrics["failedCount"] + metrics["stalePendingCount"]
    if classified > metrics["eventCount"]:
        raise ValueError("disjoint outbox status counts exceed eventCount")
    if metrics["eventCount"] == 0 and metrics["maxPublishAttempts"] != 0:
        raise ValueError("empty outbox cannot have publish attempts")
    if metrics["eventCount"] == 0:
        return {
            "status": "NOT_OBSERVED",
            "reason": "the observation window contained no outbox events",
            "metrics": metrics,
        }
    if metrics["failedCount"] or metrics["stalePendingCount"]:
        return {
            "status": "MEASURED_FAIL",
            "reason": "failed or older-than-10-minute pending outbox rows were observed",
            "metrics": metrics,
        }
    if metrics["publishedCount"] < 100:
        return {
            "status": "NOT_OBSERVED",
            "reason": "published denominator is below the preregistered 100-event minimum",
            "metrics": metrics,
        }
    return {
        "status": "RECORDED_ONLY",
        "reason": "clean DB aggregate is reference-only until publisher and consumer deployment identity is bound",
        "metrics": metrics,
    }


def default_unobserved() -> dict[str, dict[str, Any]]:
    """Every unbound safety claim is explicit; none is silently assumed true."""
    return {
        "O2": {
            "status": "NOT_OBSERVED",
            "reason": "broker redelivery and E1 effect identity input absent",
        },
        "O4": {
            "status": "NOT_OBSERVED",
            "reason": "independent request fingerprint producer is not deployed",
        },
        "O5": {
            "status": "BLOCKED_EXTERNAL",
            "reason": "physical Node resume evidence G-19/G-24 absent",
        },
        "O6": {
            "status": "NOT_REGISTERED",
            "reason": "no window-bound evidence reconciles failed outbox rows with audited command dispositions",
        },
        "O7": {
            "status": "NOT_OBSERVED",
            "reason": "collect_rls_evidence output is not bound to this snapshot",
        },
        "O8": {
            "status": "NOT_OBSERVED",
            "reason": "two-point audit/grant snapshots were not supplied; O8 is record-only",
        },
        "O8_PRIME": {
            "status": "NOT_REGISTERED",
            "reason": "continuous DB audit/change-feed integrity source is absent",
        },
        "O9": {
            "status": "NOT_REGISTERED",
            "reason": "no operational probe evidence matches each denial response trace ID to exactly one denial audit row",
        },
        "O10": {
            "status": "NOT_REGISTERED",
            "reason": "D1 retention and D5 deletion executor are undecided",
        },
        "O11": {
            "status": "BLOCKED_EXTERNAL",
            "reason": "operational backup G-21 and D6 RPO/RTO declaration absent",
        },
        "O12": {
            "status": "BLOCKED_EXTERNAL",
            "reason": "Tier-A PITR/off-device drill G-22 remains deferred",
        },
        "O13": {
            "status": "BLOCKED_EXTERNAL",
            "reason": "product GC cycle and G-20 pin evidence absent",
        },
    }


def collect_database(dsn: str, *, window_start: dt.datetime | None = None) -> dict[str, Any]:
    """Read one target DB in a repeatable-read, read-only transaction."""
    import psycopg
    from psycopg.rows import dict_row

    dsn = normalise_dsn(dsn)
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as conn:
        # Read on the same database clock before the snapshot exists: this
        # autocommit statement has returned before the transaction below is
        # begun, and its first query (the identity read) acquires the snapshot.
        lower_bound = conn.execute("SELECT clock_timestamp() AS value").fetchone()["value"]
        conn.autocommit = False
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        identity = _database_identity(conn)
        started_at = conn.execute("SELECT clock_timestamp() AS value").fetchone()["value"]
        c1_summary = dict(conn.execute(C1_SQL).fetchone())
        finished_at = conn.execute("SELECT clock_timestamp() AS value").fetchone()["value"]
        outbox_summary = None
        if window_start is not None:
            outbox_summary = dict(
                conn.execute(
                    OUTBOX_SQL,
                    {"started_at": window_start, "finished_at": finished_at},
                ).fetchone()
            )
        conn.rollback()
    return {
        "identity": identity,
        "snapshotLowerBoundAt": o6.utc(lower_bound),
        "sourceStartedAt": _iso(started_at),
        "sourceFinishedAt": _iso(finished_at),
        "windowStartedAt": _iso(window_start) if window_start else None,
        "c1": c1_summary,
        "outbox": outbox_summary,
    }


@dataclass(frozen=True)
class O7Import:
    receipt: dict[str, Any]
    tenant: str
    window_start: str
    window_end: str

    def check_receipt(self) -> dict[str, Any]:
        from tools import collect_rls_evidence as producer

        receipt = self.receipt
        if receipt.get("schemaVersion") != producer.O7_SCHEMA_VERSION:
            raise ValueError("O7 import requires a v2 frozen-snapshot receipt")
        if collector_sha256(producer.__file__) not in O7_PRODUCER_HASHES:
            raise ValueError("O7 verifier differs from the reviewed source")
        if receipt["provenance"]["collectorSha256"] not in O7_PRODUCER_HASHES | O7_HISTORICAL_RECEIPT_HASHES:
            raise ValueError("O7 producer differs from the reviewed source")
        producer.validate_o7_receipt(receipt)
        source = receipt["source"]
        if receipt["provenance"]["baselineSha256"] != O7_BASELINE_SHA256:
            raise ValueError("O7 baseline differs from the reviewed policy")
        if str(UUID(self.tenant)) != self.tenant or sha256_text(self.tenant) != source["tenants"]["tenantASha256"]:
            raise ValueError("O7 tenant scope differs from the receipt")
        if (self.window_start, self.window_end) != (source["snapshotLowerBoundAt"], source["databaseUpperBoundAt"]):
            raise ValueError("O7 snapshot window differs from the receipt")
        row = producer.o7_outcome(receipt["observation"], target_class=source["targetClass"],
                                  tenant_guc_defaults=source["tenantGucDefaults"], baseline=source["baseline"])
        if input_binding_sha256(row) != input_binding_sha256(receipt["observations"]["O7"]):
            raise ValueError("O7 producer row differs from the original observations")
        return row

    def compare(self, database: dict[str, Any], lower_bound: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        original = self.check_receipt()
        source = self.receipt["source"]
        observed = source["database"]
        if any(observed[key] != database.get(key) for key in O9_DATABASE_KEYS):
            raise ValueError("O7 receipt database differs from collector database")
        if o6.timestamp(self.window_end) >= o6.timestamp(lower_bound):
            raise ValueError("O7 protected read must finish before the collector snapshot")
        # Keep table names, per-role probe details and raw findings in the original.
        row = {key: original[key] for key in ("status", "metrics", "readers", "targetClass",
                                              "recordOnly", "operationalStatus")}
        row["reason"] = "disposable O7 reader observations; operational O7 remains NOT_OBSERVED"
        binding = {
            "receiptSha256": input_binding_sha256(self.receipt),
            "receiptBindingSha256": source["inputBindingSha256"],
            "producerCommit": self.receipt["codeSha"],
            "producerSha256": self.receipt["provenance"]["collectorSha256"],
            "tenantSha256": source["tenants"]["tenantASha256"],
            "snapshotLowerBoundAt": self.window_start, "databaseUpperBoundAt": self.window_end,
            "snapshotSha256": observed["snapshotSha256"], "transactionSha256": source["transactionSha256"],
            "catalogueSha256": source["catalogueSha256"],
        }
        return row, binding


@dataclass(frozen=True)
class O4Import:
    receipt: dict[str, Any]
    database_name: str
    tenant: str
    window_start: str
    window_end: str

    def check_receipt(self) -> None:
        from tools import s04_o4_window_receipt as producer

        receipt = self.receipt
        # The producer hashes repository bytes after newline normalization.
        local_hash = sha256_text(Path(producer.__file__).read_text(encoding="utf-8"))
        if local_hash != REVIEWED_O4_PRODUCER_SHA256 or receipt.get("producerSha256") != local_hash:
            raise ValueError("O4 producer differs from the reviewed source")
        producer.validate(receipt)
        if not re.fullmatch(r"inv_backend_test_[0-9a-f]{32}", self.database_name):
            raise ValueError("O4 requires an explicit disposable database name")
        if sha256_text(json.dumps(self.database_name)) != receipt["databaseSha256"]:
            raise ValueError("O4 database name differs from the receipt")
        if (self.tenant, self.window_start, self.window_end) != (receipt["tenant"], receipt["start"], receipt["end"]):
            raise ValueError("O4 tenant or fixture window differs from the receipt")

    def compare(self, database: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        self.check_receipt()
        if sha256_text(self.database_name) != database["databaseNameSha256"]:
            raise ValueError("O4 database name differs from the collector snapshot")
        receipt = self.receipt
        metrics = dict(receipt["counts"])
        # The producer keeps the exact documented problem code per request.
        # Disclose the breakdown without importing keys, bodies or responses.
        backed = set()
        reasons = {"RES-0004": 0, "VAL-PATH-UNSAFE": 0}
        for request in receipt["requests"]:
            if request["firstLedger"]:
                backed.add(request["key"])
            if request["key"] not in backed and request["clientRejection"]:
                reasons[request["clientRejection"]] += 1
        row = {
            "status": "MEASURED_FAIL" if receipt["status"] == "FAIL" else receipt["status"],
            "reason": "disposable contribution request window; operational O4 remains NOT_OBSERVED",
            "recordOnly": True, "operationalStatus": "NOT_OBSERVED",
            "metrics": metrics, "unbackedClientRejectionsByCode": reasons,
        }
        binding = {
            "receiptSha256": input_binding_sha256(receipt),
            "receiptBindingSha256": receipt["inputBindingSha256"],
            "producerCommit": receipt["codeSha"], "producerSha256": receipt["producerSha256"],
            "targetClass": receipt["target"], "route": receipt["route"],
            "tenantSha256": sha256_text(self.tenant), "databaseNameSha256": sha256_text(self.database_name),
            "databaseScope": "name_only", "clock": "fixture",
            "window": {"start": self.window_start, "end": self.window_end, "includeStart": True, "includeEnd": False},
        }
        return row, binding


@dataclass(frozen=True)
class O8Import:
    start: dict[str, Any]
    end: dict[str, Any]
    window_start: str
    window_end: str

    def compare(self, database: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        # Validate the complete capture shapes before interpreting their metadata.
        if self.start is None or self.end is None:
            raise ValueError("O8 import requires both captures")
        row = o8.evaluate(self.start, self.end)
        digest = collector_sha256(o8.__file__)
        binding = {"targetClass": "disposable"}
        for side, capture, expected in (
            ("start", self.start, self.window_start),
            ("end", self.end, self.window_end),
        ):
            if capture["collectorSha256"] != digest:
                raise ValueError("unexpected O8 capture producer")
            for key in ("databaseIdentitySha256", "databaseNameSha256", "databaseOid"):
                if capture["database"][key] != database.get(key):
                    raise ValueError("O8 capture database differs from collector database")
            if not isinstance(expected, str) or expected != capture["snapshotTakenAt"]:
                raise ValueError("O8 window must match the explicit UTC microsecond endpoints")
            binding[side] = {
                "captureSha256": input_binding_sha256(capture),
                "snapshotTakenAt": expected,
            }
        return row, binding


def o6_outcome(summary: dict[str, Any]) -> dict[str, Any]:
    """The O6 row, determined entirely by a revalidated producer summary.

    Raw transitions are counted by exit time: every update or deletion that
    moved a failed row out of failed inside the window without an audited
    requeue (T9 break-glass).  That population is independent of the entry
    cohort, so a row that entered failed before the window (carryover) or was
    moved after an audited discard (after_discard) is a failure too.  Those two
    are overlapping subsets of updates + deletions and are never added to it.
    Audited credit stays in its own metric and the later raw transition is
    disclosed beside it.  Coverage gaps can only hide transitions, never create
    one, so a raw transition fails even when coverage is incomplete.  An
    undisposed episode is a failure only in a complete window, because a
    disabled capture trigger can hide its exit.  Missing audits always make
    coverage incomplete.  The text is generated here so a stored reason is
    checked verbatim.
    """
    complete = summary["coverage_complete"]
    exits = summary["raw_exits_by_exit_time"]
    transitions = exits["updates"] + exits["deletions"]
    metrics = {key: summary[key] for key in sorted(o6.COUNTS)}
    metrics["rawExitsByExitTime"] = dict(exits)
    metrics["rawTransitions"] = transitions
    metrics["coverageStart"] = summary["coverage_start"]
    result: dict[str, Any] = {
        "recordOnly": True,
        "targetClass": O6_TARGET_CLASS,
        "operationalStatus": O6_OPERATIONAL_STATUS,
        "coverageComplete": complete,
        "metrics": metrics,
    }
    problems = []
    if transitions:
        problems.append(
            f"{transitions} raw transitions moved failed rows without an audited requeue "
            f"({exits['updates']} updates, {exits['deletions']} deletions; "
            f"{exits['carryover']} entered failed before the window, "
            f"{exits['after_discard']} followed an audited discard; "
            f"{summary['credited']} audited credits kept)"
        )
    if complete and summary["unresolved"]:
        problems.append(
            f"{summary['unresolved']} failed episodes were undisposed at the window end"
        )
    incomplete = (
        f"disposable window coverage incomplete ({summary['missing_audits']} missing audits, "
        f"coverage from {summary['coverage_start']})"
    )
    limit = f"operational O6 remains {O6_OPERATIONAL_STATUS}"
    if problems:
        parts = problems + ([] if complete else [incomplete])
        return {"status": "MEASURED_FAIL", "reason": "; ".join(parts + [limit]), **result}
    if not complete:
        return {"status": "NOT_OBSERVED", "reason": f"{incomplete}; {limit}", **result}
    reason = (
        f"disposable fixture window: {summary['credited']} of {summary['episodes']} failed "
        f"episodes closed by audited commands for one bound tenant; {limit}"
    )
    return {"status": "RECORDED_ONLY", "reason": reason, **result}


@dataclass(frozen=True)
class O6Import:
    """One original O6 producer receipt and the inputs it must be bound to."""

    receipt: dict[str, Any]
    tenant: str
    window_start: str
    window_end: str
    include_start: bool

    def check_receipt(self) -> dict[str, Any]:
        """Revalidate the receipt and its tenant/window without any database."""
        try:
            o6.validate(self.receipt)
        except Exception as exc:
            raise ValueError("O6 receipt failed producer revalidation") from exc
        receipt = self.receipt
        if receipt["producerSha256"] != REVIEWED_O6_PRODUCER_SHA256:
            raise ValueError("O6 receipt was not produced by the reviewed producer")
        if type(self.tenant) is not str:
            raise ValueError("O6 import requires the receipt tenant")
        try:
            tenant = str(UUID(self.tenant))
        except ValueError as exc:
            raise ValueError("O6 tenant must be a UUID") from exc
        if sha256_text(tenant) != receipt["tenantSha256"]:
            raise ValueError("O6 receipt tenant differs from the supplied tenant")
        window = {
            "start": self.window_start,
            "end": self.window_end,
            "includeStart": self.include_start,
        }
        if type(self.include_start) is not bool or window != receipt["window"]:
            raise ValueError(
                "O6 window must match the explicit UTC microsecond endpoints and left inclusion"
            )
        return window

    def compare(
        self, database: dict[str, Any], lower_bound: Any
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        window = self.check_receipt()
        receipt = self.receipt
        for key in ("databaseIdentitySha256", "databaseNameSha256", "databaseOid"):
            if receipt["database"][key] != database.get(key):
                raise ValueError("O6 receipt database differs from collector database")
        # Both instants are microsecond clock_timestamp() values of the bound
        # database.  The lower bound precedes snapshot acquisition, so a receipt
        # completed after it cannot have been read before the snapshot.
        try:
            bound = o6.timestamp(lower_bound)
        except ValueError as exc:
            raise ValueError(
                "source.snapshotLowerBoundAt must be a UTC microsecond timestamp"
            ) from exc
        if o6.timestamp(receipt["finishedAt"]) > bound:
            raise ValueError("O6 receipt finished after the collector snapshot lower bound")
        binding = {
            "targetClass": O6_TARGET_CLASS,
            "receiptSha256": input_binding_sha256(receipt),
            "receiptBindingSha256": receipt["bindingSha256"],
            "producerCommit": receipt["producerCommit"],
            "producerSha256": receipt["producerSha256"],
            "tenantSha256": receipt["tenantSha256"],
            "window": window,
            "observedFrom": receipt["startedAt"],
            "observedUntil": receipt["finishedAt"],
        }
        return o6_outcome(receipt["summary"]), binding


def _o9_producer():
    """Load the reviewed O9 producer only when an O9 receipt is supplied.

    Importing it pulls in the application package, which collector runs
    without an O9 import never need.  A local producer whose bytes differ from
    the reviewed one is refused, so revalidation always uses the reviewed rules.
    """
    import importlib

    module = importlib.import_module(O9_PRODUCER_MODULE)
    if collector_sha256(module.__file__) != REVIEWED_O9_PRODUCER_SHA256:
        raise ValueError("local O9 producer differs from the reviewed producer")
    return module


def o9_outcome(receipt_row: dict[str, Any], c1_row: dict[str, Any]) -> dict[str, Any]:
    """The O9 row: a revalidated disposable probe receipt plus this snapshot's C1.

    The O9 threshold has two halves: every denial trace matches exactly one
    deny audit row, and C1 has zero violations.  The probe half comes only from
    the receipt; the C1 half only from the O3 row of the collector's own
    snapshot.  A failure of either half is kept as MEASURED_FAIL.  A half that
    was not exercised (no captured probes, or no core run attempts) makes the
    row NOT_OBSERVED.  A matched probe with C1-clean attempts is RECORDED_ONLY,
    because neither half is bound to a deployed producer.  MEASURED_PASS is
    never produced.  The text is generated here so a stored reason is checked
    verbatim.
    """
    receipt_status = receipt_row["status"]
    if receipt_status not in ("MEASURED_FAIL", "NOT_OBSERVED", "RECORDED_ONLY"):
        raise ValueError("O9 receipt status is outside the producer vocabulary")
    c1_status = c1_row["status"]
    if c1_status not in ("MEASURED_FAIL", "NOT_OBSERVED", "RECORDED_ONLY"):
        raise ValueError("O3 status is outside the C1 vocabulary")
    metrics = dict(receipt_row["metrics"])
    attempts = c1_row["metrics"]["attemptCount"]
    violations = c1_row["metrics"]["violationCount"]
    result: dict[str, Any] = {
        "recordOnly": True,
        "targetClass": O9_TARGET_CLASS,
        "operationalStatus": O9_OPERATIONAL_STATUS,
        "probeMatchPassed": receipt_row["probeMatchPassed"],
        "receiptStatus": receipt_status,
        "metrics": metrics,
        "c1": {"status": c1_status, "attemptCount": attempts, "violationCount": violations},
    }
    limit = f"operational O9 remains {O9_OPERATIONAL_STATUS}"
    problems = []
    if receipt_status == "MEASURED_FAIL":
        problems.append(f"disposable denial probe failed: {receipt_row['reason']}")
    if c1_status == "MEASURED_FAIL":
        problems.append(
            f"{violations} of {attempts} core run attempts violated C1 in the collector snapshot"
        )
    if problems:
        return {"status": "MEASURED_FAIL", "reason": "; ".join(problems + [limit]), **result}
    unexercised = []
    if receipt_status == "NOT_OBSERVED":
        unexercised.append("the disposable denial probe captured no responses")
    if c1_status == "NOT_OBSERVED":
        unexercised.append(
            "no core run_attempts rows were present in the collector snapshot, so C1 was "
            "not exercised"
        )
    if unexercised:
        return {"status": "NOT_OBSERVED", "reason": "; ".join(unexercised + [limit]), **result}
    reason = (
        f"disposable fixture: {metrics['matchedProbeCount']} denial traces each matched one "
        f"deny audit row and {attempts} core run attempts were C1-clean in the collector "
        f"snapshot; no deployed producer is bound; {limit}"
    )
    return {"status": "RECORDED_ONLY", "reason": reason, **result}


def _window(start: Any, end: Any, name: str) -> dict[str, str]:
    for value in (start, end):
        if type(value) is not str or not o6.TIME.fullmatch(value):
            raise ValueError(
                f"O9 {name} endpoints must be UTC timestamps with six fractional digits"
            )
    return {"startedAt": start, "finishedAt": end}


@dataclass(frozen=True)
class O9Import:
    """One original O9 producer receipt and the windows it must be bound to."""

    receipt: dict[str, Any]
    audit_window_start: str
    audit_window_end: str
    probe_window_start: str | None = None
    probe_window_end: str | None = None

    def check_receipt(self) -> dict[str, Any]:
        """Revalidate the receipt, its scope and its windows without any database."""
        producer = _o9_producer()
        try:
            producer.validate_receipt(self.receipt)
        except Exception as exc:
            raise ValueError("O9 receipt failed producer revalidation") from exc
        receipt = self.receipt
        if receipt["schemaVersion"] == O9_LEGACY_RECEIPT_SCHEMA:
            raise ValueError(
                "O9 receipt schema 1 has no database-clock upper bound for its audit read: "
                "its observedAt is a whole second sampled before the read finished and its "
                "audit window is the producer host's clock, so its order against the "
                "collector snapshot cannot be established"
            )
        if receipt["schemaVersion"] != O9_RECEIPT_SCHEMA:
            raise ValueError("O9 receipt schema is not the reviewed producer schema")
        if receipt["provenance"]["collectorSha256"] != REVIEWED_O9_PRODUCER_SHA256:
            raise ValueError("O9 receipt was not produced by the reviewed producer")
        if receipt["criteria"] != {
            "version": CRITERIA_VERSION,
            "sourceHead": CRITERIA_HEAD,
            "path": CRITERIA_PATH,
        }:
            raise ValueError("O9 receipt criteria differ from the collector criteria")
        source = receipt["source"]
        if (
            source["kind"] != O9_SOURCE_KIND
            or source["targetClass"] != O9_TARGET_CLASS
            or source["auditQueryScope"] != O9_AUDIT_QUERY_SCOPE
        ):
            raise ValueError("O9 receipt scope is not the disposable all-retained-audit probe")
        audit = _window(self.audit_window_start, self.audit_window_end, "audit snapshot window")
        if audit != source["auditSnapshotWindow"]:
            raise ValueError("O9 audit snapshot window must match the explicit endpoints")
        if self.probe_window_start is None and self.probe_window_end is None:
            probe = None
        else:
            probe = _window(self.probe_window_start, self.probe_window_end, "probe window")
        if probe != source["probeWindow"]:
            raise ValueError(
                "O9 probe window must match the explicit endpoints, or be absent exactly "
                "when the receipt has none"
            )
        return {"probeWindow": probe, "auditSnapshotWindow": audit}

    def compare(
        self, database: dict[str, Any], lower_bound: Any, c1_row: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        windows = self.check_receipt()
        receipt = self.receipt
        probed = receipt["source"]["database"]
        for key in O9_DATABASE_KEYS:
            if probed[key] != database.get(key):
                raise ValueError("O9 receipt database differs from collector database")
        try:
            bound = o6.timestamp(lower_bound)
        except ValueError as exc:
            raise ValueError(
                "source.snapshotLowerBoundAt must be a UTC microsecond timestamp"
            ) from exc
        # Both are microsecond clock_timestamp() values of the bound database:
        # the upper bound was read after the audit rows were fetched, the lower
        # bound before this collector's snapshot was acquired.  Only a strictly
        # earlier upper bound orders the audit read before the snapshot; the
        # host-clock audit window is not compared, because it is another clock.
        upper = o6.timestamp(receipt["source"]["auditDatabaseUpperBoundAt"])
        if upper >= bound:
            raise ValueError(
                "O9 audit read did not finish before the collector snapshot lower bound "
                "on the database clock"
            )
        binding = {
            "targetClass": O9_TARGET_CLASS,
            "sourceKind": O9_SOURCE_KIND,
            "auditQueryScope": O9_AUDIT_QUERY_SCOPE,
            "receiptSha256": input_binding_sha256(receipt),
            "receiptBindingSha256": receipt["source"]["inputBindingSha256"],
            "producerCommit": receipt["codeSha"],
            "producerSha256": receipt["provenance"]["collectorSha256"],
            "probeWindow": windows["probeWindow"],
            "auditSnapshotWindow": windows["auditSnapshotWindow"],
            "auditObservedAt": probed["observedAt"],
            "auditDatabaseUpperBoundAt": receipt["source"]["auditDatabaseUpperBoundAt"],
        }
        return o9_outcome(receipt["observations"]["O9"], c1_row), binding


def build_evidence(
    *,
    database: dict[str, Any],
    provenance: dict[str, Any],
    source_env: str,
    o7_import: O7Import | None = None,
    o4_import: O4Import | None = None,
    o8_import: O8Import | None = None,
    o6_import: O6Import | None = None,
    o9_import: O9Import | None = None,
) -> dict[str, Any]:
    observations = default_unobserved()
    observations["O1"] = evaluate_outbox_summary(database.get("outbox"))
    observations["O3"] = evaluate_c1_summary(database["c1"])
    o7_binding = o4_binding = o8_binding = o6_binding = o9_binding = None
    if o7_import is not None:
        observations["O7"], o7_binding = o7_import.compare(database["identity"], database.get("snapshotLowerBoundAt"))
    if o4_import is not None:
        observations["O4"], o4_binding = o4_import.compare(database["identity"])
    if o8_import is not None:
        observations["O8"], o8_binding = o8_import.compare(database["identity"])
    if o6_import is not None:
        observations["O6"], o6_binding = o6_import.compare(
            database["identity"], database.get("snapshotLowerBoundAt")
        )
    if o9_import is not None:
        observations["O9"], o9_binding = o9_import.compare(
            database["identity"], database.get("snapshotLowerBoundAt"), observations["O3"]
        )
    verdict = _overall_verdict(observations, REQUIRED_OBSERVATIONS)
    collector_sha = collector_sha256(__file__)
    evidence = {
        "schemaVersion": _schema_for(
            o8_import is not None, o6_import is not None, o9_import is not None, o4_import is not None, o7_import is not None
        ),
        "taskIds": ["S04-DB", "S08-DB"],
        "criteria": {
            "version": CRITERIA_VERSION,
            "sourceHead": CRITERIA_HEAD,
            "path": CRITERIA_PATH,
        },
        "acceptanceClaim": verdict == "PASS",
        "verdict": verdict,
        "codeSha": provenance.get("commit_sha"),
        "provenance": {
            "branch": provenance.get("branch"),
            "workingTreeClean": provenance.get("working_tree_clean_status"),
            "contentClean": provenance.get("content_clean_diff"),
            "executor": provenance.get("executor"),
            "collectorSha256": collector_sha,
        },
        "source": {
            "kind": SOURCE_KIND,
            "dsnEnvironment": source_env,
            "sourceStartedAt": database["sourceStartedAt"],
            "sourceFinishedAt": database["sourceFinishedAt"],
            "windowStartedAt": database.get("windowStartedAt"),
            "database": database["identity"],
        },
        "observations": observations,
        "excludedBoundaries": {
            "C1-K": {
                "status": "NOT_OBSERVED",
                "reason": "kernel inv.approval_requests recovery_epoch/bound_run_version is a separate collector contract",
            }
        },
    }
    if o7_binding is not None:
        evidence["source"]["o7Import"] = o7_binding
    if o4_binding is not None:
        evidence["source"]["o4Import"] = o4_binding
    if o8_binding is not None:
        evidence["source"]["o8Import"] = o8_binding
    if o6_binding is not None:
        evidence["source"]["o6Import"] = o6_binding
    if o9_binding is not None:
        evidence["source"]["o9Import"] = o9_binding
    if o6_binding is not None or o9_binding is not None or o7_binding is not None:
        # Chronology-bound imports carry it; schemas 1.1-1.3 keep their exact shape.
        evidence["source"]["snapshotLowerBoundAt"] = database["snapshotLowerBoundAt"]
    evidence["source"]["inputBindingSha256"] = _input_digest(evidence)
    validate_evidence(evidence, o7_import=o7_import, o4_import=o4_import, o8_import=o8_import, o6_import=o6_import, o9_import=o9_import)
    return evidence


def _schema_for(o8_imported: bool, o6_imported: bool, o9_imported: bool = False, o4_imported: bool = False,
                o7_imported: bool = False) -> str:
    if o7_imported:
        return O7_IMPORT_VERSION
    if o4_imported:
        return O4_IMPORT_VERSION
    if o9_imported:
        return O9_IMPORT_VERSION
    if o6_imported:
        return O6_IMPORT_VERSION
    return O8_IMPORT_VERSION if o8_imported else SCHEMA_VERSION


# Criteria with no measurement source in this collector.  Every collector
# revision, 0d37a610 through 19c095c7, built them only from
# ``default_unobserved()`` (``build_evidence`` overwrites O1 and O3 alone), so
# every genuine row is exactly that entry: ``status`` and ``reason`` only, text
# unchanged since the first revision.  Anything else, such as another status,
# a ``metrics`` object or an edited reason claiming a result, is fabricated.
#   O2  broker redelivery / E1 effect identity    O4  request fingerprint producer
#   O5  physical Node resume (G-19/G-24)          O6  audited disposition command
#   O7  collect_rls_evidence output, not bound    O8  two-point snapshots, not read
#   O8' continuous audit/change-feed source       O9  traceId denial probe
#   O10 D1 retention / D5 deletion executor       O11 backup G-21, D6 RPO/RTO
#   O12 PITR/off-device drill G-22                O13 product GC cycle, G-20 pins
# O7 is measured by tools/collect_rls_evidence.py in its own receipt; nothing
# here runs or binds that output to this snapshot.  O8 is record-only under the
# criteria (never done evidence, so never MEASURED_PASS) and is not required,
# and its placeholder stays pinned unless the optional capture pair is supplied.
# O6 likewise stays pinned unless one original disposable O6 receipt is supplied;
# its imported row is record-only and operational O6 stays NOT_REGISTERED.
# O9 stays pinned unless one original disposable O9 probe receipt is supplied;
# its imported row is record-only and operational O9 stays NOT_REGISTERED.
UNSOURCED_OBSERVATIONS = (
    "O2",
    "O4",
    "O5",
    "O6",
    "O7",
    "O8",
    "O8_PRIME",
    "O9",
    "O10",
    "O11",
    "O12",
    "O13",
)

# Producer shapes for the source block, unchanged since the first collector
# revision: one source kind, the two DSN environment names the CLI accepts,
# and UTC second-precision timestamps written by ``iso()``.
SOURCE_KIND = "core-postgresql"
DSN_ENVIRONMENTS = ("INV_AUDIT_DSN", "INV_TEST_DATABASE_URL")
_PRODUCER_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _require_object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    return value


def _producer_timestamp(value: Any, name: str) -> dt.datetime:
    if type(value) is not str or not _PRODUCER_TIMESTAMP.fullmatch(value):
        raise ValueError(f"{name} must be a UTC timestamp YYYY-MM-DDTHH:MM:SSZ")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid calendar timestamp") from exc


def _require_containers(evidence: Any) -> None:
    """Reject malformed containers with ValueError before any field is read.

    The shared checks call ``.get`` on these values, so a list, string or
    number in their place would otherwise escape as AttributeError/TypeError
    (or KeyError while rendering) instead of a clean validation failure.
    """

    _require_object(evidence, "evidence")
    observations = _require_object(evidence.get("observations"), "observations")
    for key, item in observations.items():
        _require_object(item, f"observation {key}")
        if type(item.get("status")) is not str or type(item.get("reason")) is not str:
            raise ValueError(f"observation {key} requires string status and reason")
    _require_object(evidence.get("provenance"), "provenance")
    source = _require_object(evidence.get("source"), "source")
    database = _require_object(source.get("database"), "source.database")
    if source.get("kind") != SOURCE_KIND:
        raise ValueError(f"source.kind must be {SOURCE_KIND}")
    if (
        type(source.get("dsnEnvironment")) is not str
        or source["dsnEnvironment"] not in DSN_ENVIRONMENTS
    ):
        raise ValueError(f"source.dsnEnvironment must be one of {', '.join(DSN_ENVIRONMENTS)}")
    for name in ("sourceStartedAt", "sourceFinishedAt"):
        _producer_timestamp(source.get(name), f"source.{name}")
    # Rendered verbatim; the producer writes the alembic head or None.
    if "migrationHead" not in database or not (
        database["migrationHead"] is None or type(database["migrationHead"]) is str
    ):
        raise ValueError("source.database.migrationHead must be a string or null")
    boundaries = _require_object(evidence.get("excludedBoundaries"), "excludedBoundaries")
    _require_object(boundaries.get("C1-K"), "excludedBoundaries.C1-K")
    o3 = _require_object(observations.get("O3"), "observation O3")
    _require_object(o3.get("metrics"), "observation O3 metrics")


def _count(metrics: dict[str, Any], field: str) -> int:
    value = metrics.get(field)
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")
    return value


def _validate_measured_rows(observations: dict[str, Any]) -> None:
    # Reuse the producer's count identities, thresholds, reasons and binding
    # disclosures. Serialized JSON counts must not be coerced or defaulted.
    o1 = _require_object(observations.get("O1"), "observation O1")
    metrics = o1.get("metrics")
    outbox = None
    if metrics is not None:
        metrics = _require_object(metrics, "O1 metrics")
        outbox = {column: _count(metrics, field) for field, column in _OUTBOX_COUNTS.items()}
    if o1 != evaluate_outbox_summary(outbox):
        raise ValueError("O1 must match the outbox counts and their supported status and reason")

    o3 = observations["O3"]
    metrics = o3["metrics"]
    reasons = _require_object(metrics.get("violationsByReason"), "O3 violationsByReason")
    summary = {reason: _count(reasons, reason) for reason in C1_REASONS}
    summary.update(
        attempt_count=_count(metrics, "attemptCount"),
        valid_count=_count(metrics, "validCount"),
        violation_count=_count(metrics, "violationCount"),
    )
    if o3 != evaluate_c1_summary(summary):
        raise ValueError(
            "O3 must match the C1 counts and cancel history; deployment is not bound "
            "and O3 cannot pass"
        )


def _validate_o1_window(evidence: dict[str, Any]) -> None:
    """Bind O1 to the window metadata exactly as the reader records it.

    ``collect_database`` (byte-identical in every writer since c92f1471) reads
    the outbox only when ``--window-start`` is given and then records that
    instant as ``source.windowStartedAt``; without it the outbox is not read,
    the field is null and O1 is the no-window row.  The outbox query covers
    ``[windowStartedAt, sourceFinishedAt]``, so a window starting after the
    snapshot finished matches no rows.  Without this binding a windowed
    MEASURED_FAIL could be swapped for the no-window row (verdict FAIL ->
    NOT_OBSERVED), or a windowless receipt could carry injected O1 counts.
    """
    source = evidence["source"]
    if "windowStartedAt" not in source:
        raise ValueError("source.windowStartedAt must be present (null when no window was read)")
    window = source["windowStartedAt"]
    metrics = evidence["observations"]["O1"].get("metrics")
    if window is None:
        if metrics is not None:
            raise ValueError(
                "O1 outbox counts require source.windowStartedAt; the reader reads no "
                "outbox without an explicit window"
            )
        return
    started = _producer_timestamp(window, "source.windowStartedAt")
    if metrics is None:
        raise ValueError(
            "source.windowStartedAt is recorded, so O1 must carry the outbox counts "
            "read for that window"
        )
    finished = _producer_timestamp(source["sourceFinishedAt"], "source.sourceFinishedAt")
    if started > finished and metrics["eventCount"] != 0:
        raise ValueError("a window starting after sourceFinishedAt contains no outbox events")
    # A stale row needs windowStartedAt <= created_at < sourceFinishedAt - 600s,
    # so the real interval must exceed 600s.  Both instants are serialized
    # truncated to whole seconds, so a serialized interval of exactly 600s may
    # hide a real one up to 601s; only an interval strictly under 600s is
    # impossible.
    serialized_seconds = (finished - started).total_seconds()
    if metrics["stalePendingCount"] and serialized_seconds < STALE_PENDING_SECONDS:
        raise ValueError(
            "stalePendingCount requires a window longer than the 600-second stale "
            "threshold; the serialized window is shorter"
        )


def _input_digest(evidence: dict[str, Any]) -> str:
    """Recompute ``source.inputBindingSha256`` from the emitted fields.

    ``build_evidence`` (the same binding in every writer since 3434ba25)
    hashes exactly these values; each is also written elsewhere in the
    receipt, so an edit to any of them, such as nulling the window, shows as
    a mismatch.  The hash is unkeyed: an editor who recomputes it is not
    detected, and nothing in the receipt can detect that.
    """
    source = evidence["source"]
    database = source["database"]
    binding = {
        "codeSha": evidence.get("codeSha"),
        "collectorSha256": evidence["provenance"].get("collectorSha256"),
        "databaseIdentitySha256": database.get("databaseIdentitySha256"),
        "snapshotSha256": database.get("snapshotSha256"),
        "sourceStartedAt": source["sourceStartedAt"],
        "sourceFinishedAt": source["sourceFinishedAt"],
        "windowStartedAt": source["windowStartedAt"],
    }
    if "o7Import" in source:
        binding["o7Import"] = source["o7Import"]
    if "o4Import" in source:
        binding["o4Import"] = source["o4Import"]
    if "o8Import" in source:
        binding["o8Import"] = source["o8Import"]
    if "o6Import" in source:
        binding["o6Import"] = source["o6Import"]
    if "o9Import" in source:
        binding["o9Import"] = source["o9Import"]
    if "snapshotLowerBoundAt" in source:
        binding["snapshotLowerBoundAt"] = source["snapshotLowerBoundAt"]
    return input_binding_sha256(binding)


def _validate_input_binding(evidence: dict[str, Any]) -> None:
    if evidence["source"].get("inputBindingSha256") != _input_digest(evidence):
        raise ValueError(
            "source.inputBindingSha256 does not match the emitted code, collector, "
            "database, snapshot and window fields"
        )


def validate_evidence(
    evidence: dict[str, Any],
    *,
    o7_import: O7Import | None = None,
    o4_import: O4Import | None = None,
    o8_import: O8Import | None = None,
    o6_import: O6Import | None = None,
    o9_import: O9Import | None = None,
) -> None:
    _require_containers(evidence)
    schema = evidence.get("schemaVersion")
    legacy = schema == LEGACY_SCHEMA_VERSION
    source = evidence["source"]
    o7_imported = "o7Import" in source
    if o7_imported != (o7_import is not None):
        raise ValueError("O7 import requires the original receipt and its binding")
    o4_imported = "o4Import" in source
    if o4_imported != (o4_import is not None):
        raise ValueError("O4 import requires the original receipt and its binding")
    imported = "o8Import" in source
    o6_imported = "o6Import" in source
    o9_imported = "o9Import" in source
    if imported != (o8_import is not None):
        raise ValueError("O8 import requires both source captures and the bound import schema")
    if o6_imported != (o6_import is not None):
        raise ValueError("O6 import requires the original producer receipt and its binding")
    if o9_imported != (o9_import is not None):
        raise ValueError("O9 import requires the original producer receipt and its binding")
    expected_schema = _schema_for(imported, o6_imported, o9_imported, o4_imported, o7_imported)
    if legacy and not (o7_imported or o4_imported or imported or o6_imported or o9_imported):
        expected_schema = LEGACY_SCHEMA_VERSION
    if schema != expected_schema:
        raise ValueError("schemaVersion does not match the bound imports")
    if ("snapshotLowerBoundAt" in source) != (o6_imported or o9_imported or o7_imported):
        raise ValueError(
            "source.snapshotLowerBoundAt is recorded exactly for an O6 import, an O7 import or an O9 import"
        )
    if o6_imported or o9_imported or o7_imported:
        bound = o6.timestamp(source["snapshotLowerBoundAt"])
        started = _producer_timestamp(source.get("sourceStartedAt"), "source.sourceStartedAt")
        # sourceStartedAt is sampled after the snapshot and truncated to seconds.
        if bound >= started + dt.timedelta(seconds=1):
            raise ValueError("source.snapshotLowerBoundAt must precede sourceStartedAt")
    validate_common(
        evidence,
        schema_version=expected_schema,
        criteria={
            "version": CRITERIA_VERSION,
            "sourceHead": CRITERIA_HEAD,
            "path": CRITERIA_PATH,
        },
        required=REQUIRED_OBSERVATIONS,
    )
    observations = evidence["observations"]
    defaults = default_unobserved()
    if legacy:
        defaults["O6"]["reason"] = "audited bounded outbox disposition command does not exist"
        defaults["O9"]["reason"] = "traceId denial probe has not been implemented"
    if o7_import is not None:
        row, binding = o7_import.compare(source["database"], source["snapshotLowerBoundAt"])
        if (input_binding_sha256(source["o7Import"]) != input_binding_sha256(binding)
                or input_binding_sha256(observations.get("O7")) != input_binding_sha256(row)):
            raise ValueError("O7 binding or observation differs from the original receipt")
    if o4_import is not None:
        row, binding = o4_import.compare(source["database"])
        if (input_binding_sha256(source["o4Import"]) != input_binding_sha256(binding)
                or input_binding_sha256(observations.get("O4")) != input_binding_sha256(row)):
            raise ValueError("O4 binding or observation differs from the original receipt")
    if o8_import is not None:
        row, binding = o8_import.compare(evidence["source"]["database"])
        if evidence["source"]["o8Import"] != binding:
            raise ValueError("O8 capture binding mismatch")
        if input_binding_sha256(observations.get("O8")) != input_binding_sha256(row):
            raise ValueError("O8 row differs from the recomputed capture comparison")
    if o6_import is not None:
        row, binding = o6_import.compare(source["database"], source["snapshotLowerBoundAt"])
        stored = _require_object(source["o6Import"], "source.o6Import")
        window = _require_object(stored.get("window"), "source.o6Import.window")
        if type(window.get("includeStart")) is not bool:
            raise ValueError("source.o6Import.window.includeStart must be a JSON boolean")
        # Compare canonical JSON, not Python equality, which equates 1 with true.
        if input_binding_sha256(stored) != input_binding_sha256(binding):
            raise ValueError("O6 receipt binding mismatch")
        if input_binding_sha256(observations.get("O6")) != input_binding_sha256(row):
            raise ValueError("O6 row differs from the revalidated producer receipt")
    for key in UNSOURCED_OBSERVATIONS:
        if (
            (key == "O7" and o7_imported)
            or (key == "O4" and o4_imported)
            or (key == "O8" and imported)
            or (key == "O6" and o6_imported)
            or (key == "O9" and o9_imported)
        ):
            continue
        expected = defaults[key]
        if observations.get(key) != expected:
            raise ValueError(
                f"{key} must remain exactly {expected['status']} ({expected['reason']}) "
                "with no measurements until its source is bound"
            )
    if (evidence.get("excludedBoundaries") or {}).get("C1-K", {}).get("status") != "NOT_OBSERVED":
        raise ValueError("C1-K must remain explicitly excluded")
    _validate_measured_rows(observations)
    if o9_import is not None:
        # O3 is now proven to be the C1 row of this snapshot's counts, so the
        # O9 row can be recomputed from it and the revalidated receipt.
        row, binding = o9_import.compare(
            source["database"], source["snapshotLowerBoundAt"], observations["O3"]
        )
        stored = _require_object(source["o9Import"], "source.o9Import")
        if input_binding_sha256(stored) != input_binding_sha256(binding):
            raise ValueError("O9 receipt binding mismatch")
        if input_binding_sha256(observations.get("O9")) != input_binding_sha256(row):
            raise ValueError("O9 row differs from the revalidated receipt and snapshot C1")
    _validate_o1_window(evidence)
    _validate_input_binding(evidence)


def render_markdown(evidence: dict[str, Any]) -> str:
    source = evidence["source"]
    lines = [
        "# S04-DB / S08-DB operational evidence",
        "",
        f"- verdict: **{evidence['verdict']}** · acceptanceClaim: `{str(evidence['acceptanceClaim']).lower()}`",
        f"- code SHA: `{evidence['codeSha']}` · criteria: v{CRITERIA_VERSION} @ `{CRITERIA_HEAD[:12]}`",
        f"- source: `{source['kind']}` via env name `{source['dsnEnvironment']}` (value not recorded)",
        f"- database identity: `{source['database']['databaseIdentitySha256']}` · migration `{source['database']['migrationHead']}`",
        f"- captured: `{source['sourceStartedAt']}` .. `{source['sourceFinishedAt']}` · binding `{source['inputBindingSha256']}`",
        "",
        "| observation | status | reason |",
        "|---|---|---|",
    ]
    for key in sorted(evidence["observations"]):
        item = evidence["observations"][key]
        lines.append(f"| {key.replace('_PRIME', '′')} | **{item['status']}** | {item['reason']} |")
    lines += [
        "",
        "- C1-K kernel recovery-epoch/bound-run-version boundary: **NOT_OBSERVED** (separate collector).",
        "- No DSN, hostname, database name, tenant/run/attempt id, approval id, payload or raw error is stored.",
    ]
    if "o4Import" in source:
        row = evidence["observations"]["O4"]
        lines.append("- O4 fixture counts: " + json.dumps(row["metrics"], sort_keys=True))
        lines.append("- O4 unbacked client rejections: " + json.dumps(row["unbackedClientRejectionsByCode"], sort_keys=True))
    if "o8Import" in source:
        pair = source["o8Import"]
        lines.append(
            f"- Disposable O8 window: {pair['start']['snapshotTakenAt']} .. "
            f"{pair['end']['snapshotTakenAt']}. Operational acceptance remains open."
        )
    if "o6Import" in source:
        window = source["o6Import"]["window"]
        left = "included" if window["includeStart"] else "excluded"
        lines.append(
            f"- Disposable O6 window (one bound tenant): {window['start']} .. {window['end']}, "
            f"left endpoint {left}; producer receipt "
            f"`{source['o6Import']['receiptBindingSha256']}` finished at "
            f"{source['o6Import']['observedUntil']}, before the snapshot lower bound "
            f"{source['snapshotLowerBoundAt']}. Operational O6 remains {O6_OPERATIONAL_STATUS}."
        )
    if "o9Import" in source:
        o9 = source["o9Import"]
        probe = o9["probeWindow"]
        span = f"{probe['startedAt']} .. {probe['finishedAt']}" if probe else "none captured"
        audit = o9["auditSnapshotWindow"]
        lines.append(
            f"- Disposable O9 probe window: {span}; audit snapshot {audit['startedAt']} .. "
            f"{audit['finishedAt']} (producer host clock); audit read finished by "
            f"{o9['auditDatabaseUpperBoundAt']} on the database clock, before the snapshot "
            f"lower bound {source['snapshotLowerBoundAt']}; producer receipt "
            f"`{o9['receiptBindingSha256']}`. C1 is taken from "
            f"this snapshot. Operational O9 remains {O9_OPERATIONAL_STATUS}."
        )
    return "\n".join(lines) + "\n"


def write_evidence(
    evidence: dict[str, Any],
    out_dir: Path,
    label: str,
    *,
    o7_import: O7Import | None = None,
    o4_import: O4Import | None = None,
    o8_import: O8Import | None = None,
    o6_import: O6Import | None = None,
    o9_import: O9Import | None = None,
) -> tuple[Path, Path]:
    validate_evidence(evidence, o7_import=o7_import, o4_import=o4_import, o8_import=o8_import, o6_import=o6_import, o9_import=o9_import)
    return _write_evidence_pair(evidence, out_dir, label, render_markdown=render_markdown)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    result.add_argument("--dsn-env", choices=DSN_ENVIRONMENTS, default="INV_AUDIT_DSN")
    result.add_argument("--window-start", help="RFC3339 start of the O1 operational window")
    result.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    result.add_argument("--o7-receipt", type=Path, help="original v2 frozen-snapshot O7 fixture receipt")
    result.add_argument("--o7-tenant", help="expected canonical probe tenant UUID")
    result.add_argument("--o7-window-start", help="original snapshot lower bound in UTC microseconds")
    result.add_argument("--o7-window-end", help="original database upper bound in UTC microseconds")
    result.add_argument("--o4-receipt", type=Path, help="original v3 disposable contribution receipt")
    result.add_argument("--o4-database-name", help="expected disposable database name (hashed in output)")
    result.add_argument("--o4-tenant", help="expected canonical tenant UUID")
    result.add_argument("--o4-window-start", help="inclusive UTC microsecond fixture instant")
    result.add_argument("--o4-window-end", help="exclusive UTC microsecond fixture instant")
    result.add_argument("--o8-start-capture", type=Path)
    result.add_argument("--o8-end-capture", type=Path)
    result.add_argument(
        "--o8-window-start", help="O8 start capture instant (UTC with six fractional digits)"
    )
    result.add_argument(
        "--o8-window-end", help="O8 end capture instant (UTC with six fractional digits)"
    )
    result.add_argument("--o6-receipt", type=Path, help="original collect_o6_window.py JSON")
    result.add_argument("--o6-tenant", help="tenant UUID the O6 receipt was captured for")
    result.add_argument(
        "--o6-window-start", help="O6 window start (UTC with six fractional digits)"
    )
    result.add_argument("--o6-window-end", help="O6 window end (UTC with six fractional digits)")
    result.add_argument("--o6-left", choices=("included", "excluded"))
    result.add_argument(
        "--o9-receipt", type=Path, help="original s08_o9_denial_probe_receipt.py JSON"
    )
    result.add_argument(
        "--o9-audit-start", help="O9 audit snapshot start (UTC with six fractional digits)"
    )
    result.add_argument(
        "--o9-audit-end", help="O9 audit snapshot end (UTC with six fractional digits)"
    )
    result.add_argument(
        "--o9-probe-start", help="O9 probe window start; omit both only when none was captured"
    )
    result.add_argument(
        "--o9-probe-end", help="O9 probe window end; omit both only when none was captured"
    )
    result.add_argument("--label")
    result.add_argument("--executor", default="Codex")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        print(f"{args.dsn_env} is required; no database was observed", file=sys.stderr)
        return 2
    if args.label is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.label):
        print("label must be 1-128 safe filename characters", file=sys.stderr)
        return 2
    provenance = _collect_provenance_at_root(args.executor)
    if not provenance.get("working_tree_clean_status") or not provenance.get("content_clean_diff"):
        print("a clean committed working tree is required", file=sys.stderr)
        return 2
    try:
        o7_import = None
        o7_inputs = (args.o7_receipt, args.o7_tenant, args.o7_window_start, args.o7_window_end)
        if any(value is not None for value in o7_inputs):
            if None in o7_inputs:
                raise ValueError("O7 requires the receipt, tenant and both snapshot bounds")
            o7_import = O7Import(o6.read_original(args.o7_receipt), *o7_inputs[1:])
            o7_import.check_receipt()
        o4_import = None
        o4_inputs = (args.o4_receipt, args.o4_database_name, args.o4_tenant, args.o4_window_start, args.o4_window_end)
        if any(value is not None for value in o4_inputs):
            if None in o4_inputs:
                raise ValueError("O4 requires the receipt, disposable database name, tenant and window")
            o4_import = O4Import(o6.read_original(args.o4_receipt), *o4_inputs[1:])
            o4_import.check_receipt()
        o8_import = None
        inputs = (
            args.o8_start_capture,
            args.o8_end_capture,
            args.o8_window_start,
            args.o8_window_end,
        )
        if any(value is not None for value in inputs):
            if None in inputs:
                raise ValueError("O8 requires both captures and both window endpoints")
            o8_import = O8Import(
                json.loads(args.o8_start_capture.read_text(encoding="utf-8")),
                json.loads(args.o8_end_capture.read_text(encoding="utf-8")),
                args.o8_window_start,
                args.o8_window_end,
            )
        o6_import = None
        o6_inputs = (
            args.o6_receipt,
            args.o6_tenant,
            args.o6_window_start,
            args.o6_window_end,
            args.o6_left,
        )
        if any(value is not None for value in o6_inputs):
            if None in o6_inputs:
                raise ValueError("O6 requires the receipt, tenant, both endpoints and left mode")
            o6_import = O6Import(
                o6.read_original(args.o6_receipt),
                args.o6_tenant,
                args.o6_window_start,
                args.o6_window_end,
                args.o6_left == "included",
            )
            # Refuse a receipt that cannot be bound before touching the database.
            o6_import.check_receipt()
        o9_import = None
        o9_required = (args.o9_receipt, args.o9_audit_start, args.o9_audit_end)
        o9_probe = (args.o9_probe_start, args.o9_probe_end)
        if any(value is not None for value in o9_required + o9_probe):
            if None in o9_required:
                raise ValueError("O9 requires the receipt and both audit snapshot endpoints")
            if (o9_probe[0] is None) != (o9_probe[1] is None):
                raise ValueError("O9 probe window requires both endpoints or neither")
            o9_import = O9Import(
                o6.read_original(args.o9_receipt),
                args.o9_audit_start,
                args.o9_audit_end,
                args.o9_probe_start,
                args.o9_probe_end,
            )
            # Refuse a receipt that cannot be bound before touching the database.
            o9_import.check_receipt()
        window_start = parse_timestamp(args.window_start)
        database = collect_database(dsn, window_start=window_start)
        evidence = build_evidence(
            database=database,
            provenance=provenance,
            source_env=args.dsn_env,
            o7_import=o7_import,
            o4_import=o4_import,
            o8_import=o8_import,
            o6_import=o6_import,
            o9_import=o9_import,
        )
        label = args.label or (
            f"s04-s08-operational-{evidence['codeSha'][:12]}-"
            f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        )
        json_path, markdown_path = write_evidence(
            evidence,
            args.out_dir,
            label,
            o7_import=o7_import,
            o4_import=o4_import,
            o8_import=o8_import,
            o6_import=o6_import,
            o9_import=o9_import,
        )
    except Exception as error:
        # Database errors can echo connection details. Preserve only the class
        # in terminal output; raw failures are never evidence.
        print(f"collector unavailable: {type(error).__name__}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "verdict": evidence["verdict"],
                "observations": {
                    key: value["status"] for key, value in evidence["observations"].items()
                },
                "json": str(json_path),
                "markdown": str(markdown_path),
            },
            ensure_ascii=False,
        )
    )
    return EXIT_BY_VERDICT[evidence["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
