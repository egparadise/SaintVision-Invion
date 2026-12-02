"""Fail-closed contract tests for the S04/S08 operational collector."""

from __future__ import annotations

from copy import deepcopy
import json

import pytest

from tools import collect_s04_s08_operational_evidence as collector
from saintvision.services import runs as run_service


SHA = "1" * 40
DIGEST = "a" * 64


def _summary(**changes):
    value = {
        "attempt_count": 1,
        "valid_count": 1,
        "violation_count": 0,
        "no_approved_before_attempt": 0,
        "approval_expired": 0,
        "approval_digest_mismatch": 0,
        "cancelled_before_attempt": 0,
    }
    value.update(changes)
    return value


def _database(c1=None, outbox=None):
    return {
        "identity": {
            "databaseIdentitySha256": DIGEST,
            "databaseNameSha256": "b" * 64,
            "systemIdentifierObserved": True,
            "databaseOid": "16384",
            "serverVersionNum": "160004",
            "migrationHead": "0055_example",
            "transactionIsolation": "repeatable read",
            "transactionReadOnly": "on",
            "snapshotSha256": "c" * 64,
            "observedAt": "2026-09-29T00:00:00Z",
        },
        "sourceStartedAt": "2026-09-29T00:00:00Z",
        "sourceFinishedAt": "2026-09-29T00:00:01Z",
        "windowStartedAt": None,
        "c1": c1 or _summary(),
        "outbox": outbox,
    }


def _provenance():
    return {
        "commit_sha": SHA,
        "branch": "agent/codex/test",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "pytest",
    }


def test_c1_empty_is_not_observed_and_reason_totals_are_fail_closed():
    empty = collector.evaluate_c1_summary(_summary(attempt_count=0, valid_count=0))
    assert empty["status"] == "NOT_OBSERVED"

    failed = collector.evaluate_c1_summary(
        _summary(
            valid_count=0,
            violation_count=1,
            approval_expired=1,
        )
    )
    assert failed["status"] == "MEASURED_FAIL"
    assert failed["metrics"]["violationsByReason"]["approval_expired"] == 1

    with pytest.raises(ValueError, match="do not sum"):
        collector.evaluate_c1_summary(_summary(valid_count=0, violation_count=1))

    clean = collector.evaluate_c1_summary(_summary())
    assert clean["status"] == "RECORDED_ONLY"
    assert clean["metrics"]["cancelHistorySource"] == ("public.audit_events:run.cancel.requested")
    assert clean["metrics"]["cancelHistoryBindingStatus"] == "RECORDED_ONLY"


def test_core_cancel_history_action_is_exactly_shared_with_the_product_producer():
    assert collector.CANCEL_HISTORY_ACTION == run_service.CANCEL_AUDIT_ACTION
    assert collector.CANCEL_HISTORY_SOURCE == ("public.audit_events:run.cancel.requested")
    assert "LIKE 'run.cancel%" not in collector.C1_SQL
    assert "ae.action = 'run.cancel.requested'" in collector.C1_SQL


def test_c1_sql_is_core_only_and_keeps_every_preregistered_reason():
    sql = collector.C1_SQL
    for table in ("public.approvals", "public.run_attempts", "public.workloads", "public.runs"):
        assert table in sql
    assert "public.audit_events" in sql
    assert "inv.approval_requests" not in sql
    assert "recovery_epoch" not in sql
    assert "bound_run_version" not in sql
    for reason in collector.C1_REASONS:
        assert reason in sql


def test_clean_outbox_rows_are_reference_only_without_deployment_identity():
    clean = collector.evaluate_outbox_summary(
        {
            "event_count": 100,
            "published_count": 100,
            "failed_count": 0,
            "stale_pending_count": 0,
            "max_publish_attempts": 1,
        }
    )
    assert clean["status"] == "RECORDED_ONLY"

    failed = collector.evaluate_outbox_summary(
        {
            "event_count": 1,
            "published_count": 0,
            "failed_count": 1,
            "stale_pending_count": 0,
            "max_publish_attempts": 10,
        }
    )
    assert failed["status"] == "MEASURED_FAIL"

    with pytest.raises(ValueError, match="exceed"):
        collector.evaluate_outbox_summary(
            {
                "event_count": 1,
                "published_count": 1,
                "failed_count": 1,
                "stale_pending_count": 0,
                "max_publish_attempts": 1,
            }
        )


