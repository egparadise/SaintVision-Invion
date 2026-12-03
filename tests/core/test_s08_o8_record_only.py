"""S08-DB O8 two-point, record-only comparison: local fixtures, no database."""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import hashlib
import json

import pytest

from tools import collect_s04_s08_operational_evidence as s04_s08
from tools import compare_s08_o8_record_only as o8
from tools import operational_evidence as shared


CODE = "1" * 40
COLUMNS = [
    {"name": "event_id", "type": "character varying(64)"},
    {"name": "occurred_at", "type": "timestamp with time zone"},
    {"name": "detail", "type": "jsonb"},
]
INSERT_ONLY = {"table": ["INSERT"], "column": ["INSERT"]}
READER = {"superuser": True, "bypassRls": False}


def _provenance(commit=CODE):
    return {
        "commit_sha": commit,
        "branch": "disposable-o8",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "Claude",
    }


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _rows(rows):
    """{name: content} -> sorted [identity digest, row digest] pairs."""
    return sorted([_digest("id:" + name), _digest("row:" + body)] for name, body in rows.items())


def _identity(database="db-a", snapshot="snap"):
    return {
        "databaseIdentitySha256": _digest(database),
        "databaseNameSha256": _digest("name-" + database),
        "systemIdentifierObserved": True,
        "databaseOid": "16384",
        "serverVersionNum": "160004",
        "migrationHead": "0070_outbox_disposition",
        "transactionIsolation": "repeatable read",
        "transactionReadOnly": "on",
        "snapshotSha256": _digest(snapshot),
        "observedAt": "2026-12-03T01:00:00Z",
    }


def _read(endpoint, rows, *, at, database="db-a", privileges=INSERT_ONLY, columns=COLUMNS):
    """What read_capture returns.  Effective privileges default to the direct ones."""
    return {
        "snapshotTakenAt": at,
        "identity": _identity(database, snapshot=endpoint + at),
        "reader": dict(READER),
        "columns": columns,
        "rows": _rows(rows),
        "grants": {
            "role": "inv_app",
            "source": o8.GRANTS_SOURCE,
            "tablePrivileges": privileges["table"],
            "columnPrivileges": privileges["column"],
            "effectiveSource": o8.EFFECTIVE_SOURCE,
            "effectiveTablePrivileges": privileges.get("effectiveTable", privileges["table"]),
            "effectiveColumnPrivileges": privileges.get("effectiveColumn", privileges["column"]),
        },
    }


def _capture(
    endpoint,
    rows,
    *,
    at,
    observation=None,
    database="db-a",
    privileges=INSERT_ONLY,
    columns=COLUMNS,
):
    read = _read(endpoint, rows, at=at, database=database, privileges=privileges, columns=columns)
    return o8.build_capture(
        read=read,
        endpoint=endpoint,
        observation_id=observation or f"window-1-{endpoint}",
        provenance=_provenance(),
    )


START_AT = "2026-12-03T01:00:00.000001Z"
END_AT = "2026-12-03T02:00:00.000000Z"
BASE = {"a": "alpha", "b": "bravo", "c": "charlie"}


def _pair(end_rows=None, *, start_rows=BASE, **end_options):
    start = _capture("start", start_rows, at=START_AT)
    end = _capture("end", BASE if end_rows is None else end_rows, at=END_AT, **end_options)
    return start, end


def _evidence(end_rows=None, **end_options):
    start, end = _pair(end_rows, **end_options)
    return o8.build_evidence(start=start, end=end, provenance=_provenance())


def _refused(evidence, tmp_path, match=None):
    with pytest.raises(ValueError, match=match):
        o8.validate_evidence(evidence)
    with pytest.raises(ValueError, match=match):
        o8.write_evidence(evidence, tmp_path / "out", "refused")
    assert not (tmp_path / "out").exists()


# ----------------------------------------------------------- criteria binding


def test_criteria_binding_matches_the_registered_document():
    assert o8.CRITERIA == {
        "version": s04_s08.CRITERIA_VERSION,
        "sourceHead": s04_s08.CRITERIA_HEAD,
        "path": s04_s08.CRITERIA_PATH,
    }
    text = (shared.REPO_ROOT / o8.CRITERIA_PATH).read_text(encoding="utf-8")
    assert f'version: "{o8.CRITERIA_VERSION}"' in text
    row = next(line for line in text.splitlines() if line.startswith("| **O8** |"))
    assert "audit_events" in row and "role_table_grants" in row and "INSERT only" in row


def test_a_missing_endpoint_is_the_collectors_o8_placeholder():
    start, end = _pair()
    placeholder = s04_s08.default_unobserved()["O8"]
    assert o8.evaluate(None, end) == placeholder
    assert o8.evaluate(start, None) == placeholder
    assert o8.evaluate(None, None) == placeholder


# ------------------------------------------------------------ legitimate cases


def test_unchanged_endpoints_are_recorded_not_passed(tmp_path):
    evidence = _evidence()
    item = evidence["observations"]["O8"]
    assert item["status"] == "RECORDED_ONLY"
    assert item["metrics"] == {
        "preserved": 3,
        "changed": 0,
        "removed": 0,
        "added": 0,
        "netChange": 0,
    }
    assert evidence["verdict"] == "NOT_OBSERVED"
    assert evidence["acceptanceClaim"] is False and evidence["doneEvidence"] is False
    assert shared.EXIT_BY_VERDICT[evidence["verdict"]] == 3
    json_path, md_path = o8.write_evidence(deepcopy(evidence), tmp_path, "unchanged")
    reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert reloaded == evidence
    o8.validate_evidence(reloaded)
    assert "RECORDED_ONLY" in md_path.read_text(encoding="utf-8")


