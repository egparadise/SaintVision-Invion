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
    primary key ``(event_id, occurred_at)`` and the column signature of the
    table.  For the app role it records the criterion's ``information_schema``
    snapshot (direct table and column grants) **and** the effective privileges
    PostgreSQL itself would apply -- ``has_table_privilege`` per privilege and
    ``has_column_privilege`` per column -- so a privilege that reaches the role
    through an inherited role, ``PUBLIC`` or a predefined role is not missed.
    Row-level security is switched off for the read, so a reader that would see
    only some rows fails instead of capturing an incomplete set.  Only SHA-256
    digests leave the database: no event id, tenant, actor, payload, DSN or
    host is written.

``compare``
    Two explicitly identified captures, ``start`` and ``end``.  They must come
    from the same database and capture code and be ordered in time.  The grants
    of each endpoint are judged on their own; the rows are compared only when
    both endpoints have the same column signature.  Rows present at the start
    must still be present and identical at the end; rows added in between are
    legitimate audit growth.  The result is

    * ``MEASURED_FAIL`` -- a start row changed or disappeared (net change), or
      the app role held a privilege beyond INSERT, or lacked INSERT, at either
      point.  A grant violation is reported even when the row comparison is
      unavailable because the columns changed.  These are direct violations
      that no later evidence can undo.
    * ``RECORDED_ONLY`` -- comparable rows with no net change, and exactly
      INSERT at both points.  Recorded for the record; never a pass (O8').
    * ``NOT_OBSERVED`` -- an endpoint is missing, or the columns changed and
      neither endpoint shows a grant violation.

Both JSON outputs -- a capture and the comparison evidence -- have a closed
schema: every object must carry exactly its expected keys with typed,
pattern-checked values, and every derived field (counts, digests, the O8
status and its reason text) is recomputed before anything is written.  An
unexpected field or free text is refused, so it cannot persist.

Complete-reader prerequisite (not provisioned here)
    A capture is complete only if the reader sees every ``audit_events`` row
    and the app role's ``information_schema`` grants.  At migrations 0047/0067
    no least-privilege principal can: ``audit_events`` is FORCE RLS, ``inv_app``
    and the former ``inv_audit_reader`` have no SELECT, 0067 asks for a
    narrower reviewed design for any future export, and ``information_schema``
    shows ``inv_app``'s grants only to roles that have ``inv_app`` enabled.
    Today only a superuser satisfies both (a BYPASSRLS login sees the rows but,
    without ``inv_app`` enabled, not the grants, and is refused), which is
    acceptable on a disposable fixture database and nowhere else.  Operational
    capture therefore stays unavailable until a reviewed digest-only interface
    returns the complete authorised row scope, the identity metadata and the
    effective grants.  Do not satisfy this check by giving a collector
    superuser, BYPASSRLS or membership in the app role: a reader that is a
    member of the app role is refused, every capture records whether its
    reader was a superuser or BYPASSRLS, and the CLI captures only with
    ``--disposable-target``, which every capture and comparison records as its
    target class.

The comparison evidence carries counts and aggregate digests only.  A capture
file additionally carries one (identity digest, row digest) pair per audit row,
which the comparison needs; it is an intermediate input, not published evidence.

Exit codes: 1 FAIL, 2 UNAVAILABLE/invalid input, 3 NOT_OBSERVED (which includes
RECORDED_ONLY).  0 (PASS) is unreachable by design.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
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


SCHEMA_VERSION = "s08-o8-record-only:2"
CAPTURE_SCHEMA_VERSION = "s08-o8-capture:2"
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
#: The only target class a capture can have until a reviewed least-privilege
#: complete reader exists (see the module docstring).
TARGET_CLASSES = ("disposable",)
#: Table privileges PostgreSQL 16 reports; MAINTAIN is added from 17.
TABLE_PRIVILEGES_16 = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
COLUMN_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "REFERENCES")
PRIVILEGE_TYPES = frozenset(TABLE_PRIVILEGES_16) | {"MAINTAIN"}
GRANTS_SOURCE = "information_schema.role_table_grants + column_privileges (grantee inv_app)"
EFFECTIVE_SOURCE = "has_table_privilege + has_column_privilege per column (inv_app)"
#: Row and identity digests: sha256 over UTF-8 text produced inside PostgreSQL.
#: ``row_to_json`` covers every column, so a column added later is included
#: without editing this query; TimeZone is pinned so timestamps render the same
#: way at both points.
ROW_DIGEST = "sha256(row_to_json(audit_events)::text) with TimeZone=UTC"
IDENTITY_DIGEST = "sha256(event_id || U+001F || occurred_at UTC ISO-8601 microseconds)"
ROW_COMPARED = "COMPARED"
ROW_UNAVAILABLE = "UNAVAILABLE_COLUMNS_CHANGED"
_OBSERVATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_MICRO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z")
_SECOND_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_DIGITS = re.compile(r"[0-9]{1,20}")
_MIGRATION_HEAD = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_BRANCH = re.compile(r"[A-Za-z0-9._/@()-]{1,200}")
_EXECUTOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RECORDED_REASON = (
    "no net change and exactly INSERT for the app role at both endpoints; an "
    "UPDATE-and-restore or DELETE-and-reinsert between them is invisible, so "
    "this is not done evidence without O8'"
)
MISSING_ENDPOINT_REASON = "two-point audit/grant snapshots were not supplied; O8 is record-only"
COLUMNS_CHANGED = "audit_events columns changed between the endpoints"
O8_PRIME_EXCLUDED = {
    "O8_PRIME": {
        "status": "NOT_REGISTERED",
        "reason": "continuous DB audit/change-feed integrity source is absent",
    }
}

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
READER_SQL = """
WITH RECURSIVE memberships(roleid) AS (
    SELECT m.roleid
      FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
     WHERE r.rolname = current_user
    UNION
    SELECT m.roleid FROM pg_auth_members m JOIN memberships ms ON m.member = ms.roleid
)
SELECT r.rolsuper AS superuser,
       r.rolbypassrls AS bypass_rls,
       (current_user = %(role)s OR EXISTS (
            SELECT 1 FROM memberships JOIN pg_roles g ON g.oid = memberships.roleid
             WHERE g.rolname = %(role)s)) AS app_role_member
  FROM pg_roles r
 WHERE r.rolname = current_user
"""
ROLE_VISIBLE_SQL = """
SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %(role)s) AS role_exists,
       EXISTS (SELECT 1 FROM information_schema.enabled_roles WHERE role_name = %(role)s)
           AS grants_visible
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
EFFECTIVE_TABLE_SQL = """
SELECT p.privilege
  FROM unnest(%(privileges)s::text[]) AS p(privilege)
 WHERE has_table_privilege(%(role)s, 'public.audit_events'::regclass, p.privilege)