def test_evidence_binds_database_time_criteria_and_excludes_kernel_boundary():
    evidence = collector.build_evidence(
        database=_database(), provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )
    assert evidence["acceptanceClaim"] is False
    assert evidence["verdict"] == "NOT_OBSERVED"
    assert evidence["observations"]["O3"]["status"] == "RECORDED_ONLY"
    assert evidence["observations"]["O3"]["metrics"]["cancelHistorySource"] == (
        "public.audit_events:run.cancel.requested"
    )
    assert evidence["excludedBoundaries"]["C1-K"]["status"] == "NOT_OBSERVED"
    assert evidence["source"]["database"]["databaseIdentitySha256"] == DIGEST
    assert '"databaseName":' not in json.dumps(evidence)

    changed = deepcopy(evidence)
    changed["criteria"]["version"] = "loose"
    with pytest.raises(ValueError, match="criteria binding"):
        collector.validate_evidence(changed)

    changed = deepcopy(evidence)
    changed["provenance"]["workingTreeClean"] = False
    with pytest.raises(ValueError, match="source tree"):
        collector.validate_evidence(changed)

    changed = deepcopy(evidence)
    changed["excludedBoundaries"]["C1-K"]["status"] = "MEASURED_PASS"
    with pytest.raises(ValueError, match="C1-K"):
        collector.validate_evidence(changed)

    changed = deepcopy(evidence)
    changed["observations"]["O3"]["status"] = "MEASURED_PASS"
    with pytest.raises(ValueError, match="cannot pass"):
        collector.validate_evidence(changed)

    changed = deepcopy(evidence)
    changed["observations"]["O3"]["metrics"]["cancelHistoryBindingStatus"] = "MEASURED_PASS"
    with pytest.raises(ValueError, match="deployment is not bound"):
        collector.validate_evidence(changed)


@pytest.mark.parametrize(
    ("key", "expected"),
    [("O5", "BLOCKED_EXTERNAL"), ("O9", "NOT_REGISTERED"),
     ("O11", "BLOCKED_EXTERNAL"), ("O12", "BLOCKED_EXTERNAL")],
)
def test_unavailable_observations_require_their_source_status(key, expected, tmp_path):
    evidence = collector.build_evidence(
        database=_database(), provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )
    observations = evidence["observations"]
    assert observations[key]["status"] == expected
    for status in ("MEASURED_PASS", "MEASURED_FAIL", "RECORDED_ONLY", "NOT_OBSERVED",
                   "NOT_REGISTERED", "BLOCKED_EXTERNAL", None):
        if status == expected:
            continue
        if status is None:
            del observations[key]
        else:
            observations[key] = {"status": status}
        evidence["verdict"] = "FAIL" if status == "MEASURED_FAIL" else "NOT_OBSERVED"
        with pytest.raises(ValueError, match=key):
            collector.validate_evidence(evidence)
        with pytest.raises(ValueError, match=key):
            collector.write_evidence(evidence, tmp_path, "invalid")
    assert list(tmp_path.iterdir()) == []


def test_writer_refuses_overwrite_and_redacts_configured_secret(tmp_path, monkeypatch):
    secret = "postgresql://operator:never-print-this@example.invalid/db"
    monkeypatch.setenv("INV_AUDIT_DSN", secret)
    evidence = collector.build_evidence(
        database=_database(), provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )
    json_path, markdown_path = collector.write_evidence(evidence, tmp_path, "sample")
    assert secret not in json_path.read_text(encoding="utf-8")
    assert "never-print-this" not in markdown_path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite"):
        collector.write_evidence(evidence, tmp_path, "sample")


def test_cli_fails_closed_without_source_or_with_unsafe_label(monkeypatch, capsys):
    monkeypatch.delenv("INV_AUDIT_DSN", raising=False)
    assert collector.main([]) == 2
    assert "required" in capsys.readouterr().err

    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://user:secret@example.invalid/db")
    assert collector.main(["--label", "../escape"]) == 2
    captured = capsys.readouterr()
    assert "safe filename" in captured.err
    assert "secret" not in captured.err


def test_cli_does_not_echo_database_exception_details(monkeypatch, capsys):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://user:secret@example.invalid/db")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _executor: _provenance())

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("secret endpoint and password")

    monkeypatch.setattr(collector, "collect_database", unavailable)
    assert collector.main([]) == 2
    captured = capsys.readouterr()
    assert captured.err.strip() == "collector unavailable: RuntimeError"
    assert "secret" not in captured.err


# Blocked rows are pinned to their exact documented shape.  Every collector
# revision since the first emitted O5/O9/O11/O12 as exactly
# ``{"status", "reason"}`` with unchanged text, so measurements or an edited
# reason on those rows are fabricated, while the rows the collector does
# measure (O1, O3) keep their full context.

def _evidence(**database):
    return collector.build_evidence(
        database=_database(**database), provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )


def _rejected_by_both(evidence, tmp_path, match):
    with pytest.raises(ValueError, match=match):
        collector.validate_evidence(evidence)
    with pytest.raises(ValueError, match=match):
        collector.write_evidence(evidence, tmp_path, "invalid")
    assert not tmp_path.exists() or list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("key", collector.UNSOURCED_OBSERVATIONS)
@pytest.mark.parametrize(
    "fabricate",
    [
        lambda row: row.update(metrics={"resumedTransfers": 3, "digestMismatchCount": 0}),
        lambda row: row.update(metrics=None),
        lambda row: row.update(reason="resumed transfers matched; digest mismatch 0"),
        lambda row: row.update(pitrVerified=True),
    ],
    ids=["fabricated-metrics", "null-metrics", "edited-reason", "extra-claim"],
)
def test_blocked_rows_cannot_carry_fabricated_measurements(key, fabricate, tmp_path):
    evidence = _evidence()
    fabricate(evidence["observations"][key])
    _rejected_by_both(evidence, tmp_path / "out", key)


def test_genuine_blocked_rows_match_the_documented_shape():
    rows = collector.default_unobserved()
    for key in collector.UNSOURCED_OBSERVATIONS:
        assert set(rows[key]) == {"status", "reason"}
    assert rows["O5"] == {"status": "BLOCKED_EXTERNAL", "reason": "physical Node resume evidence G-19/G-24 absent"}
    assert rows["O9"] == {"status": "NOT_REGISTERED", "reason": "traceId denial probe has not been implemented"}
    assert rows["O11"] == {"status": "BLOCKED_EXTERNAL", "reason": "operational backup G-21 and D6 RPO/RTO declaration absent"}
    assert rows["O12"] == {"status": "BLOCKED_EXTERNAL", "reason": "Tier-A PITR/off-device drill G-22 remains deferred"}


@pytest.mark.parametrize(
    "database",
    [
        {},
        {"c1": _summary(valid_count=0, violation_count=1, approval_expired=1)},
        {"c1": _summary(attempt_count=0, valid_count=0)},
        {"outbox": {"event_count": 10, "published_count": 8, "failed_count": 2}},
        {"outbox": {"event_count": 120, "published_count": 120}},
    ],
    ids=["c1-clean", "c1-violation", "c1-empty", "outbox-failed", "outbox-clean"],
)
def test_legitimate_receipts_round_trip_with_their_context(database, tmp_path):
    evidence = _evidence(**database)
    json_path, _ = collector.write_evidence(evidence, tmp_path, "receipt")
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(receipt)
    assert receipt["observations"]["O3"]["metrics"] == evidence["observations"]["O3"]["metrics"]
    assert receipt["observations"]["O1"] == evidence["observations"]["O1"]
    assert receipt["observations"]["O8"] == collector.default_unobserved()["O8"]


def _set(path, value):
    def mutate(evidence):
        target = evidence
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
    return mutate


@pytest.mark.parametrize(
    "mutate, match",
    [
        (_set(("observations",), ["O1"]), "observations must be a JSON object"),
        (_set(("observations",), None), "observations must be a JSON object"),
        (_set(("observations", "O5"), "BLOCKED_EXTERNAL"), "observation O5 must be a JSON object"),
        (_set(("observations", "O2"), None), "observation O2 must be a JSON object"),
        (_set(("observations", "O7", "status"), ["NOT_OBSERVED"]), "observation O7 requires string status"),
        (lambda e: e["observations"]["O2"].pop("reason"), "observation O2 requires string status and reason"),
        (_set(("provenance",), ["clean"]), "provenance must be a JSON object"),
        (_set(("source",), "core-postgresql"), "source must be a JSON object"),
        (_set(("source", "database"), [1]), "source.database must be a JSON object"),
        (_set(("excludedBoundaries",), ["C1-K"]), "excludedBoundaries must be a JSON object"),
        (_set(("excludedBoundaries", "C1-K"), "NOT_OBSERVED"), "excludedBoundaries.C1-K must be a JSON object"),
        (_set(("observations", "O3", "metrics"), [0]), "observation O3 metrics must be a JSON object"),
    ],
    ids=[
        "observations-list", "observations-null", "row-string", "row-null", "status-unhashable",
        "reason-missing", "provenance-list", "source-string", "database-list",
        "boundaries-list", "c1k-string", "o3-metrics-list",
    ],
)
def test_malformed_containers_fail_cleanly_through_both_entry_points(mutate, match, tmp_path):
    evidence = _evidence()
    mutate(evidence)
    _rejected_by_both(evidence, tmp_path / "out", match)