def test_appended_audit_rows_are_legitimate_growth():
    evidence = _evidence({**BASE, "d": "delta", "e": "echo"})
    item = evidence["observations"]["O8"]
    assert item["status"] == "RECORDED_ONLY"
    assert item["metrics"]["added"] == 2 and item["metrics"]["netChange"] == 0
    endpoints = evidence["source"]["endpoints"]
    assert (endpoints["start"]["rowCount"], endpoints["end"]["rowCount"]) == (3, 5)


def test_an_empty_audit_table_at_both_points_is_recorded():
    evidence = _evidence({}, start_rows={})
    assert evidence["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert evidence["observations"]["O8"]["metrics"]["preserved"] == 0


def test_two_snapshots_with_identical_text_still_order_by_time():
    # An idle database can report the same txid snapshot at both points; the
    # endpoints are distinguished by observation id and snapshot instant.
    start, end = _pair()
    end["database"]["snapshotSha256"] = start["database"]["snapshotSha256"]
    evidence = o8.build_evidence(start=start, end=end, provenance=_provenance())
    assert evidence["observations"]["O8"]["status"] == "RECORDED_ONLY"


def test_an_update_restored_inside_the_window_is_invisible():
    """T5: the record-only boundary.  An UPDATE that is restored, and a DELETE
    followed by re-inserting the same row, leave the endpoints identical, so O8
    reports no net change -- and that is why it is never a pass."""
    evidence = _evidence(dict(BASE))
    assert evidence["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert evidence["verdict"] != "PASS"


# ---------------------------------------------------------------- violations


@pytest.mark.parametrize(
    ("end_rows", "metrics"),
    [
        ({**BASE, "b": "bravo-edited"}, {"changed": 1, "removed": 0, "added": 0}),
        ({"a": "alpha", "c": "charlie"}, {"changed": 0, "removed": 1, "added": 0}),
        ({"a": "alpha", "c": "charlie", "z": "zulu"}, {"changed": 0, "removed": 1, "added": 1}),
        ({**BASE, "a": "x", "b": "y", "c": "z"}, {"changed": 3, "removed": 0, "added": 0}),
    ],
    ids=["changed-equal-count", "deleted", "replaced-equal-count", "all-changed"],
)
def test_net_change_is_a_measured_failure(end_rows, metrics, tmp_path):
    evidence = _evidence(end_rows)
    item = evidence["observations"]["O8"]
    assert item["status"] == "MEASURED_FAIL"
    assert {key: item["metrics"][key] for key in metrics} == metrics
    assert item["metrics"]["netChange"] == metrics["changed"] + metrics["removed"]
    assert evidence["verdict"] == "FAIL"
    json_path, _ = o8.write_evidence(deepcopy(evidence), tmp_path, "fail")
    o8.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("side", "privileges"),
    [
        ("end", {"table": ["INSERT", "UPDATE"], "column": ["INSERT", "UPDATE"]}),
        ("start", {"table": ["INSERT", "UPDATE"], "column": ["INSERT", "UPDATE"]}),
        ("end", {"table": ["INSERT"], "column": ["INSERT", "UPDATE"]}),
        ("end", {"table": ["INSERT", "SELECT"], "column": ["INSERT", "SELECT"]}),
        ("end", {"table": ["DELETE", "INSERT"], "column": ["INSERT"]}),
        ("end", {"table": ["INSERT", "TRUNCATE"], "column": ["INSERT"]}),
        ("end", {"table": [], "column": []}),
        (
            "end",
            {
                "table": ["INSERT"],
                "column": ["INSERT"],
                "effectiveTable": ["INSERT", "UPDATE"],
                "effectiveColumn": ["INSERT", "UPDATE"],
            },
        ),
        (
            "start",
            {
                "table": ["INSERT"],
                "column": ["INSERT"],
                "effectiveTable": ["INSERT"],
                "effectiveColumn": ["INSERT", "SELECT"],
            },
        ),
        (
            "end",
            {
                "table": ["INSERT"],
                "column": ["INSERT"],
                "effectiveTable": ["DELETE", "INSERT", "SELECT", "UPDATE"],
                "effectiveColumn": ["INSERT", "SELECT", "UPDATE"],
            },
        ),
    ],
    ids=[
        "update-at-end",
        "update-at-start",
        "column-update",
        "select-regranted",
        "delete",
        "truncate",
        "no-insert",
        "inherited-update",
        "public-column-select",
        "predefined-role",
    ],
)
def test_grants_other_than_insert_only_fail(side, privileges):
    start = _capture(
        "start", BASE, at=START_AT, privileges=privileges if side == "start" else INSERT_ONLY
    )
    end = _capture("end", BASE, at=END_AT, privileges=privileges if side == "end" else INSERT_ONLY)
    evidence = o8.build_evidence(start=start, end=end, provenance=_provenance())
    item = evidence["observations"]["O8"]
    assert item["status"] == "MEASURED_FAIL"
    assert item["metrics"]["netChange"] == 0
    summary = evidence["source"]["endpoints"][side]
    assert summary["insertOnly"] is False
    for privilege in summary["extraPrivileges"]:
        assert privilege in item["reason"] and f"at the {side} endpoint" in item["reason"]
    if summary["extraPrivileges"]:
        assert "beyond INSERT" in item["reason"]
    assert ("lacked INSERT" in item["reason"]) is (not summary["insertGranted"])


def test_effective_only_privileges_are_violations_even_with_direct_insert_only():
    """The reviewer's controls: inherited table UPDATE and PUBLIC SELECT(detail)
    leave the direct information_schema rows at [INSERT]; the effective checks
    still see them."""
    for effective in (
        {"effectiveTable": ["INSERT", "UPDATE"], "effectiveColumn": ["INSERT", "UPDATE"]},
        {"effectiveTable": ["INSERT"], "effectiveColumn": ["INSERT", "SELECT"]},
    ):
        evidence = _evidence(privileges={**INSERT_ONLY, **effective})
        end = evidence["source"]["endpoints"]["end"]
        assert end["tablePrivileges"] == end["columnPrivileges"] == ["INSERT"]
        assert end["insertOnly"] is False and end["extraPrivileges"] != []
        assert evidence["observations"]["O8"]["status"] == "MEASURED_FAIL"


def test_missing_insert_has_its_own_diagnostic():
    evidence = _evidence(privileges={"table": [], "column": []})
    item = evidence["observations"]["O8"]
    assert item["status"] == "MEASURED_FAIL"
    assert item["reason"] == "the app role lacked INSERT on audit_events at the end endpoint"
    assert "beyond INSERT" not in item["reason"]
    # Direct INSERT without effective INSERT (not reachable in PostgreSQL, but
    # the effective check is the one that decides).
    evidence = _evidence(privileges={**INSERT_ONLY, "effectiveTable": []})
    assert "lacked INSERT" in evidence["observations"]["O8"]["reason"]


DRIFTED = COLUMNS + [{"name": "added_later", "type": "text"}]


def test_changed_columns_make_the_digests_incomparable(tmp_path):
    evidence = _evidence({**BASE, "a": "alpha+column"}, columns=DRIFTED)
    item = evidence["observations"]["O8"]
    assert item["status"] == "NOT_OBSERVED" and "metrics" not in item
    assert item["rowComparison"] == o8.ROW_UNAVAILABLE
    assert item["reason"] == "row comparison unavailable: " + o8.COLUMNS_CHANGED
    json_path, _ = o8.write_evidence(deepcopy(evidence), tmp_path, "drift")
    o8.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(
    ("privileges", "fragment"),
    [
        ({"table": ["INSERT", "UPDATE"], "column": ["INSERT", "UPDATE"]}, "UPDATE beyond INSERT"),
        ({**INSERT_ONLY, "effectiveColumn": ["INSERT", "SELECT"]}, "SELECT beyond INSERT"),
        ({"table": [], "column": []}, "lacked INSERT"),
    ],
    ids=["direct-update", "public-select", "no-insert"],
)
def test_a_grant_violation_survives_a_column_change(privileges, fragment, tmp_path):
    evidence = _evidence(columns=DRIFTED, privileges=privileges)
    item = evidence["observations"]["O8"]
    assert item["status"] == "MEASURED_FAIL" and evidence["verdict"] == "FAIL"
    assert item["rowComparison"] == o8.ROW_UNAVAILABLE and "metrics" not in item
    assert fragment in item["reason"] and item["reason"].endswith(o8.COLUMNS_CHANGED)
    json_path, _ = o8.write_evidence(deepcopy(evidence), tmp_path, "drift-fail")
    o8.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))
    # The violation cannot be hidden by relabelling it unobserved.
    evidence["observations"]["O8"]["status"] = "NOT_OBSERVED"
    evidence["observations"]["O8"]["reason"] = "row comparison unavailable: " + o8.COLUMNS_CHANGED
    _refused(_verdict(evidence), tmp_path / "relabelled", "does not follow")