"""
EFFECTIVE_COLUMN_SQL = """
SELECT DISTINCT p.privilege
  FROM pg_attribute a CROSS JOIN unnest(%(privileges)s::text[]) AS p(privilege)
 WHERE a.attrelid = 'public.audit_events'::regclass AND a.attnum > 0 AND NOT a.attisdropped
   AND has_column_privilege(%(role)s, a.attrelid, a.attnum, p.privilege)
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


def _privilege_list(conn, sql: str, params: dict[str, Any]) -> list[str]:
    return sorted({row["privilege"] for row in conn.execute(sql, params).fetchall()})


# --------------------------------------------------------------------- capture


def read_capture(conn, *, role: str = APP_ROLE) -> dict[str, Any]:
    """Every read of one capture, inside the caller's repeatable-read transaction.

    The first statement fixes the snapshot.  ``database_identity`` must report
    the same snapshot and so must a final read, or the capture is refused: that
    is what binds the rows and grants to one snapshot.  The rows are read before
    the reader checks, so a reader that RLS would filter fails on the read
    itself (``row_security = off``) whatever its role memberships.
    """
    first = conn.execute(SNAPSHOT_SQL).fetchone()
    identity = _database_identity(conn)
    if identity["snapshotSha256"] != _sha256_text(first["snapshot_id"]):
        raise ValueError("the identity was not read in the capture snapshot")
    if identity["transactionIsolation"] != "repeatable read":
        raise ValueError("a capture must run in a repeatable-read transaction")
    if identity["transactionReadOnly"] != "on":
        raise ValueError("a capture must run in a read-only transaction")
    columns = [
        {"name": row["name"], "type": row["type"]} for row in conn.execute(COLUMNS_SQL).fetchall()
    ]
    rows = [
        [row["identity_sha256"], row["row_sha256"]]
        for row in conn.execute(AUDIT_ROWS_SQL).fetchall()
    ]
    reader = conn.execute(READER_SQL, {"role": role}).fetchone()
    if reader["app_role_member"]:
        raise ValueError(
            "the capturing role is, or is a member of, the app role; a complete reader "
            "must not be provisioned through app-role membership"
        )
    visible = conn.execute(ROLE_VISIBLE_SQL, {"role": role}).fetchone()
    if not visible["role_exists"]:
        raise ValueError("the app role does not exist in this database")
    if not visible["grants_visible"]:
        # information_schema lists only grants involving the reader's enabled
        # roles; an empty list would then read as "no privileges".
        raise ValueError("the app role's grants are not visible to the capturing role")
    table_privileges = list(TABLE_PRIVILEGES_16)
    if int(identity["serverVersionNum"]) >= 170000:
        table_privileges.append("MAINTAIN")
    params = {"role": role}
    grants = {
        "role": role,
        "source": GRANTS_SOURCE,
        "tablePrivileges": _privilege_list(conn, TABLE_GRANTS_SQL, params),
        "columnPrivileges": _privilege_list(conn, COLUMN_GRANTS_SQL, params),
        "effectiveSource": EFFECTIVE_SOURCE,
        "effectiveTablePrivileges": _privilege_list(
            conn, EFFECTIVE_TABLE_SQL, {**params, "privileges": table_privileges}
        ),
        "effectiveColumnPrivileges": _privilege_list(
            conn, EFFECTIVE_COLUMN_SQL, {**params, "privileges": list(COLUMN_PRIVILEGES)}
        ),
    }
    last = conn.execute(SNAPSHOT_SQL).fetchone()
    if last["snapshot_id"] != first["snapshot_id"]:
        raise ValueError("the capture snapshot changed during the capture")
    return {
        "snapshotTakenAt": micro_iso(first["taken_at"]),
        "identity": identity,
        "reader": {"superuser": bool(reader["superuser"]), "bypassRls": bool(reader["bypass_rls"])},
        "columns": columns,
        "rows": rows,
        "grants": grants,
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


# ------------------------------------------------------------- closed schemas

_READER_KEYS = ("superuser", "bypassRls")
_CAPTURE_DATABASE_KEYS = (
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
)
_AUDIT_KEYS = (
    "table",
    "identity",
    "identityDigest",
    "rowDigest",
    "columnsSha256",
    "columnCount",
    "rowCount",
    "rowsSha256",
    "rows",
)
_GRANT_LISTS = (
    "tablePrivileges",
    "columnPrivileges",
    "effectiveTablePrivileges",
    "effectiveColumnPrivileges",
)
_GRANTS_KEYS = ("role", "source", "effectiveSource") + _GRANT_LISTS
_CAPTURE_KEYS = (
    "schemaVersion",
    "endpoint",
    "observationId",
    "targetClass",
    "codeSha",
    "collectorSha256",
    "snapshotTakenAt",
    "reader",
    "database",
    "audit",
    "grants",
)
_ENDPOINT_KEYS = (
    (
        "observationId",
        "codeSha",
        "collectorSha256",
        "snapshotTakenAt",
        "snapshotSha256",
        "migrationHead",
        "reader",
        "columnsSha256",
        "rowCount",
        "rowsSha256",
    )
    + _GRANT_LISTS
    + ("insertGranted", "extraPrivileges", "insertOnly")
)
_EVIDENCE_KEYS = (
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
    "excludedBoundaries",
)
_PROVENANCE_KEYS = ("branch", "workingTreeClean", "contentClean", "executor", "collectorSha256")
_SOURCE_KEYS = (
    "kind",
    "targetClass",
    "sourceStartedAt",
    "sourceFinishedAt",
    "database",
    "endpoints",
    "inputBindingSha256",
)
_SOURCE_DATABASE_KEYS = (
    "databaseIdentitySha256",
    "databaseNameSha256",
    "snapshotSha256",
    "systemIdentifierObserved",
    "startSnapshotSha256",
)
_METRIC_KEYS = ("preserved", "changed", "removed", "added", "netChange")


def _object(value: Any, keys: tuple[str, ...], name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    if set(value) != set(keys):
        unexpected = sorted(set(value) - set(keys))
        missing = sorted(set(keys) - set(value))
        raise ValueError(f"{name} has unexpected {unexpected} or missing {missing} fields")
    return value


def _match(pattern: re.Pattern[str], value: Any, name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{name} is not in its expected form")
    return value


def _count(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _privileges(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be a list of privilege names")
    if value != sorted(set(value)) or not set(value) <= PRIVILEGE_TYPES:
        raise ValueError(f"{name} must be sorted, unique, known privilege names")
    return value


def _migration_head(value: Any, name: str) -> None:
    if value is not None:
        _match(_MIGRATION_HEAD, value, name)


def _validate_reader(reader: Any, name: str) -> None:
    _object(reader, _READER_KEYS, name)
    for key in _READER_KEYS:
        if not isinstance(reader[key], bool):
            raise ValueError(f"{name}.{key} must be true or false")


def build_capture(
    *,
    read: dict[str, Any],
    endpoint: str,
    observation_id: str,
    provenance: dict[str, Any],
    target_class: str = "disposable",
) -> dict[str, Any]:
    """Project the read onto the closed capture schema; nothing else is copied."""
    identity = read["identity"]
    capture = {
        "schemaVersion": CAPTURE_SCHEMA_VERSION,
        "endpoint": endpoint,
        "observationId": observation_id,
        "targetClass": target_class,
        "codeSha": provenance.get("commit_sha"),
        "collectorSha256": collector_sha256(__file__),
        "snapshotTakenAt": read["snapshotTakenAt"],
        "reader": {key: read["reader"][key] for key in _READER_KEYS},
        "database": {key: identity.get(key) for key in _CAPTURE_DATABASE_KEYS},
        "audit": {
            "table": AUDIT_TABLE,
            "identity": AUDIT_IDENTITY,
            "identityDigest": IDENTITY_DIGEST,
            "rowDigest": ROW_DIGEST,
            "columnsSha256": columns_sha256(read["columns"]),
            "columnCount": len(read["columns"]),
            "rowCount": len(read["rows"]),
            "rowsSha256": rows_sha256(read["rows"]),
            "rows": [list(row) for row in read["rows"]],
        },
        "grants": {key: read["grants"].get(key) for key in _GRANTS_KEYS},
    }
    validate_capture(capture)
    return capture


def validate_capture(capture: Any) -> None:
    """The closed capture schema; any other field or form is refused."""
    _object(capture, _CAPTURE_KEYS, "capture")
    if capture["schemaVersion"] != CAPTURE_SCHEMA_VERSION:
        raise ValueError("not an O8 capture of this schema version")
    if capture["endpoint"] not in ENDPOINTS:
        raise ValueError("capture endpoint must be start or end")
    if capture["targetClass"] not in TARGET_CLASSES:
        raise ValueError("capture targetClass must be disposable")
    _match(_OBSERVATION_ID, capture["observationId"], "capture observationId")
    _match(COMMIT_PATTERN, capture["codeSha"], "capture codeSha")
    _match(SHA256_PATTERN, capture["collectorSha256"], "capture collectorSha256")
    _match(_MICRO_TIMESTAMP, capture["snapshotTakenAt"], "capture snapshotTakenAt")
    _validate_reader(capture["reader"], "capture reader")
    database = _object(capture["database"], _CAPTURE_DATABASE_KEYS, "capture database")
    for key in ("databaseIdentitySha256", "databaseNameSha256", "snapshotSha256"):
        _match(SHA256_PATTERN, database[key], f"capture database {key}")
    if database["systemIdentifierObserved"] is not True:
        raise ValueError("capture database system identifier was not observed")
    _match(_DIGITS, database["databaseOid"], "capture databaseOid")
    _match(_DIGITS, database["serverVersionNum"], "capture serverVersionNum")
    _migration_head(database["migrationHead"], "capture migrationHead")
    if database["transactionIsolation"] != "repeatable read":
        raise ValueError("capture was not read in one repeatable-read snapshot")
    if database["transactionReadOnly"] != "on":
        raise ValueError("capture was not read in a read-only transaction")
    _match(_SECOND_TIMESTAMP, database["observedAt"], "capture database observedAt")
    audit = _object(capture["audit"], _AUDIT_KEYS, "capture audit")
    expected = {
        "table": AUDIT_TABLE,
        "identity": AUDIT_IDENTITY,
        "identityDigest": IDENTITY_DIGEST,
        "rowDigest": ROW_DIGEST,
    }
    if {key: audit[key] for key in expected} != expected:
        raise ValueError("capture audit source or digest definition differs")
    _match(SHA256_PATTERN, audit["columnsSha256"], "capture columnsSha256")
    if _count(audit["columnCount"], "capture columnCount") < 1:
        raise ValueError("capture columnCount must be positive")
    rows = audit["rows"]
    if not isinstance(rows, list):
        raise ValueError("capture rows must be a list")
    previous = None
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != 2
            or not all(isinstance(part, str) and SHA256_PATTERN.fullmatch(part) for part in row)
        ):
            raise ValueError("each capture row is an [identity digest, row digest] pair")
        if previous is not None and row[0] <= previous:
            raise ValueError("capture rows must be strictly ordered by identity digest")
        previous = row[0]
    if _count(audit["rowCount"], "capture rowCount") != len(rows):
        raise ValueError("capture rowCount does not match its rows")
    if audit["rowsSha256"] != rows_sha256(rows):
        raise ValueError("capture rowsSha256 does not match its rows")
    grants = _object(capture["grants"], _GRANTS_KEYS, "capture grants")
    if grants["role"] != APP_ROLE:
        raise ValueError("capture grants must be the app role's")
    if grants["source"] != GRANTS_SOURCE or grants["effectiveSource"] != EFFECTIVE_SOURCE:
        raise ValueError("capture grant sources differ")
    for key in _GRANT_LISTS:
        _privileges(grants[key], key)
    if not set(grants["effectiveColumnPrivileges"]) <= set(COLUMN_PRIVILEGES):
        raise ValueError("effectiveColumnPrivileges holds a non-column privilege")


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


def grant_findings(grants: dict[str, Any]) -> tuple[bool, list[str]]:
    """Whether INSERT is effective, and every privilege beyond INSERT.

    Both the information_schema snapshot (direct grants) and the effective
    privileges count: a privilege beyond INSERT in either is a violation, and
    INSERT must be effective at table level.
    """
    extra: set[str] = set()
    for key in _GRANT_LISTS:
        extra |= set(grants[key]) - {"INSERT"}
    return "INSERT" in grants["effectiveTablePrivileges"], sorted(extra)


def _endpoint_summary(capture: dict[str, Any]) -> dict[str, Any]:
    audit = capture["audit"]
    grants = capture["grants"]
    insert_granted, extra = grant_findings(grants)
    summary = {
        "observationId": capture["observationId"],
        "codeSha": capture["codeSha"],
        "collectorSha256": capture["collectorSha256"],
        "snapshotTakenAt": capture["snapshotTakenAt"],
        "snapshotSha256": capture["database"]["snapshotSha256"],
        "migrationHead": capture["database"]["migrationHead"],
        "reader": dict(capture["reader"]),
        "columnsSha256": audit["columnsSha256"],
        "rowCount": audit["rowCount"],
        "rowsSha256": audit["rowsSha256"],
    }
    summary.update({key: list(grants[key]) for key in _GRANT_LISTS})
    summary.update(
        {
            "insertGranted": insert_granted,
            "extraPrivileges": extra,
            "insertOnly": insert_granted and not extra,
        }
    )
    return summary


def check_pair(start: dict[str, Any], end: dict[str, Any]) -> None:
    """Refuse a pair that is not one database observed at two ordered points."""
    validate_capture(start)
    validate_capture(end)
    if start["endpoint"] != "start" or end["endpoint"] != "end":
        raise ValueError("the captures are not a start and an end endpoint")
    if start["observationId"] == end["observationId"]:
        raise ValueError("the two endpoints must be distinct observations")
    if start["targetClass"] != end["targetClass"]:
        raise ValueError("the endpoints have different target classes")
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


def o8_outcome(endpoints: dict[str, Any], metrics: dict[str, int] | None) -> dict[str, Any]:
    """The O8 row, determined entirely by the endpoint summaries and metrics.

    ``metrics`` is None exactly when the row comparison is unavailable.  Grant
    findings are judged per endpoint either way, so a proven grant violation
    survives a column change.  The reason text is generated here, so a stored
    reason is checked verbatim and no other text can be recorded.
    """
    problems = []
    if metrics is not None and metrics["netChange"]:
        problems.append(
            f"{metrics['changed']} start rows changed and {metrics['removed']} disappeared"
        )
    for side in ENDPOINTS:
        item = endpoints[side]
        if item["extraPrivileges"]:
            problems.append(
                f"the app role held {', '.join(item['extraPrivileges'])} beyond INSERT "
                f"on audit_events at the {side} endpoint"
            )
        if not item["insertGranted"]:
            problems.append(f"the app role lacked INSERT on audit_events at the {side} endpoint")
    result: dict[str, Any] = {
        "recordOnly": True,
        "rowComparison": ROW_COMPARED if metrics is not None else ROW_UNAVAILABLE,
    }
    if metrics is not None:
        result["metrics"] = dict(metrics)
    result["endpoints"] = deepcopy(endpoints)
    if metrics is None:
        unavailable = f"row comparison unavailable: {COLUMNS_CHANGED}"
        if problems:
            reason = "; ".join(problems + [unavailable])
            return {"status": "MEASURED_FAIL", "reason": reason, **result}
        return {"status": "NOT_OBSERVED", "reason": unavailable, **result}
    if problems:
        return {"status": "MEASURED_FAIL", "reason": "; ".join(problems), **result}
    return {"status": "RECORDED_ONLY", "reason": RECORDED_REASON, **result}


def evaluate(start: dict[str, Any] | None, end: dict[str, Any] | None) -> dict[str, Any]:
    if start is None or end is None:
        return {"status": "NOT_OBSERVED", "reason": MISSING_ENDPOINT_REASON}
    check_pair(start, end)
    endpoints = {"start": _endpoint_summary(start), "end": _endpoint_summary(end)}
    metrics = None
    if start["audit"]["columnsSha256"] == end["audit"]["columnsSha256"]:
        metrics = compare_rows(start["audit"]["rows"], end["audit"]["rows"])
    return o8_outcome(endpoints, metrics)


def _binding(evidence: dict[str, Any]) -> dict[str, Any]:
    source = evidence["source"]
    endpoints = source["endpoints"]
    return {
        "codeSha": evidence["codeSha"],
        "collectorSha256": evidence["provenance"]["collectorSha256"],
        "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
        "targetClass": source["targetClass"],
        "start": endpoints["start"],
        "end": endpoints["end"],
    }


def build_evidence(
    *, start: dict[str, Any], end: dict[str, Any], provenance: dict[str, Any]
) -> dict[str, Any]:
    observation = evaluate(start, end)
    observations = {"O8": observation}
    verdict = overall_verdict(observations, REQUIRED_OBSERVATIONS)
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
            "targetClass": start["targetClass"],
            "sourceStartedAt": start["snapshotTakenAt"],
            "sourceFinishedAt": end["snapshotTakenAt"],
            "database": {
                "databaseIdentitySha256": end["database"]["databaseIdentitySha256"],
                "databaseNameSha256": end["database"]["databaseNameSha256"],
                "snapshotSha256": end["database"]["snapshotSha256"],
                "systemIdentifierObserved": end["database"]["systemIdentifierObserved"],
                "startSnapshotSha256": start["database"]["snapshotSha256"],
            },
            "endpoints": deepcopy(observation["endpoints"]),
        },
        "observations": observations,
        "excludedBoundaries": deepcopy(O8_PRIME_EXCLUDED),
    }
    evidence["source"]["inputBindingSha256"] = input_binding_sha256(_binding(evidence))
    validate_evidence(evidence)
    return evidence


def _validate_endpoint(item: Any, side: str) -> None:
    name = f"{side} endpoint"
    _object(item, _ENDPOINT_KEYS, name)
    _match(_OBSERVATION_ID, item["observationId"], f"{name} observationId")
    _match(COMMIT_PATTERN, item["codeSha"], f"{name} codeSha")
    _match(SHA256_PATTERN, item["collectorSha256"], f"{name} collectorSha256")
    _match(_MICRO_TIMESTAMP, item["snapshotTakenAt"], f"{name} snapshotTakenAt")
    _match(SHA256_PATTERN, item["snapshotSha256"], f"{name} snapshotSha256")
    _migration_head(item["migrationHead"], f"{name} migrationHead")
    _validate_reader(item["reader"], f"{name} reader")
    _match(SHA256_PATTERN, item["columnsSha256"], f"{name} columnsSha256")
    _count(item["rowCount"], f"{name} rowCount")
    _match(SHA256_PATTERN, item["rowsSha256"], f"{name} rowsSha256")
    grants = {key: _privileges(item[key], f"{name} {key}") for key in _GRANT_LISTS}
    insert_granted, extra = grant_findings(grants)
    if (
        item["insertGranted"] is not insert_granted
        or item["extraPrivileges"] != extra
        or item["insertOnly"] is not (insert_granted and not extra)
    ):
        raise ValueError(f"{name} grant findings do not follow from its privileges")


def validate_evidence(evidence: dict[str, Any]) -> None:
    """The closed evidence schema, with every derived field recomputed."""
    _object(evidence, _EVIDENCE_KEYS, "evidence")
    validate_common(
        evidence,
        schema_version=SCHEMA_VERSION,
        criteria=CRITERIA,
        required=REQUIRED_OBSERVATIONS,
    )
    if evidence["taskIds"] != ["S08-DB"]:
        raise ValueError("O8 evidence belongs to S08-DB")
    if evidence["doneEvidence"] is not False:
        raise ValueError("O8 is record-only and never done evidence")
    provenance = _object(evidence["provenance"], _PROVENANCE_KEYS, "provenance")
    if provenance["branch"] is not None:
        _match(_BRANCH, provenance["branch"], "provenance branch")
    _match(_EXECUTOR, provenance["executor"], "provenance executor")
    _match(SHA256_PATTERN, provenance["collectorSha256"], "provenance collectorSha256")
    source = _object(evidence["source"], _SOURCE_KEYS, "source")
    if source["kind"] != SOURCE_KIND:
        raise ValueError("source kind mismatch")
    if source["targetClass"] not in TARGET_CLASSES:
        raise ValueError("source targetClass must be disposable")
    database = _object(source["database"], _SOURCE_DATABASE_KEYS, "source database")
    _match(SHA256_PATTERN, database["startSnapshotSha256"], "source startSnapshotSha256")
    endpoints = _object(source["endpoints"], ENDPOINTS, "source endpoints")
    for side in ENDPOINTS:
        _validate_endpoint(endpoints[side], side)
    if source["inputBindingSha256"] != input_binding_sha256(_binding(evidence)):
        raise ValueError("source.inputBindingSha256 does not match the emitted endpoints")
    if endpoints["start"]["observationId"] == endpoints["end"]["observationId"]:
        raise ValueError("the two endpoints must be distinct observations")
    if endpoints["start"]["collectorSha256"] != endpoints["end"]["collectorSha256"]:
        raise ValueError("the endpoints were captured by different capture code")
    if parse_timestamp(endpoints["start"]["snapshotTakenAt"]) >= parse_timestamp(
        endpoints["end"]["snapshotTakenAt"]
    ):
        raise ValueError("the start snapshot is not earlier than the end snapshot")
    if source["sourceStartedAt"] != endpoints["start"]["snapshotTakenAt"] or (
        source["sourceFinishedAt"] != endpoints["end"]["snapshotTakenAt"]
    ):
        raise ValueError("the source window is not the two endpoint snapshots")
    if database["snapshotSha256"] != endpoints["end"]["snapshotSha256"] or (
        database["startSnapshotSha256"] != endpoints["start"]["snapshotSha256"]
    ):
        raise ValueError("the database snapshots are not the endpoint snapshots")
    if evidence["excludedBoundaries"] != O8_PRIME_EXCLUDED:
        raise ValueError("O8' must remain explicitly excluded")
    observations = evidence["observations"]
    if not isinstance(observations, dict) or set(observations) != {"O8"}:
        raise ValueError("this evidence carries O8 only")
    _validate_o8(observations["O8"], endpoints)


def _check_metrics_against_digests(
    metrics: dict[str, int], start: dict[str, Any], end: dict[str, Any]
) -> None:
    """What the endpoint digests prove about the metrics without the captures.

    The evidence keeps one aggregate digest per endpoint, not the row pairs, so
    arbitrary per-row metrics cannot be recomputed here.  Two contradictions are
    still determinate: identical row sets (nothing changed, removed or added)
    have identical aggregate digests and counts, and identical aggregate digests
    mean identical row sets.  A different digest alone is compatible with
    legitimate additions, so it is not refused.
    """
    unchanged = metrics["changed"] == metrics["removed"] == metrics["added"] == 0
    same_digest = start["rowsSha256"] == end["rowsSha256"]
    if unchanged and (not same_digest or start["rowCount"] != end["rowCount"]):
        raise ValueError("O8 metrics claim identical row sets but the endpoint row digests differ")
    if same_digest and (not unchanged or start["rowCount"] != end["rowCount"]):
        raise ValueError(
            "O8 endpoint row digests are identical but the metrics or counts claim a difference"
        )


def _validate_o8(o8: Any, endpoints: dict[str, Any]) -> None:
    """The O8 row must equal the one its endpoints and metrics determine."""
    if not isinstance(o8, dict):
        raise ValueError("O8 must be a JSON object")
    if o8.get("status") not in {"RECORDED_ONLY", "MEASURED_FAIL", "NOT_OBSERVED"}:
        raise ValueError("O8 is record-only: it can be recorded or fail, never pass")
    comparable = endpoints["start"]["columnsSha256"] == endpoints["end"]["columnsSha256"]
    metrics = None
    if comparable:
        metrics = _object(o8.get("metrics"), _METRIC_KEYS, "O8 metrics")
        for key in _METRIC_KEYS:
            _count(metrics[key], f"O8 metric {key}")
        if metrics["netChange"] != metrics["changed"] + metrics["removed"]:
            raise ValueError("O8 netChange must be changed + removed")
        start_total = metrics["preserved"] + metrics["changed"] + metrics["removed"]
        if start_total != endpoints["start"]["rowCount"]:
            raise ValueError("O8 start rows are not fully accounted for")
        end_total = metrics["preserved"] + metrics["changed"] + metrics["added"]
        if end_total != endpoints["end"]["rowCount"]:
            raise ValueError("O8 end rows are not fully accounted for")
        _check_metrics_against_digests(metrics, endpoints["start"], endpoints["end"])
    elif "metrics" in o8:
        raise ValueError("incomparable endpoints carry no row metrics")
    if o8 != o8_outcome(endpoints, metrics):
        raise ValueError("the O8 status or reason does not follow from its metrics and grants")


def render_markdown(evidence: dict[str, Any]) -> str:
    o8 = evidence["observations"]["O8"]
    source = evidence["source"]
    start, end = source["endpoints"]["start"], source["endpoints"]["end"]
    lines = [
        "# S08-DB O8 two-point record-only comparison",
        "",
        f"- verdict: **{evidence['verdict']}** · acceptanceClaim: `false` · doneEvidence: `false`",
        f"- code SHA: `{evidence['codeSha']}` · criteria: v{CRITERIA_VERSION} @ `{CRITERIA_HEAD[:12]}`",
        f"- target class: `{source['targetClass']}` (not an operational capture)",
        f"- database identity: `{source['database']['databaseIdentitySha256']}`",
        f"- window: `{source['sourceStartedAt']}` .. `{source['sourceFinishedAt']}` · binding `{source['inputBindingSha256']}`",
        f"- O8: **{o8['status']}** — {o8['reason']}",
        f"- row comparison: `{o8['rowComparison']}`",
        "",
        "| endpoint | observation | rows | rows digest | direct grants | effective table | effective column |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, item in (("start", start), ("end", end)):
        lines.append(
            f"| {name} | `{item['observationId']}` | {item['rowCount']} | "
            f"`{item['rowsSha256'][:16]}` | {', '.join(item['tablePrivileges']) or '(none)'} | "
            f"{', '.join(item['effectiveTablePrivileges']) or '(none)'} | "
            f"{', '.join(item['effectiveColumnPrivileges']) or '(none)'} |"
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

DISPOSABLE_ONLY = (
    "capture is available only on a disposable fixture database: no reviewed "
    "least-privilege complete reader exists for an operational target (see the "
    "module docstring); pass --disposable-target to confirm the target is disposable"
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = result.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="read one endpoint (disposable targets only)")
    capture.add_argument("--endpoint", choices=ENDPOINTS, required=True)
    capture.add_argument("--observation-id", required=True)
    capture.add_argument("--out", type=Path, required=True)
    capture.add_argument("--dsn-env", choices=DSN_ENVIRONMENTS, default="INV_AUDIT_DSN")
    capture.add_argument("--executor", default="Claude")
    capture.add_argument(
        "--disposable-target",
        action="store_true",
        help="confirm the target is a disposable fixture database, not an operational one",
    )
    compare = commands.add_parser("compare", help="compare a start and an end capture")
    compare.add_argument("--start", type=Path, required=True)
    compare.add_argument("--end", type=Path, required=True)
    compare.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    compare.add_argument("--label")
    compare.add_argument("--executor", default="Claude")
    return result


def _clean_provenance(executor: str) -> dict[str, Any] | None:
    if not _EXECUTOR.fullmatch(executor):
        print("executor must be 1-64 safe characters", file=sys.stderr)
        return None
    provenance = _collect_provenance_at_root(executor)
    if not provenance.get("working_tree_clean_status") or not provenance.get("content_clean_diff"):
        print("a clean committed working tree is required", file=sys.stderr)
        return None
    return provenance


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "capture":
        if not args.disposable_target:
            print(DISPOSABLE_ONLY, file=sys.stderr)
            return 2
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
                target_class="disposable",
            )
            path = write_capture(capture, args.out)
        except Exception as error:
            # Database errors can echo connection details; keep the class only.
            print(f"capture unavailable: {type(error).__name__}", file=sys.stderr)
            return 2
        print(json.dumps({"capture": str(path), "rows": capture["audit"]["rowCount"]}))
        return 0
    if args.label is not None and not _LABEL.fullmatch(args.label):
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
        print(f"comparison unavailable: {type(error).__name__}", file=sys.stderr)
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
