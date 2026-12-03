"""S08-DB O8: two-point, record-only audit and grant comparison.

``S04-DB_S08-DB_운영_판정_기준.md`` v1.3.1 registers O8 as **net change of the
audit rows plus an app-role grant snapshot at both ends of a window**:
compare the ``audit_events`` (row identity, every column) digest and row count
at the window start and end, and the ``information_schema`` grants of the app
role at both points.  The criterion also says what O8 cannot do: an UPDATE that
is later restored, or a DELETE followed by re-inserting the same row, between
the two points leaves no trace, so O8 is never done evidence.  Window-wide
invariance needs O8' (a continuous audit/change feed), which does not exist.

This tool therefore has two steps and never emits ``MEASURED_PASS``:

``capture``
    One read-only, repeatable-read transaction on the target database.  It
    records the database identity and transaction snapshot (hashed, via
    ``tools.operational_evidence.database_identity``), the instant the snapshot
    was taken, a digest of every ``public.audit_events`` row keyed by its
    primary key ``(event_id, occurred_at)``, the column signature of the table,
    and the table- and column-level privileges of the app role from
    ``information_schema``.  Row-level security is switched off for the read,
    so a reader that would see only some rows fails instead of capturing an
    incomplete set.  Only SHA-256 digests leave the database: no event id,
    tenant, actor, payload, DSN or host is written.

``compare``
    Two explicitly identified captures, ``start`` and ``end``.  They must come
    from the same database and capture code, be ordered in time and carry the
    same column signature.  Rows present at the start must still be present and
    identical at the end; rows added in between are legitimate audit growth.
    The result is

    * ``MEASURED_FAIL`` -- a start row changed or disappeared (net change), or
      the app role held anything but INSERT at either point.  These are direct
      violations that no later evidence can undo.
    * ``RECORDED_ONLY`` -- no net change and INSERT-only grants at both points.
      This is recorded for the record; it is not a pass (O8' is required).
    * ``NOT_OBSERVED`` -- an endpoint is missing, or the table's columns changed
      between the points, so the row digests are not comparable.

The comparison evidence carries counts and aggregate digests only.  A capture
file additionally carries one (identity digest, row digest) pair per audit row,
which the comparison needs; it is an intermediate input, not published evidence.

Exit codes: 1 FAIL, 2 UNAVAILABLE/invalid input, 3 NOT_OBSERVED (which includes
RECORDED_ONLY).  0 (PASS) is unreachable by design.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.operational_evidence import (  # noqa: E402
    COMMIT_PATTERN,
    EXIT_BY_VERDICT,
    SHA256_PATTERN,
    assert_no_secrets,
    collect_provenance_at_root as _collect_provenance_at_root,
    collector_sha256,
    database_identity as _database_identity,
    input_binding_sha256,
    normalise_dsn,
    overall_verdict,
    parse_timestamp,
    validate_common,
    write_evidence as _write_evidence_pair,
)


SCHEMA_VERSION = "s08-o8-record-only:1"
CAPTURE_SCHEMA_VERSION = "s08-o8-capture:1"
CRITERIA_VERSION = "1.3.1"
CRITERIA_HEAD = "1efda4ed328599b8ca4165c6f5aaf7fbe21ca303"
CRITERIA_PATH = "docs/vault/30_Development/S04-DB_S08-DB_운영_판정_기준.md"
CRITERIA = {"version": CRITERIA_VERSION, "sourceHead": CRITERIA_HEAD, "path": CRITERIA_PATH}
REQUIRED_OBSERVATIONS = ("O8",)
DEFAULT_OUT_DIR = REPO_ROOT / "docs/vault/30_Development/Evidence/s08-o8-record-only"
SOURCE_KIND = "core-postgresql-two-point"
DSN_ENVIRONMENTS = ("INV_AUDIT_DSN", "INV_TEST_DATABASE_URL")
APP_ROLE = "inv_app"
AUDIT_TABLE = "public.audit_events"
AUDIT_IDENTITY = "(event_id, occurred_at)"
ENDPOINTS = ("start", "end")
#: The privilege types information_schema can report for a table.
PRIVILEGE_TYPES = frozenset(
    {"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"}
)
#: Row and identity digests: sha256 over UTF-8 text produced inside PostgreSQL.
#: ``row_to_json`` covers every column, so a column added later is included
#: without editing this query; TimeZone is pinned so timestamps render the same
#: way at both points.
ROW_DIGEST = "sha256(row_to_json(audit_events)::text) with TimeZone=UTC"
IDENTITY_DIGEST = "sha256(event_id || U+001F || occurred_at UTC ISO-8601 microseconds)"
_OBSERVATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_MICRO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z")

SNAPSHOT_SQL = "SELECT clock_timestamp() AS taken_at, txid_current_snapshot()::text AS snapshot_id"
AUDIT_ROWS_SQL = """
SELECT identity_sha256, row_sha256
  FROM (SELECT encode(sha256(convert_to(
                   audit_events.event_id::text || chr(31) ||
                   to_char(audit_events.occurred_at AT TIME ZONE 'UTC',
                           'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                   'UTF8')), 'hex') AS identity_sha256,
               encode(sha256(convert_to(row_to_json(audit_events)::text, 'UTF8')), 'hex')
                   AS row_sha256
          FROM public.audit_events) AS digests
 ORDER BY identity_sha256 COLLATE "C"
"""
COLUMNS_SQL = """
SELECT attname::text AS name, format_type(atttypid, atttypmod) AS type
  FROM pg_attribute
 WHERE attrelid = 'public.audit_events'::regclass AND attnum > 0 AND NOT attisdropped
 ORDER BY attnum
"""
TABLE_GRANTS_SQL = """
SELECT DISTINCT privilege_type::text AS privilege
  FROM information_schema.role_table_grants
 WHERE grantee = %(role)s AND table_schema = 'public' AND table_name = 'audit_events'
"""
COLUMN_GRANTS_SQL = """
SELECT DISTINCT privilege_type::text AS privilege
  FROM information_schema.column_privileges
 WHERE grantee = %(role)s AND table_schema = 'public' AND table_name = 'audit_events'
"""
ROLE_VISIBLE_SQL = """
SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %(role)s) AS role_exists,
       EXISTS (SELECT 1 FROM information_schema.enabled_roles WHERE role_name = %(role)s)
           AS grants_visible
"""


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def micro_iso(value: dt.datetime) -> str:
    """UTC with microseconds, so two captures in the same second still order."""
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def rows_sha256(rows: list[list[str]]) -> str:
    return _sha256_text("".join(f"{identity}:{row}\n" for identity, row in rows))


def columns_sha256(columns: list[dict[str, str]]) -> str:
    return _sha256_text("".join(f"{item['name']}\x1f{item['type']}\n" for item in columns))


# --------------------------------------------------------------------- capture


def read_capture(conn, *, role: str = APP_ROLE) -> dict[str, Any]:
    """Every read of one capture, inside the caller's repeatable-read transaction.

    The first statement fixes the snapshot.  ``database_identity`` must report
    the same snapshot and so must a final read, or the capture is refused: that
    is what binds the rows and grants to one snapshot.
    """
    first = conn.execute(SNAPSHOT_SQL).fetchone()
    identity = _database_identity(conn)
    if identity["snapshotSha256"] != _sha256_text(first["snapshot_id"]):
        raise ValueError("the identity was not read in the capture snapshot")
    if identity["transactionIsolation"] != "repeatable read":
        raise ValueError("a capture must run in a repeatable-read transaction")
    if identity["transactionReadOnly"] != "on":
        raise ValueError("a capture must run in a read-only transaction")
    visible = conn.execute(ROLE_VISIBLE_SQL, {"role": role}).fetchone()
    if not visible["role_exists"]:
        raise ValueError("the app role does not exist in this database")
    if not visible["grants_visible"]:
        # information_schema lists only grants involving the reader's enabled
        # roles; an empty list would then read as "no privileges".
        raise ValueError("the app role's grants are not visible to the capturing role")
    columns = [
        {"name": row["name"], "type": row["type"]} for row in conn.execute(COLUMNS_SQL).fetchall()
    ]
    rows = [
        [row["identity_sha256"], row["row_sha256"]]
        for row in conn.execute(AUDIT_ROWS_SQL).fetchall()
    ]
    table_privileges = sorted(
        row["privilege"] for row in conn.execute(TABLE_GRANTS_SQL, {"role": role}).fetchall()
    )
    column_privileges = sorted(
        row["privilege"] for row in conn.execute(COLUMN_GRANTS_SQL, {"role": role}).fetchall()
    )
    last = conn.execute(SNAPSHOT_SQL).fetchone()
    if last["snapshot_id"] != first["snapshot_id"]:
        raise ValueError("the capture snapshot changed during the capture")
    return {
        "snapshotTakenAt": micro_iso(first["taken_at"]),
        "identity": identity,
        "columns": columns,
        "rows": rows,
        "grants": {
            "role": role,
            "source": "information_schema.role_table_grants + column_privileges",
            "tablePrivileges": table_privileges,
            "columnPrivileges": column_privileges,
        },
    }


def collect_capture(dsn: str, *, role: str = APP_ROLE) -> dict[str, Any]:
    """Open one read-only repeatable-read transaction and read one capture."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(normalise_dsn(dsn), row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '300s'")
        conn.execute("SET LOCAL TimeZone = 'UTC'")
        # Off, not on: with row_security=off PostgreSQL raises instead of
        # silently filtering when a policy would apply to the reader.
        conn.execute("SET LOCAL row_security = off")
        result = read_capture(conn, role=role)
        conn.rollback()
    return result


def build_capture(
    *, read: dict[str, Any], endpoint: str, observation_id: str, provenance: dict[str, Any]
) -> dict[str, Any]:
    capture = {
        "schemaVersion": CAPTURE_SCHEMA_VERSION,
        "endpoint": endpoint,
        "observationId": observation_id,
        "codeSha": provenance.get("commit_sha"),
        "collectorSha256": collector_sha256(__file__),
        "snapshotTakenAt": read["snapshotTakenAt"],
        "database": read["identity"],
        "audit": {
            "table": AUDIT_TABLE,
            "identity": AUDIT_IDENTITY,
            "identityDigest": IDENTITY_DIGEST,
            "rowDigest": ROW_DIGEST,
            "columnsSha256": columns_sha256(read["columns"]),
            "columnCount": len(read["columns"]),
            "rowCount": len(read["rows"]),
            "rowsSha256": rows_sha256(read["rows"]),
            "rows": read["rows"],
        },
        "grants": read["grants"],
    }
    validate_capture(capture)
    return capture


def _privileges(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be a list of privilege names")
    if value != sorted(set(value)) or not set(value) <= PRIVILEGE_TYPES:
        raise ValueError(f"{name} must be sorted, unique, known privilege names")
    return value


def validate_capture(capture: Any) -> None:
    if not isinstance(capture, dict) or capture.get("schemaVersion") != CAPTURE_SCHEMA_VERSION:
        raise ValueError("not an O8 capture")
    if capture.get("endpoint") not in ENDPOINTS:
        raise ValueError("capture endpoint must be start or end")
    if not _OBSERVATION_ID.fullmatch(str(capture.get("observationId") or "")):
        raise ValueError("capture observationId must be explicit and filename-safe")
    if not COMMIT_PATTERN.fullmatch(str(capture.get("codeSha") or "")):
        raise ValueError("capture codeSha must be an exact 40-hex commit")
    if not SHA256_PATTERN.fullmatch(str(capture.get("collectorSha256") or "")):
        raise ValueError("capture collectorSha256 is missing")
    if not _MICRO_TIMESTAMP.fullmatch(str(capture.get("snapshotTakenAt") or "")):
        raise ValueError("capture snapshotTakenAt must be UTC with microseconds")
    database = capture.get("database")
    if not isinstance(database, dict):
        raise ValueError("capture database must be an object")
    for key in ("databaseIdentitySha256", "databaseNameSha256", "snapshotSha256"):
        if not SHA256_PATTERN.fullmatch(str(database.get(key) or "")):
            raise ValueError(f"capture database binding is invalid: {key}")
    if database.get("systemIdentifierObserved") is not True:
        raise ValueError("capture database system identifier was not observed")
    if database.get("transactionIsolation") != "repeatable read":
        raise ValueError("capture was not read in one repeatable-read snapshot")
    if database.get("transactionReadOnly") != "on":
        raise ValueError("capture was not read in a read-only transaction")
    audit = capture.get("audit")
    if not isinstance(audit, dict):
        raise ValueError("capture audit must be an object")
    expected = {
        "table": AUDIT_TABLE,
        "identity": AUDIT_IDENTITY,
        "identityDigest": IDENTITY_DIGEST,
        "rowDigest": ROW_DIGEST,
    }
    if {key: audit.get(key) for key in expected} != expected:
        raise ValueError("capture audit source or digest definition differs")
    if not SHA256_PATTERN.fullmatch(str(audit.get("columnsSha256") or "")):
        raise ValueError("capture columnsSha256 is missing")
    if not isinstance(audit.get("columnCount"), int) or audit["columnCount"] < 1:
        raise ValueError("capture columnCount must be a positive integer")
    rows = audit.get("rows")
    if not isinstance(rows, list):
        raise ValueError("capture rows must be a list")
    previous = None
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 2
            or not all(SHA256_PATTERN.fullmatch(str(part)) for part in row)
        ):
            raise ValueError("each capture row is an [identity digest, row digest] pair")
        if previous is not None and row[0] <= previous:
            raise ValueError("capture rows must be strictly ordered by identity digest")
        previous = row[0]
    if audit.get("rowCount") != len(rows) or isinstance(audit.get("rowCount"), bool):
        raise ValueError("capture rowCount does not match its rows")
    if audit.get("rowsSha256") != rows_sha256(rows):
        raise ValueError("capture rowsSha256 does not match its rows")
    grants = capture.get("grants")
    if not isinstance(grants, dict) or grants.get("role") != APP_ROLE:
        raise ValueError("capture grants must be the app role's")
    _privileges(grants.get("tablePrivileges"), "tablePrivileges")
    _privileges(grants.get("columnPrivileges"), "columnPrivileges")


def write_capture(capture: dict[str, Any], path: Path) -> Path:
    validate_capture(capture)
    text = json.dumps(capture, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    assert_no_secrets(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)
    except FileExistsError as error:
        raise ValueError("refusing to overwrite an existing capture") from error
    return path


# --------------------------------------------------------------------- compare


def insert_only(grants: dict[str, Any]) -> bool:
    return grants["tablePrivileges"] == ["INSERT"] and set(grants["columnPrivileges"]) <= {"INSERT"}


def _endpoint_summary(capture: dict[str, Any]) -> dict[str, Any]:
    audit = capture["audit"]
    return {
        "observationId": capture["observationId"],
        "codeSha": capture["codeSha"],
        "collectorSha256": capture["collectorSha256"],
        "snapshotTakenAt": capture["snapshotTakenAt"],
        "snapshotSha256": capture["database"]["snapshotSha256"],
        "migrationHead": capture["database"].get("migrationHead"),
        "columnsSha256": audit["columnsSha256"],
        "rowCount": audit["rowCount"],
        "rowsSha256": audit["rowsSha256"],
        "tablePrivileges": capture["grants"]["tablePrivileges"],
        "columnPrivileges": capture["grants"]["columnPrivileges"],
        "insertOnly": insert_only(capture["grants"]),
    }


def check_pair(start: dict[str, Any], end: dict[str, Any]) -> None:
    """Refuse a pair that is not one database observed at two ordered points."""
    validate_capture(start)
    validate_capture(end)
    if start["endpoint"] != "start" or end["endpoint"] != "end":
        raise ValueError("the captures are not a start and an end endpoint")
    if start["observationId"] == end["observationId"]:
        raise ValueError("the two endpoints must be distinct observations")
    if start["database"]["databaseIdentitySha256"] != end["database"]["databaseIdentitySha256"]:
        raise ValueError("the endpoints were captured from different databases")
    if start["collectorSha256"] != end["collectorSha256"]:
        raise ValueError("the endpoints were captured by different capture code")
    if parse_timestamp(start["snapshotTakenAt"]) >= parse_timestamp(end["snapshotTakenAt"]):
        raise ValueError("the start snapshot is not earlier than the end snapshot")


def compare_rows(start_rows: list[list[str]], end_rows: list[list[str]]) -> dict[str, int]:
    before = dict(map(tuple, start_rows))
    after = dict(map(tuple, end_rows))
    preserved = sum(1 for key, row in before.items() if after.get(key) == row)
    changed = sum(1 for key, row in before.items() if key in after and after[key] != row)
    removed = sum(1 for key in before if key not in after)
    added = sum(1 for key in after if key not in before)
    return {
        "preserved": preserved,
        "changed": changed,
        "removed": removed,
        "added": added,
        "netChange": changed + removed,
    }


def evaluate(start: dict[str, Any] | None, end: dict[str, Any] | None) -> dict[str, Any]:
    if start is None or end is None:
        return {
            "status": "NOT_OBSERVED",
            "reason": "two-point audit/grant snapshots were not supplied; O8 is record-only",
        }
    check_pair(start, end)
    endpoints = {"start": _endpoint_summary(start), "end": _endpoint_summary(end)}
    if start["audit"]["columnsSha256"] != end["audit"]["columnsSha256"]:
        return {
            "status": "NOT_OBSERVED",
            "reason": "audit_events columns changed between the endpoints; row digests are not comparable",
            "recordOnly": True,
            "endpoints": endpoints,
        }
    metrics = compare_rows(start["audit"]["rows"], end["audit"]["rows"])
    grants_ok = endpoints["start"]["insertOnly"] and endpoints["end"]["insertOnly"]
    result: dict[str, Any] = {"recordOnly": True, "metrics": metrics, "endpoints": endpoints}
    if metrics["netChange"] or not grants_ok:
        problems = []
        if metrics["netChange"]:
            problems.append(
                f"{metrics['changed']} start rows changed and {metrics['removed']} disappeared"
            )
        if not grants_ok:
            problems.append("the app role held more than INSERT on audit_events at an endpoint")
        return {"status": "MEASURED_FAIL", "reason": "; ".join(problems), **result}
    return {
        "status": "RECORDED_ONLY",
        "reason": (
            "no net change and INSERT-only app-role grants at both endpoints; an "
            "UPDATE-and-restore or DELETE-and-reinsert between them is invisible, so "
            "this is not done evidence without O8'"
        ),
        **result,
    }


def _binding(evidence: dict[str, Any]) -> dict[str, Any]:
    source = evidence["source"]
    endpoints = source["endpoints"]
    return {
        "codeSha": evidence["codeSha"],
        "collectorSha256": evidence["provenance"]["collectorSha256"],
        "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
        "start": endpoints["start"],
        "end": endpoints["end"],
    }


def build_evidence(
    *, start: dict[str, Any], end: dict[str, Any], provenance: dict[str, Any]
) -> dict[str, Any]:
    observation = evaluate(start, end)
    observations = {"O8": observation}
    verdict = overall_verdict(observations, REQUIRED_OBSERVATIONS)
    endpoints = {"start": _endpoint_summary(start), "end": _endpoint_summary(end)}
    evidence = {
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
            "sourceStartedAt": start["snapshotTakenAt"],
            "sourceFinishedAt": end["snapshotTakenAt"],
            "database": {
                **{
                    key: end["database"][key]
                    for key in (
                        "databaseIdentitySha256",
                        "databaseNameSha256",
                        "snapshotSha256",
                        "systemIdentifierObserved",
                    )
                },
                "startSnapshotSha256": start["database"]["snapshotSha256"],
            },
            "endpoints": endpoints,
        },
        "observations": observations,
        "excludedBoundaries": {
            "O8_PRIME": {
                "status": "NOT_REGISTERED",
                "reason": "continuous DB audit/change-feed integrity source is absent",
            }
        },
    }
    evidence["source"]["inputBindingSha256"] = input_binding_sha256(_binding(evidence))
    validate_evidence(evidence)
    return evidence


def validate_evidence(evidence: dict[str, Any]) -> None:
    if not isinstance(evidence, dict):
        raise ValueError("evidence must be a JSON object")
    validate_common(
        evidence,
        schema_version=SCHEMA_VERSION,
        criteria=CRITERIA,
        required=REQUIRED_OBSERVATIONS,
    )
    if evidence.get("taskIds") != ["S08-DB"]:
        raise ValueError("O8 evidence belongs to S08-DB")
    if evidence.get("doneEvidence") is not False:
        raise ValueError("O8 is record-only and never done evidence")
    observations = evidence["observations"]
    if set(observations) != {"O8"}:
        raise ValueError("this evidence carries O8 only")
    status = observations["O8"].get("status")
    if status not in {"RECORDED_ONLY", "MEASURED_FAIL", "NOT_OBSERVED"}:
        raise ValueError("O8 is record-only: it can be recorded or fail, never pass")
    if evidence["excludedBoundaries"] != {
        "O8_PRIME": {
            "status": "NOT_REGISTERED",
            "reason": "continuous DB audit/change-feed integrity source is absent",
        }
    }:
        raise ValueError("O8' must remain explicitly excluded")
    if evidence["source"].get("kind") != SOURCE_KIND:
        raise ValueError("source kind mismatch")
    if evidence["source"]["inputBindingSha256"] != input_binding_sha256(_binding(evidence)):
        raise ValueError("source.inputBindingSha256 does not match the emitted endpoints")
    endpoints = evidence["source"]["endpoints"]
    if endpoints["start"]["observationId"] == endpoints["end"]["observationId"]:
        raise ValueError("the two endpoints must be distinct observations")
    if endpoints["start"]["collectorSha256"] != endpoints["end"]["collectorSha256"]:
        raise ValueError("the endpoints were captured by different capture code")
    if parse_timestamp(endpoints["start"]["snapshotTakenAt"]) >= parse_timestamp(
        endpoints["end"]["snapshotTakenAt"]
    ):
        raise ValueError("the start snapshot is not earlier than the end snapshot")
    if evidence["source"]["sourceStartedAt"] != endpoints["start"]["snapshotTakenAt"] or (
        evidence["source"]["sourceFinishedAt"] != endpoints["end"]["snapshotTakenAt"]
    ):
        raise ValueError("the source window is not the two endpoint snapshots")
    if evidence["source"]["database"]["snapshotSha256"] != endpoints["end"]["snapshotSha256"] or (
        evidence["source"]["database"]["startSnapshotSha256"]
        != endpoints["start"]["snapshotSha256"]
    ):
        raise ValueError("the database snapshots are not the endpoint snapshots")
    if observations["O8"].get("endpoints", endpoints) != endpoints:
        raise ValueError("the O8 endpoints differ from the bound source endpoints")
    _validate_o8_result(observations["O8"], endpoints)


def _validate_o8_result(o8: dict[str, Any], endpoints: dict[str, Any]) -> None:
    """The status must follow from the recorded metrics and grants."""
    status = o8["status"]
    if endpoints["start"]["columnsSha256"] != endpoints["end"]["columnsSha256"]:
        if status != "NOT_OBSERVED" or "metrics" in o8:
            raise ValueError("incomparable endpoints can only be NOT_OBSERVED")
        return
    metrics = o8.get("metrics")
    if not isinstance(metrics, dict):
        raise ValueError("a comparable O8 result carries its metrics")
    keys = ("preserved", "changed", "removed", "added", "netChange")
    for key in keys:
        if (
            not isinstance(metrics.get(key), int)
            or isinstance(metrics[key], bool)
            or metrics[key] < 0
        ):
            raise ValueError(f"O8 metric {key} must be a non-negative integer")
    if set(metrics) != set(keys) or metrics["netChange"] != metrics["changed"] + metrics["removed"]:
        raise ValueError("O8 netChange must be changed + removed")
    if (
        metrics["preserved"] + metrics["changed"] + metrics["removed"]
        != endpoints["start"]["rowCount"]
    ):
        raise ValueError("O8 start rows are not fully accounted for")
    if metrics["preserved"] + metrics["changed"] + metrics["added"] != endpoints["end"]["rowCount"]:
        raise ValueError("O8 end rows are not fully accounted for")
    for side in ENDPOINTS:
        grants = {
            "tablePrivileges": _privileges(endpoints[side]["tablePrivileges"], "tablePrivileges"),
            "columnPrivileges": _privileges(
                endpoints[side]["columnPrivileges"], "columnPrivileges"
            ),
        }
        if endpoints[side]["insertOnly"] is not insert_only(grants):
            raise ValueError("insertOnly does not follow from the recorded privileges")
    violated = metrics["netChange"] > 0 or not (
        endpoints["start"]["insertOnly"] and endpoints["end"]["insertOnly"]
    )
    if status != ("MEASURED_FAIL" if violated else "RECORDED_ONLY"):
        raise ValueError("the O8 status does not follow from its metrics and grants")


def render_markdown(evidence: dict[str, Any]) -> str:
    o8 = evidence["observations"]["O8"]
    source = evidence["source"]
    start, end = source["endpoints"]["start"], source["endpoints"]["end"]
    lines = [
        "# S08-DB O8 two-point record-only comparison",
        "",
        f"- verdict: **{evidence['verdict']}** · acceptanceClaim: `false` · doneEvidence: `false`",
        f"- code SHA: `{evidence['codeSha']}` · criteria: v{CRITERIA_VERSION} @ `{CRITERIA_HEAD[:12]}`",
        f"- database identity: `{source['database']['databaseIdentitySha256']}`",
        f"- window: `{source['sourceStartedAt']}` .. `{source['sourceFinishedAt']}` · binding `{source['inputBindingSha256']}`",
        f"- O8: **{o8['status']}** — {o8['reason']}",
        "",
        "| endpoint | observation | rows | rows digest | app-role privileges |",
        "|---|---|---|---|---|",
    ]
    for name, item in (("start", start), ("end", end)):
        privileges = ", ".join(item["tablePrivileges"]) or "(none)"
        lines.append(
            f"| {name} | `{item['observationId']}` | {item['rowCount']} | "
            f"`{item['rowsSha256'][:16]}` | {privileges} |"
        )
    if "metrics" in o8:
        metrics = o8["metrics"]
        lines += [
            "",
            f"- preserved {metrics['preserved']} · changed {metrics['changed']} · "
            f"removed {metrics['removed']} · added {metrics['added']} · net change {metrics['netChange']}",
        ]
    lines += [
        "",
        "- O8′ continuous audit/change feed: **NOT_REGISTERED**; without it O8 is never a pass.",
        "- Only counts and SHA-256 digests are stored: no event id, tenant, actor, payload, DSN or host.",
    ]
    return "\n".join(lines) + "\n"


def write_evidence(evidence: dict[str, Any], out_dir: Path, label: str) -> tuple[Path, Path]:
    validate_evidence(evidence)
    return _write_evidence_pair(evidence, out_dir, label, render_markdown=render_markdown)


# ------------------------------------------------------------------------- CLI


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = result.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="read one endpoint")
    capture.add_argument("--endpoint", choices=ENDPOINTS, required=True)
    capture.add_argument("--observation-id", required=True)
    capture.add_argument("--out", type=Path, required=True)
    capture.add_argument("--dsn-env", choices=DSN_ENVIRONMENTS, default="INV_AUDIT_DSN")
    capture.add_argument("--executor", default="Claude")
    compare = commands.add_parser("compare", help="compare a start and an end capture")
    compare.add_argument("--start", type=Path, required=True)
    compare.add_argument("--end", type=Path, required=True)
    compare.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    compare.add_argument("--label")
    compare.add_argument("--executor", default="Claude")
    return result


def _clean_provenance(executor: str) -> dict[str, Any] | None:
    provenance = _collect_provenance_at_root(executor)
    if not provenance.get("working_tree_clean_status") or not provenance.get("content_clean_diff"):
        print("a clean committed working tree is required", file=sys.stderr)
        return None
    return provenance


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "capture":
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            print(f"{args.dsn_env} is required; no database was observed", file=sys.stderr)
            return 2
        if not _OBSERVATION_ID.fullmatch(args.observation_id):
            print("observation id must be 1-128 safe characters", file=sys.stderr)
            return 2
        provenance = _clean_provenance(args.executor)
        if provenance is None:
            return 2
        try:
            capture = build_capture(
                read=collect_capture(dsn),
                endpoint=args.endpoint,
                observation_id=args.observation_id,
                provenance=provenance,
            )
            path = write_capture(capture, args.out)
        except Exception as error:
            # Database errors can echo connection details; keep the class only.
            print(f"capture unavailable: {type(error).__name__}", file=sys.stderr)
            return 2
        print(json.dumps({"capture": str(path), "rows": capture["audit"]["rowCount"]}))
        return 0
    if args.label is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", args.label):
        print("label must be 1-128 safe filename characters", file=sys.stderr)
        return 2
    provenance = _clean_provenance(args.executor)
    if provenance is None:
        return 2
    try:
        start = json.loads(args.start.read_text(encoding="utf-8"))
        end = json.loads(args.end.read_text(encoding="utf-8"))
        evidence = build_evidence(start=start, end=end, provenance=provenance)
        label = args.label or (
            f"s08-o8-record-only-{evidence['codeSha'][:12]}-"
            f"{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}"
        )
        json_path, markdown_path = write_evidence(evidence, args.out_dir, label)
    except Exception as error:
        print(f"comparison unavailable: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "verdict": evidence["verdict"],
                "O8": evidence["observations"]["O8"]["status"],
                "json": str(json_path),
                "markdown": str(markdown_path),
            },
            ensure_ascii=False,
        )
    )
    return EXIT_BY_VERDICT[evidence["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