# --------------------------------------------------------- identity, ordering


@pytest.mark.parametrize(
    "build",
    [
        lambda: (
            _capture("start", BASE, at=START_AT),
            _capture("end", BASE, at=END_AT, database="db-b"),
        ),
        lambda: (_capture("start", BASE, at=END_AT), _capture("end", BASE, at=START_AT)),
        lambda: (_capture("start", BASE, at=START_AT), _capture("end", BASE, at=START_AT)),
        lambda: (_capture("end", BASE, at=START_AT), _capture("start", BASE, at=END_AT)),
        lambda: (_capture("start", BASE, at=START_AT), _capture("start", BASE, at=END_AT)),
        lambda: (
            _capture("start", BASE, at=START_AT, observation="same"),
            _capture("end", BASE, at=END_AT, observation="same"),
        ),
    ],
    ids=[
        "wrong-database",
        "reversed-time",
        "same-instant",
        "swapped-labels",
        "two-starts",
        "same-id",
    ],
)
def test_a_pair_that_is_not_two_ordered_points_of_one_database_is_refused(build, tmp_path):
    start, end = build()
    with pytest.raises(ValueError):
        o8.build_evidence(start=start, end=end, provenance=_provenance())


def test_captures_from_different_capture_code_are_refused():
    start, end = _pair()
    end["collectorSha256"] = "f" * 64
    with pytest.raises(ValueError, match="different capture code"):
        o8.check_pair(start, end)


# ------------------------------------------------------- capture completeness


def _edited_capture(edit):
    capture = _capture("start", BASE, at=START_AT)
    edit(capture)
    return capture