@pytest.mark.parametrize("evidence", [None, [], "evidence", 3])
def test_non_object_evidence_fails_cleanly(evidence, tmp_path):
    _rejected_by_both(evidence, tmp_path / "out", "evidence must be a JSON object")


def _drop(path):
    def mutate(evidence):
        target = evidence
        for part in path[:-1]:
            target = target[part]
        del target[path[-1]]

    return mutate


_CONTAINERS = [
    ["2026-09-29T00:00:00Z"],
    {"at": "2026-09-29T00:00:00Z"},
    1790640000,
    1.5,
    None,
    True,
]
_SOURCE_FIELDS = {
    "kind": ("source.kind must be core-postgresql", ["postgresql", "CORE-POSTGRESQL", ""]),
    "dsnEnvironment": (
        "source.dsnEnvironment must be one of",
        ["INV_PROD_DSN", "inv_audit_dsn", "postgresql://user:secret@db/inv", ""],
    ),
    "sourceStartedAt": (
        "source.sourceStartedAt must be a UTC timestamp",
        [
            "2026-09-29T09:00:00+09:00",
            "2026-09-29T00:00:00.123456Z",
            "2026-09-29 00:00:00Z",
            "2026-09-29",
            "yesterday",
            "",
        ],
    ),
    "sourceFinishedAt": (
        "source.sourceFinishedAt must be a UTC timestamp",
        [
            "2026-09-29T00:00:01+00:00",
            "2026-09-29T00:00:01",
            "2026-09-29T00:00:01z",
            "2026-09-29T00:00:01Z\n",
            "",
        ],
    ),
}


@pytest.mark.parametrize(
    "field, value, match",
    [
        (field, value, match)
        for field, (match, wrong) in _SOURCE_FIELDS.items()
        for value in _CONTAINERS + wrong
    ],
)
def test_unsupported_source_shapes_fail_before_parsing_or_rendering(field, value, match, tmp_path):
    evidence = _evidence()
    evidence["source"][field] = value
    _rejected_by_both(evidence, tmp_path / "out", match)


@pytest.mark.parametrize("field", list(_SOURCE_FIELDS))
def test_missing_source_fields_fail_cleanly(field, tmp_path):
    evidence = _evidence()
    _drop(("source", field))(evidence)
    _rejected_by_both(evidence, tmp_path / "out", _SOURCE_FIELDS[field][0])


@pytest.mark.parametrize("field", ["sourceStartedAt", "sourceFinishedAt"])
def test_impossible_calendar_timestamps_fail_cleanly(field, tmp_path):
    evidence = _evidence()
    evidence["source"][field] = "2026-02-30T00:00:00Z"
    _rejected_by_both(
        evidence, tmp_path / "out", f"source.{field} is not a valid calendar timestamp"
    )


@pytest.mark.parametrize(
    "mutate",
    [
        _set(("source", "database", "migrationHead"), value)
        for value in (["0042"], {"rev": "0042"}, 42, True)
    ]
    + [_drop(("source", "database", "migrationHead"))],
    ids=["list", "dict", "int", "bool", "missing"],
)
def test_rendered_migration_head_must_be_producer_shaped(mutate, tmp_path):
    evidence = _evidence()
    mutate(evidence)
    _rejected_by_both(
        evidence, tmp_path / "out", "source.database.migrationHead must be a string or null"
    )


@pytest.mark.parametrize("source_env", collector.DSN_ENVIRONMENTS)
@pytest.mark.parametrize("migration_head", ["20260901_0042", None])
def test_genuine_source_shapes_from_both_dsn_environments_round_trip(
    source_env, migration_head, tmp_path
):
    database = _database()
    database["identity"]["migrationHead"] = migration_head
    evidence = collector.build_evidence(
        database=database, provenance=_provenance(), source_env=source_env
    )
    assert evidence["source"]["kind"] == "core-postgresql"
    json_path, md_path = collector.write_evidence(evidence, tmp_path, "receipt")
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(receipt)
    assert receipt["source"]["dsnEnvironment"] == source_env
    assert receipt["source"]["sourceStartedAt"] == "2026-09-29T00:00:00Z"
    assert receipt["source"]["sourceFinishedAt"] == "2026-09-29T00:00:01Z"
    assert source_env in md_path.read_text(encoding="utf-8")


def test_cli_dsn_choices_are_the_supported_environments():
    action = next(a for a in collector.parser()._actions if "--dsn-env" in a.option_strings)
    assert (
        tuple(action.choices)
        == collector.DSN_ENVIRONMENTS
        == ("INV_AUDIT_DSN", "INV_TEST_DATABASE_URL")
    )