@pytest.mark.parametrize(
    "edit",
    [
        lambda c: c["audit"]["rows"].reverse(),
        lambda c: c["audit"]["rows"].append(list(c["audit"]["rows"][-1])),
        lambda c: c["audit"]["rows"].pop(),
        lambda c: c["audit"].__setitem__("rowCount", 2),
        lambda c: c["audit"].__setitem__("rowsSha256", "0" * 64),
        lambda c: c["audit"]["rows"][0].__setitem__(1, "0" * 64),
        lambda c: c["audit"]["rows"][0].__setitem__(1, "not-a-digest"),
        lambda c: c["audit"].__setitem__("rowDigest", "md5"),
        lambda c: c["database"].__setitem__("transactionIsolation", "read committed"),
        lambda c: c["database"].__setitem__("transactionReadOnly", "off"),
        lambda c: c["database"].__setitem__("systemIdentifierObserved", False),
        lambda c: c["grants"].__setitem__("tablePrivileges", ["UPDATE", "INSERT"]),
        lambda c: c["grants"].__setitem__("tablePrivileges", ["INSERT", "OWNERSHIP"]),
        lambda c: c["grants"].__setitem__("role", "inv_kernel"),
        lambda c: c.__setitem__("snapshotTakenAt", "2026-12-03T01:00:00Z"),
        lambda c: c.__setitem__("observationId", ""),
        lambda c: c.__setitem__("endpoint", "middle"),
        lambda c: c.__setitem__("rawAuditDetail", {"detail": "secret body"}),
        lambda c: c["audit"].__setitem__("rawAuditDetail", "secret body"),
        lambda c: c["database"].__setitem__("host", "db.internal"),
        lambda c: c["grants"].__setitem__("note", "free text"),
        lambda c: c["reader"].__setitem__("login", "collector"),
        lambda c: c["grants"].pop("effectiveTablePrivileges"),
        lambda c: c.__setitem__("targetClass", "operational"),
        lambda c: c["database"].__setitem__("migrationHead", "0070 -- see note"),
        lambda c: c["database"].__setitem__("databaseOid", "pg_database"),
        lambda c: c["database"].__setitem__("observedAt", "yesterday"),
        lambda c: c["grants"].__setitem__("effectiveColumnPrivileges", ["INSERT", "TRUNCATE"]),
        lambda c: c["grants"].__setitem__("effectiveSource", "trust me"),
        lambda c: c["reader"].__setitem__("superuser", "yes"),
        lambda c: c.__setitem__("codeSha", "main"),
    ],
    ids=[
        "unordered",
        "duplicate-identity",
        "row-dropped",
        "count-edited",
        "aggregate-edited",
        "row-digest-edited",
        "row-digest-malformed",
        "digest-definition",
        "not-repeatable-read",
        "not-read-only",
        "no-system-identifier",
        "unsorted-privileges",
        "unknown-privilege",
        "other-role",
        "second-precision",
        "unnamed",
        "unknown-endpoint",
        "extra-top-level-field",
        "extra-audit-field",
        "extra-database-field",
        "extra-grants-field",
        "extra-reader-field",
        "missing-effective-grants",
        "operational-target",
        "free-text-migration-head",
        "free-text-oid",
        "free-text-observed-at",
        "table-privilege-on-columns",
        "effective-source",
        "reader-flag-not-boolean",
        "code-sha-not-commit",
    ],
)
def test_an_incomplete_or_inconsistent_capture_is_refused(edit, tmp_path):
    capture = _edited_capture(edit)
    with pytest.raises(ValueError):
        o8.validate_capture(capture)
    with pytest.raises(ValueError):
        o8.write_capture(capture, tmp_path / "capture.json")
    assert not (tmp_path / "capture.json").exists()


def test_build_capture_projects_only_approved_fields(tmp_path):
    read = _read("start", BASE, at=START_AT)
    read["rawAuditDetail"] = "secret body"
    read["identity"]["databaseName"] = "o8-name-marker"
    read["reader"]["login"] = "o8-login-marker"
    read["grants"]["note"] = "free text"
    capture = o8.build_capture(
        read=read, endpoint="start", observation_id="w-start", provenance=_provenance()
    )
    path = o8.write_capture(capture, tmp_path / "start.json")
    text = path.read_text(encoding="utf-8")
    for leaked in ("rawAuditDetail", "secret", "o8-login-marker", "free text", "o8-name-marker"):
        assert leaked not in text
    assert set(json.loads(text)) == set(o8._CAPTURE_KEYS)
    assert capture["targetClass"] == "disposable" and capture["reader"] == READER


def test_build_capture_refuses_an_operational_target_class():
    with pytest.raises(ValueError, match="disposable"):
        o8.build_capture(
            read=_read("start", BASE, at=START_AT),
            endpoint="start",
            observation_id="w-start",
            provenance=_provenance(),
            target_class="operational",
        )


def test_a_capture_round_trips_and_is_never_overwritten(tmp_path):
    capture = _capture("start", BASE, at=START_AT)
    path = o8.write_capture(capture, tmp_path / "start.json")
    assert json.loads(path.read_text(encoding="utf-8")) == capture
    with pytest.raises(ValueError, match="overwrite"):
        o8.write_capture(capture, path)


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows


class _FakeConnection:
    """Answers the capture's statements from fixed values, in order."""

    def __init__(
        self,
        *,
        snapshots=("10:12:", "10:12:", "10:12:"),
        role=(True, True),
        member=False,
        server="160004",
        effective=None,
    ):
        self.snapshots = list(snapshots)
        self.role = role
        self.member = member
        self.server = server
        self.effective = effective or {"table": ["INSERT"], "column": ["INSERT"]}
        self.at = dt.datetime(2026, 12, 3, 1, 0, 0, 123456, tzinfo=dt.timezone.utc)
        self.calls = []
        self.params = {}

    def execute(self, sql, params=None):
        self.calls.append(sql)
        self.params[sql] = params
        if "pg_auth_members" in sql:
            return _Result(
                [{"superuser": False, "bypass_rls": True, "app_role_member": self.member}]
            )
        if "has_table_privilege" in sql:
            allowed = [p for p in params["privileges"] if p in self.effective["table"]]
            return _Result([{"privilege": p} for p in allowed])
        if "has_column_privilege" in sql:
            allowed = [p for p in params["privileges"] if p in self.effective["column"]]
            return _Result([{"privilege": p} for p in allowed])
        if "txid_current_snapshot()::text AS snapshot_id\n" in sql or sql == o8.SNAPSHOT_SQL:
            if sql == o8.SNAPSHOT_SQL:
                return _Result([{"taken_at": self.at, "snapshot_id": self.snapshots.pop(0)}])
        if "current_database()" in sql:
            return _Result(
                [
                    {
                        "database_name": "disposable",
                        "database_oid": "16384",
                        "server_version_num": self.server,
                        "transaction_isolation": "repeatable read",
                        "transaction_read_only": "on",
                        "snapshot_id": self.snapshots.pop(0),
                        "migration_head": "0070",
                        "observed_at": self.at,
                    }
                ]
            )
        if "pg_control_system" in sql:
            return _Result([{"system_identifier": "7000000000000000001"}])
        if "enabled_roles" in sql:
            return _Result([{"role_exists": self.role[0], "grants_visible": self.role[1]}])
        if "pg_attribute" in sql:
            return _Result([dict(item) for item in COLUMNS])
        if "FROM public.audit_events" in sql:
            return _Result([{"identity_sha256": i, "row_sha256": r} for i, r in _rows(BASE)])
        if "privilege_type" in sql:
            return _Result([{"privilege": "INSERT"}])
        raise AssertionError(sql)


def test_read_capture_binds_one_snapshot():
    connection = _FakeConnection()
    read = o8.read_capture(connection)
    capture = o8.build_capture(
        read=read, endpoint="start", observation_id="w-start", provenance=_provenance()
    )
    assert capture["database"]["snapshotSha256"] == _digest("10:12:")
    assert capture["snapshotTakenAt"] == "2026-12-03T01:00:00.123456Z"
    assert capture["audit"]["rowCount"] == 3
    assert capture["grants"]["tablePrivileges"] == ["INSERT"]
    assert capture["grants"]["effectiveTablePrivileges"] == ["INSERT"]
    assert capture["reader"] == {"superuser": False, "bypassRls": True}
    # The rows are read before the reader checks, so an RLS-filtered reader
    # fails on the read itself; the effective checks are bound to the app role.
    assert connection.calls.index(o8.AUDIT_ROWS_SQL) < connection.calls.index(o8.READER_SQL)
    table_params = connection.params[o8.EFFECTIVE_TABLE_SQL]
    assert table_params["role"] == "inv_app"
    assert table_params["privileges"] == list(o8.TABLE_PRIVILEGES_16)
    assert connection.params[o8.EFFECTIVE_COLUMN_SQL]["privileges"] == list(o8.COLUMN_PRIVILEGES)


def test_read_capture_asks_for_maintain_from_postgresql_17():
    connection = _FakeConnection(
        server="170002", effective={"table": ["INSERT", "MAINTAIN"], "column": ["INSERT"]}
    )
    read = o8.read_capture(connection)
    assert connection.params[o8.EFFECTIVE_TABLE_SQL]["privileges"][-1] == "MAINTAIN"
    assert read["grants"]["effectiveTablePrivileges"] == ["INSERT", "MAINTAIN"]
    capture = o8.build_capture(
        read=read, endpoint="end", observation_id="w-end", provenance=_provenance()
    )
    assert o8.grant_findings(capture["grants"]) == (True, ["MAINTAIN"])


def test_read_capture_reports_effective_privileges_the_direct_rows_miss():
    connection = _FakeConnection(
        effective={"table": ["INSERT", "UPDATE"], "column": ["INSERT", "SELECT", "UPDATE"]}
    )
    read = o8.read_capture(connection)
    assert read["grants"]["tablePrivileges"] == ["INSERT"]
    assert read["grants"]["effectiveTablePrivileges"] == ["INSERT", "UPDATE"]
    assert read["grants"]["effectiveColumnPrivileges"] == ["INSERT", "SELECT", "UPDATE"]


@pytest.mark.parametrize(
    ("connection", "match"),
    [
        (_FakeConnection(snapshots=("10:12:", "10:13:", "10:12:")), "capture snapshot"),
        (_FakeConnection(snapshots=("10:12:", "10:12:", "10:14:")), "changed during"),
        (_FakeConnection(role=(False, False)), "does not exist"),
        (_FakeConnection(role=(True, False)), "not visible"),
        (_FakeConnection(member=True), "member of, the app role"),
    ],
    ids=[
        "identity-other-snapshot",
        "snapshot-moved",
        "no-role",
        "grants-invisible",
        "app-role-member-reader",
    ],
)
def test_read_capture_refuses_an_unbound_or_partial_read(connection, match):
    with pytest.raises(ValueError, match=match):
        o8.read_capture(connection)


# ------------------------------------------------------------ evidence tamper


def _recorded():
    return _evidence({**BASE, "d": "delta"})


def _rebind(evidence):
    evidence["source"]["inputBindingSha256"] = shared.input_binding_sha256(o8._binding(evidence))
    return evidence


def _verdict(evidence):
    evidence["verdict"] = shared.overall_verdict(evidence["observations"], ["O8"])
    evidence["acceptanceClaim"] = evidence["verdict"] == "PASS"
    return evidence


@pytest.mark.parametrize(
    "edit",
    [
        lambda e: (
            _verdict(e)
            if e["observations"]["O8"].__setitem__("status", "MEASURED_PASS") is None
            else e
        ),
        lambda e: e.__setitem__("doneEvidence", True),
        lambda e: e["observations"]["O8"]["metrics"].__setitem__("added", 0),
        lambda e: e["observations"]["O8"]["metrics"].__setitem__("netChange", 1),
        lambda e: e["source"]["endpoints"]["end"].__setitem__("rowsSha256", "0" * 64),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"].__setitem__("insertOnly", False) is None
            else e
        ),
        lambda e: (
            _rebind(e) if e["source"]["endpoints"]["end"].__setitem__("rowCount", 3) is None else e
        ),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"].__setitem__("tablePrivileges", ["INSERT", "UPDATE"])
            is None
            else e
        ),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"].__setitem__("observationId", "window-1-start")
            is None
            else e
        ),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"].__setitem__("snapshotTakenAt", START_AT) is None
            else e
        ),
        lambda e: e["source"].__setitem__("inputBindingSha256", "0" * 64),
        lambda e: e.__setitem__("excludedBoundaries", {}),
        lambda e: e.__setitem__("taskIds", ["S04-DB", "S08-DB"]),
        lambda e: e["observations"].__setitem__(
            "O8_PRIME", {"status": "MEASURED_PASS", "reason": "x"}
        ),
        lambda e: e.__setitem__("rawAuditDetail", {"detail": "secret body"}),
        lambda e: e["observations"]["O8"].__setitem__("rawAuditDetail", "secret body"),
        lambda e: e["observations"]["O8"].__setitem__(
            "reason", e["observations"]["O8"]["reason"] + "; operator note: secret body"
        ),
        lambda e: e["observations"]["O8"]["metrics"].__setitem__("note", 0),
        lambda e: e["observations"]["O8"]["endpoints"]["end"].__setitem__("note", "x"),
        lambda e: e["observations"]["O8"].__setitem__("rowComparison", o8.ROW_UNAVAILABLE),
        lambda e: (
            _rebind(e) if e["source"]["endpoints"]["end"].__setitem__("note", "x") is None else e
        ),
        lambda e: e["source"].__setitem__("note", "free text"),
        lambda e: e["source"]["database"].__setitem__("host", "db.internal"),
        lambda e: e["criteria"].__setitem__("note", "free text"),
        lambda e: e["provenance"].__setitem__("executor", "Claude; see secret body"),
        lambda e: e["provenance"].__setitem__("branch", "main\nsecret body"),
        lambda e: e["provenance"].__setitem__("hostname", "build-box"),
        lambda e: e["excludedBoundaries"]["O8_PRIME"].__setitem__("reason", "free text"),
        lambda e: (
            _rebind(e) if e["source"].__setitem__("targetClass", "operational") is None else e
        ),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"]["reader"].__setitem__("login", "x") is None
            else e
        ),
        lambda e: (
            _rebind(e)
            if e["source"]["endpoints"]["end"].__setitem__("migrationHead", "0070 note") is None
            else e
        ),
    ],
    ids=[
        "promoted-to-pass",
        "done-evidence",
        "metrics-unaccounted",
        "net-change-inconsistent",
        "endpoint-digest-unbound",
        "insert-only-flip",
        "end-count-rebound",
        "grants-rebound",
        "same-observation-rebound",
        "unordered-rebound",
        "binding-edited",
        "o8-prime-dropped",
        "task-ids",
        "o8-prime-promoted",
        "extra-top-level-field",
        "extra-o8-field",
        "free-text-reason",
        "extra-metric",
        "extra-o8-endpoint-field",
        "row-comparison-relabelled",
        "extra-source-endpoint-field-rebound",
        "extra-source-field",
        "extra-database-field",
        "extra-criteria-field",
        "free-text-executor",
        "free-text-branch",
        "extra-provenance-field",
        "o8-prime-reason",
        "operational-target-rebound",
        "extra-reader-field-rebound",
        "free-text-migration-head-rebound",
    ],
)
def test_tampered_evidence_is_refused_by_validation_and_writing(edit, tmp_path):
    evidence = _recorded()
    edit(evidence)
    _refused(evidence, tmp_path)


def test_a_failure_cannot_be_relabelled_recorded(tmp_path):
    evidence = _evidence({**BASE, "b": "edited"})
    evidence["observations"]["O8"]["status"] = "RECORDED_ONLY"
    _refused(_verdict(evidence), tmp_path, "does not follow")


def test_a_recorded_result_cannot_be_relabelled_failed(tmp_path):
    evidence = _recorded()
    evidence["observations"]["O8"]["status"] = "MEASURED_FAIL"
    _refused(_verdict(evidence), tmp_path, "does not follow")


def test_the_published_evidence_carries_no_row_digests():
    start, end = _pair({**BASE, "d": "delta"})
    evidence = o8.build_evidence(start=start, end=end, provenance=_provenance())
    text = json.dumps(evidence) + o8.render_markdown(evidence)
    for identity, row in start["audit"]["rows"] + end["audit"]["rows"]:
        assert identity not in text and row not in text
    assert '"rows"' not in text


# ----------------------------------------------------------------------- CLI


def _capture_argv(tmp_path, *extra):
    return [
        "capture",
        "--endpoint",
        "start",
        "--observation-id",
        "w",
        "--out",
        str(tmp_path / "c.json"),
        *extra,
    ]


def test_capture_without_a_dsn_observes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("INV_AUDIT_DSN", raising=False)
    code = o8.main(_capture_argv(tmp_path, "--disposable-target"))
    assert code == 2 and not (tmp_path / "c.json").exists()


def test_capture_is_refused_unless_the_target_is_declared_disposable(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://collector@localhost/operational")
    monkeypatch.setattr(o8, "collect_capture", lambda dsn: pytest.fail("connected"))
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    assert o8.main(_capture_argv(tmp_path)) == 2
    assert capsys.readouterr().err.strip() == o8.DISPOSABLE_ONLY
    assert not (tmp_path / "c.json").exists()


def test_capture_cli_writes_a_disposable_capture(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://collector@localhost/fixture")
    monkeypatch.setattr(o8, "collect_capture", lambda dsn: _read("start", BASE, at=START_AT))
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    assert o8.main(_capture_argv(tmp_path, "--disposable-target")) == 0
    capture = json.loads((tmp_path / "c.json").read_text(encoding="utf-8"))
    o8.validate_capture(capture)
    assert capture["targetClass"] == "disposable"
    assert json.loads(capsys.readouterr().out)["rows"] == 3


def test_capture_cli_refuses_a_free_text_executor(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://collector@localhost/fixture")
    monkeypatch.setattr(o8, "collect_capture", lambda dsn: pytest.fail("connected"))
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    argv = _capture_argv(tmp_path, "--disposable-target", "--executor", "Claude; note")
    assert o8.main(argv) == 2 and not (tmp_path / "c.json").exists()


def test_compare_cli_refuses_a_capture_carrying_free_text(tmp_path, monkeypatch, capsys):
    start, end = _pair()
    o8.write_capture(start, tmp_path / "start.json")
    end["rawAuditDetail"] = "secret body"
    (tmp_path / "end.json").write_text(json.dumps(end), encoding="utf-8")
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    argv = ["compare", "--start", str(tmp_path / "start.json"), "--end", str(tmp_path / "end.json")]
    assert o8.main(argv + ["--out-dir", str(tmp_path / "out")]) == 2
    assert not (tmp_path / "out").exists()
    assert "secret body" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("end_rows", "code", "status"),
    [(None, 3, "RECORDED_ONLY"), ({**BASE, "a": "edited"}, 1, "MEASURED_FAIL")],
)
def test_compare_cli_publishes_validated_evidence(
    end_rows, code, status, tmp_path, monkeypatch, capsys
):
    start, end = _pair(end_rows)
    o8.write_capture(start, tmp_path / "start.json")
    o8.write_capture(end, tmp_path / "end.json")
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    result = o8.main(
        [
            "compare",
            "--start",
            str(tmp_path / "start.json"),
            "--end",
            str(tmp_path / "end.json"),
            "--out-dir",
            str(tmp_path / "out"),
            "--label",
            "o8",
        ]
    )
    assert result == code
    published = json.loads((tmp_path / "out" / "o8.json").read_text(encoding="utf-8"))
    assert published["observations"]["O8"]["status"] == status
    assert json.loads(capsys.readouterr().out)["O8"] == status


def test_compare_cli_refuses_a_reversed_pair_without_writing(tmp_path, monkeypatch):
    o8.write_capture(_capture("start", BASE, at=END_AT), tmp_path / "start.json")
    o8.write_capture(_capture("end", BASE, at=START_AT), tmp_path / "end.json")
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: _provenance())
    result = o8.main(
        [
            "compare",
            "--start",
            str(tmp_path / "start.json"),
            "--end",
            str(tmp_path / "end.json"),
            "--out-dir",
            str(tmp_path / "out"),
        ]
    )
    assert result == 2 and not (tmp_path / "out").exists()


def test_compare_cli_requires_a_clean_tree(tmp_path, monkeypatch):
    dirty = dict(_provenance(), working_tree_clean_status=False)
    monkeypatch.setattr(o8, "_collect_provenance_at_root", lambda executor: dirty)
    result = o8.main(["compare", "--start", "s", "--end", "e", "--out-dir", str(tmp_path / "out")])
    assert result == 2 and not (tmp_path / "out").exists()


def _both(evidence, side, key, value):
    """Edit the bound endpoint and O8's copy together, then recompute the hash."""
    evidence["source"]["endpoints"][side][key] = value
    evidence["observations"]["O8"]["endpoints"][side][key] = deepcopy(value)
    return _rebind(evidence)


@pytest.mark.parametrize(
    ("side", "key", "value", "match"),
    [
        ("end", "insertOnly", False, "grant findings do not follow"),
        ("end", "tablePrivileges", ["INSERT", "UPDATE"], "grant findings do not follow"),
        ("end", "effectiveColumnPrivileges", ["INSERT", "SELECT"], "grant findings do not follow"),
        ("end", "insertGranted", False, "grant findings do not follow"),
        ("end", "rowCount", 3, "end rows are not fully accounted"),
        ("start", "rowCount", 4, "start rows are not fully accounted"),
        ("end", "columnsSha256", "0" * 64, "incomparable endpoints"),
    ],
    ids=[
        "insert-only",
        "grants",
        "effective-grants",
        "insert-granted",
        "end-count",
        "start-count",
        "columns",
    ],
)
def test_coordinated_endpoint_edits_are_refused(side, key, value, match, tmp_path):
    _refused(_both(_recorded(), side, key, value), tmp_path, match)


def test_coordinated_grant_edit_with_its_consequence_is_refused(tmp_path):
    # Granting UPDATE in the record also flips insertOnly; the status must follow.
    evidence = _both(_recorded(), "end", "effectiveTablePrivileges", ["INSERT", "UPDATE"])
    evidence = _both(evidence, "end", "extraPrivileges", ["UPDATE"])
    evidence = _both(evidence, "end", "insertOnly", False)
    _refused(evidence, tmp_path, "does not follow from its metrics and grants")


def test_a_columns_change_cannot_hide_metrics_or_a_violation(tmp_path):
    # Coordinated: drop metrics and mark the row axis unavailable on a comparable
    # pair; the status and reason are recomputed, so this is refused.
    evidence = _recorded()
    o8_row = evidence["observations"]["O8"]
    o8_row.pop("metrics")
    o8_row.update(
        status="NOT_OBSERVED",
        rowComparison=o8.ROW_UNAVAILABLE,
        reason="row comparison unavailable: " + o8.COLUMNS_CHANGED,
    )
    _refused(_verdict(evidence), tmp_path, "O8 metrics")


def _forge_metrics(evidence, metrics):
    """Replace O8 with the row its endpoints and these metrics would derive.

    The endpoint summaries and their input binding are left as produced, so
    only the metrics-to-digest consistency check can refuse the result.
    """
    endpoints = evidence["source"]["endpoints"]
    evidence["observations"]["O8"] = o8.o8_outcome(endpoints, metrics)
    return _verdict(evidence)


def test_a_changed_row_cannot_be_reported_as_fully_preserved(tmp_path):
    """The reviewer's control: one row changed, counts 3 and 3, digests differ.

    The producer reports MEASURED_FAIL; metrics rewritten to "3 preserved" with
    the matching derived status, reason and verdict must not be written.
    """
    evidence = _evidence({**BASE, "b": "bravo-edited"})
    assert evidence["observations"]["O8"]["status"] == "MEASURED_FAIL"
    start, end = evidence["source"]["endpoints"]["start"], evidence["source"]["endpoints"]["end"]
    assert start["rowCount"] == end["rowCount"] == 3
    assert start["rowsSha256"] != end["rowsSha256"]
    binding = evidence["source"]["inputBindingSha256"]
    forged = _forge_metrics(
        evidence, {"preserved": 3, "changed": 0, "removed": 0, "added": 0, "netChange": 0}
    )
    assert forged["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert forged["verdict"] == "NOT_OBSERVED"
    assert forged["source"]["inputBindingSha256"] == binding
    _refused(forged, tmp_path, "claim identical row sets but the endpoint row digests differ")


@pytest.mark.parametrize(
    "metrics",
    [
        {"preserved": 2, "changed": 1, "removed": 0, "added": 0, "netChange": 1},
        {"preserved": 2, "changed": 0, "removed": 1, "added": 1, "netChange": 1},
    ],
    ids=["claimed-change", "claimed-replacement"],
)
def test_identical_digests_cannot_carry_a_claimed_difference(metrics, tmp_path):
    evidence = _evidence()
    start, end = evidence["source"]["endpoints"]["start"], evidence["source"]["endpoints"]["end"]
    assert start["rowsSha256"] == end["rowsSha256"]
    forged = _forge_metrics(evidence, metrics)
    assert forged["observations"]["O8"]["status"] == "MEASURED_FAIL"
    _refused(forged, tmp_path, "row digests are identical but the metrics or counts claim")


@pytest.mark.parametrize(
    ("end_rows", "status"),
    [
        ({**BASE, "d": "delta"}, "RECORDED_ONLY"),
        ({**BASE, "b": "bravo-edited"}, "MEASURED_FAIL"),
        ({"a": "alpha", "c": "charlie", "z": "zulu"}, "MEASURED_FAIL"),
        (dict(BASE), "RECORDED_ONLY"),
    ],
    ids=["genuine-addition", "producer-change", "producer-replacement", "identical"],
)
def test_producer_results_pass_the_digest_consistency_check(end_rows, status, tmp_path):
    evidence = _evidence(end_rows)
    assert evidence["observations"]["O8"]["status"] == status
    json_path, md_path = o8.write_evidence(deepcopy(evidence), tmp_path, "producer")
    o8.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))
    assert md_path.exists()


def test_empty_endpoints_have_identical_digests_and_pass():
    evidence = _evidence({}, start_rows={})
    endpoints = evidence["source"]["endpoints"]
    assert endpoints["start"]["rowsSha256"] == endpoints["end"]["rowsSha256"]
    o8.validate_evidence(evidence)
