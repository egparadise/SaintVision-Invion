"""Fail-closed contract tests for the S04/S08 operational collector."""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
from pathlib import Path

import pytest

from tools import collect_s04_s08_operational_evidence as collector
from tools.operational_evidence import input_binding_sha256, iso, overall_verdict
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


WINDOW = "2026-09-28T00:00:00Z"


def _database(c1=None, outbox=None):
    # Mirrors collect_database: the outbox is read only for an explicit window.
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
        "windowStartedAt": None if outbox is None else WINDOW,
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
    [("O2", "NOT_OBSERVED"), ("O4", "NOT_OBSERVED"), ("O5", "BLOCKED_EXTERNAL"),
     ("O6", "NOT_REGISTERED"), ("O8_PRIME", "NOT_REGISTERED"), ("O9", "NOT_REGISTERED"),
     ("O10", "NOT_REGISTERED"), ("O11", "BLOCKED_EXTERNAL"), ("O12", "BLOCKED_EXTERNAL"),
     ("O13", "BLOCKED_EXTERNAL")],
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
# supported revision emitted O5/O9/O11/O12 as exactly
# ``{"status", "reason"}`` with version-specific text, so measurements or an edited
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
    assert rows["O9"] == {"status": "NOT_REGISTERED", "reason": "no operational probe evidence matches each denial response trace ID to exactly one denial audit row"}
    assert rows["O11"] == {"status": "BLOCKED_EXTERNAL", "reason": "operational backup G-21 and D6 RPO/RTO declaration absent"}
    assert rows["O12"] == {"status": "BLOCKED_EXTERNAL", "reason": "Tier-A PITR/off-device drill G-22 remains deferred"}
    for key, row in RESIDUAL_DEFAULTS.items():
        assert rows[key] == row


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


# Residual rows O2/O4/O6/O8'/O10/O13.  Every collector revision, 0d37a610
# through 19c095c7, set them only from ``default_unobserved()``; the rows below
# are written out here rather than read from the collector under test.  Before
# they were pinned, a MEASURED_PASS with metrics, a MEASURED_FAIL, another
# status, a metrics object, an edited reason or an extra claim on any of them
# validated and was written.

RESIDUAL_DEFAULTS = {
    "O2": {
        "status": "NOT_OBSERVED",
        "reason": "broker redelivery and E1 effect identity input absent",
    },
    "O4": {
        "status": "NOT_OBSERVED",
        "reason": "independent request fingerprint producer is not deployed",
    },
    "O6": {
        "status": "NOT_REGISTERED",
        "reason": "no window-bound evidence reconciles failed outbox rows with audited command dispositions",
    },
    "O8_PRIME": {
        "status": "NOT_REGISTERED",
        "reason": "continuous DB audit/change-feed integrity source is absent",
    },
    "O10": {
        "status": "NOT_REGISTERED",
        "reason": "D1 retention and D5 deletion executor are undecided",
    },
    "O13": {
        "status": "BLOCKED_EXTERNAL",
        "reason": "product GC cycle and G-20 pin evidence absent",
    },
}
STATUSES = (
    "MEASURED_PASS",
    "MEASURED_FAIL",
    "RECORDED_ONLY",
    "NOT_OBSERVED",
    "NOT_REGISTERED",
    "BLOCKED_EXTERNAL",
)
HISTORICAL = json.loads(
    (Path(__file__).parent / "fixtures" / "s04_s08_v1_1" / "receipts.json").read_text(
        encoding="utf-8"
    )
)
WRITERS = (
    "3434ba251560dce9c2192bc9ccf3554c819e3e56",
    "a98b520845b486030358814a5eb78ca1aaf9fcea",
    "a4cca755c7edb2d8dd30c8755ee9a7772b6b727e",
    "75939b99698c963c187a772abd0691e8fa58afc2",
    "19c095c7c6d967dfc52efaea5aeaa1a8463fc87a",
)


def _recompute(evidence):
    """Keep the verdict consistent so only the row itself can be refused."""
    evidence["verdict"] = overall_verdict(evidence["observations"], collector.REQUIRED_OBSERVATIONS)
    evidence["acceptanceClaim"] = evidence["verdict"] == "PASS"
    return evidence


def _altered(evidence, key, alter):
    evidence = deepcopy(evidence)
    alter(evidence["observations"], key)
    return _recompute(evidence)


def _row(**changes):
    def alter(observations, key):
        observations[key] = {**PINNED_DEFAULTS[key], **changes}

    return alter


def _without_row(observations, key):
    del observations[key]


def _without_reason(observations, key):
    del observations[key]["reason"]


_ALTERATIONS = {
    "pass-with-metrics": _row(
        status="MEASURED_PASS", metrics={"eventCount": 120, "mismatchCount": 0}
    ),
    "fail-with-metrics": _row(status="MEASURED_FAIL", metrics={"gapCount": 2}),
    "metrics": _row(metrics={"gapCount": 0}),
    "null-metrics": _row(metrics=None),
    "edited-reason": _row(reason="verified: zero gaps over a 30-day window"),
    "empty-reason": _row(reason=""),
    "extra-claim": _row(verified=True),
    "missing-row": _without_row,
    "missing-reason": _without_reason,
}


def test_residual_rows_are_pinned_as_unsourced():
    assert set(RESIDUAL_DEFAULTS) <= set(collector.UNSOURCED_OBSERVATIONS)
    assert set(RESIDUAL_DEFAULTS) <= set(collector.REQUIRED_OBSERVATIONS)


@pytest.mark.parametrize(
    ("key", "status"),
    [
        (key, status)
        for key, row in RESIDUAL_DEFAULTS.items()
        for status in STATUSES
        if status != row["status"]
    ],
)
def test_residual_rows_refuse_every_other_status(key, status, tmp_path):
    evidence = _altered(_evidence(), key, _row(status=status))
    _rejected_by_both(evidence, tmp_path / "out", f"{key} must remain exactly")


@pytest.mark.parametrize("key", RESIDUAL_DEFAULTS)
@pytest.mark.parametrize("alteration", _ALTERATIONS)
def test_residual_rows_refuse_unsupported_claims(key, alteration, tmp_path):
    evidence = _altered(_evidence(), key, _ALTERATIONS[alteration])
    _rejected_by_both(evidence, tmp_path / "out", key)


@pytest.mark.parametrize("key", RESIDUAL_DEFAULTS)
def test_residual_rows_in_the_supported_shape_are_written(key, tmp_path):
    evidence = _altered(_evidence(), key, _row())
    json_path, md_path = collector.write_evidence(evidence, tmp_path, "receipt")
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(receipt)
    assert receipt["observations"][key] == RESIDUAL_DEFAULTS[key]
    assert RESIDUAL_DEFAULTS[key]["reason"] in md_path.read_text(encoding="utf-8")


def test_historical_fixture_covers_the_recorded_v1_1_writers():
    assert tuple(w["revision"] for w in HISTORICAL["writers"]) == WRITERS
    assert len(HISTORICAL["receipts"]) == 35
    assert len(READER_SHAPED) == 30 and len(WINDOWLESS_OUTBOX) == 5
    for receipt in HISTORICAL["receipts"]:
        assert receipt["evidence"]["schemaVersion"] == "s04-s08-operational-evidence:1.1"
        assert receipt["evidence"]["criteria"]["version"] == "1.3.1"


def _windowless_outbox(receipt):
    source = receipt["evidence"]["source"]
    return source["windowStartedAt"] is None and receipt["inputs"].get("outbox") is not None


# "outbox-failed" fed outbox counts with a null window straight to build_evidence.
# collect_database, byte-identical in every listed writer, never produces that:
# it reads the outbox only for --window-start and records that instant.
WINDOWLESS_OUTBOX = [r for r in HISTORICAL["receipts"] if _windowless_outbox(r)]
READER_SHAPED = [r for r in HISTORICAL["receipts"] if not _windowless_outbox(r)]


def test_windowless_outbox_receipts_are_refused(tmp_path):
    assert {r["name"] for r in WINDOWLESS_OUTBOX} == {"outbox-failed"}
    assert {r["writerRevision"] for r in WINDOWLESS_OUTBOX} == set(WRITERS)
    for receipt in WINDOWLESS_OUTBOX:
        evidence = deepcopy(receipt["evidence"])
        _rejected_by_both(evidence, tmp_path / receipt["writerRevision"], "windowStartedAt")


@pytest.mark.parametrize(
    "receipt",
    READER_SHAPED,
    ids=[f"{r['writerRevision'][:8]}-{r['name']}" for r in READER_SHAPED],
)
def test_historical_receipts_still_validate_and_round_trip(receipt, tmp_path):
    evidence = receipt["evidence"]
    historical = {
        **RESIDUAL_DEFAULTS,
        "O6": {"status": "NOT_REGISTERED", "reason": "audited bounded outbox disposition command does not exist"},
    }
    for key, row in historical.items():
        assert evidence["observations"][key] == row
    assert evidence["observations"]["O9"] == {"status": "NOT_REGISTERED", "reason": "traceId denial probe has not been implemented"}
    before = deepcopy(evidence)
    collector.validate_evidence(evidence)
    assert evidence == before
    json_path, _ = collector.write_evidence(evidence, tmp_path, "receipt")
    reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(reloaded)
    assert reloaded == before


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("key", RESIDUAL_DEFAULTS)
@pytest.mark.parametrize(
    "alteration", ["pass-with-metrics", "fail-with-metrics", "edited-reason", "missing-row"]
)
def test_altered_historical_receipts_are_refused(writer, key, alteration, tmp_path):
    receipt = next(
        r
        for r in HISTORICAL["receipts"]
        if r["writerRevision"] == writer and r["name"] == "c1-clean"
    )
    collector.validate_evidence(deepcopy(receipt["evidence"]))
    evidence = _altered(receipt["evidence"], key, _ALTERATIONS[alteration])
    _rejected_by_both(evidence, tmp_path / "out", key)


# O7 and O8.  The criteria measure O7 with tools/collect_rls_evidence.py, whose
# output this collector neither runs nor binds, and make O8 record-only (never
# done evidence) from two snapshots this collector never reads.  Every writer
# revision emitted both rows only from ``default_unobserved()``.  Before they
# were pinned, any status, metrics, an edited reason, an extra claim or a
# missing row validated and was written, including an O8 MEASURED_PASS, which
# the criteria forbid outright.

SOURCE_BOUNDARY_DEFAULTS = {
    "O7": {
        "status": "NOT_OBSERVED",
        "reason": "collect_rls_evidence output is not bound to this snapshot",
    },
    "O8": {
        "status": "NOT_OBSERVED",
        "reason": "two-point audit/grant snapshots were not supplied; O8 is record-only",
    },
}
PINNED_DEFAULTS = {**RESIDUAL_DEFAULTS, **SOURCE_BOUNDARY_DEFAULTS}


def test_o7_o8_are_pinned_and_only_o7_is_required():
    assert set(SOURCE_BOUNDARY_DEFAULTS) <= set(collector.UNSOURCED_OBSERVATIONS)
    assert "O7" in collector.REQUIRED_OBSERVATIONS
    assert "O8" not in collector.REQUIRED_OBSERVATIONS
    for key, row in SOURCE_BOUNDARY_DEFAULTS.items():
        assert collector.default_unobserved()[key] == row
        assert _evidence()["observations"][key] == row


@pytest.mark.parametrize(
    ("key", "status"),
    [
        (key, status)
        for key, row in SOURCE_BOUNDARY_DEFAULTS.items()
        for status in STATUSES
        if status != row["status"]
    ],
)
def test_o7_o8_refuse_every_other_status(key, status, tmp_path):
    evidence = _altered(_evidence(), key, _row(status=status))
    _rejected_by_both(evidence, tmp_path / "out", f"{key} must remain exactly")


@pytest.mark.parametrize("key", SOURCE_BOUNDARY_DEFAULTS)
@pytest.mark.parametrize("alteration", _ALTERATIONS)
def test_o7_o8_refuse_unsupported_claims(key, alteration, tmp_path):
    evidence = _altered(_evidence(), key, _ALTERATIONS[alteration])
    _rejected_by_both(evidence, tmp_path / "out", key)


def test_fabricated_o8_pass_is_refused_although_it_leaves_the_verdict_unchanged(tmp_path):
    evidence = _evidence()
    altered = _altered(
        evidence,
        "O8",
        _row(
            status="MEASURED_PASS",
            metrics={"netChangeCount": 0, "grantSnapshot": "INSERT only"},
        ),
    )
    assert altered["verdict"] == evidence["verdict"]
    _rejected_by_both(altered, tmp_path / "out", "O8 must remain exactly")


@pytest.mark.parametrize("key", SOURCE_BOUNDARY_DEFAULTS)
def test_o7_o8_in_the_supported_shape_are_written(key, tmp_path):
    evidence = _altered(_evidence(), key, _row())
    json_path, md_path = collector.write_evidence(evidence, tmp_path, "receipt")
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(receipt)
    assert receipt["observations"][key] == SOURCE_BOUNDARY_DEFAULTS[key]
    assert SOURCE_BOUNDARY_DEFAULTS[key]["reason"] in md_path.read_text(encoding="utf-8")


def test_historical_receipts_carry_the_o7_o8_defaults():
    for receipt in HISTORICAL["receipts"]:
        for key, row in SOURCE_BOUNDARY_DEFAULTS.items():
            assert receipt["evidence"]["observations"][key] == row


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("key", SOURCE_BOUNDARY_DEFAULTS)
@pytest.mark.parametrize(
    "alteration", ["pass-with-metrics", "fail-with-metrics", "edited-reason", "missing-row"]
)
def test_altered_historical_o7_o8_rows_are_refused(writer, key, alteration, tmp_path):
    receipt = next(
        r
        for r in HISTORICAL["receipts"]
        if r["writerRevision"] == writer and r["name"] == "c1-clean"
    )
    collector.validate_evidence(deepcopy(receipt["evidence"]))
    evidence = _altered(receipt["evidence"], key, _ALTERATIONS[alteration])
    _rejected_by_both(evidence, tmp_path / "out", key)


@pytest.mark.parametrize(
    ("key", "path", "value"),
    [
        ("O1", ("status",), "MEASURED_PASS"),
        ("O1", ("metrics",), None),
        ("O1", ("metrics", "publishedCount"), True),
        ("O1", ("metrics", "stalePendingCount"), 1),
        ("O1", ("metrics", "failedCount"), "2"),
        ("O1", ("metrics", "eventCount"), 10.0),
        ("O1", ("reason",), "deployment verified"),
        ("O3", ("status",), "RECORDED_ONLY"),
        ("O3", ("metrics", "violationCount"), -1),
        ("O3", ("metrics", "attemptCount"), 2),
        ("O3", ("metrics", "validCount"), False),
        ("O3", ("metrics", "violationsByReason", "approval_expired"), 0),
        ("O3", ("metrics", "violationsByReason", "cancelled_before_attempt"), 0.0),
        ("O3", ("metrics", "violationsByReason", "unregistered"), 0),
    ],
)
def test_inconsistent_measured_rows_are_refused_before_write(key, path, value, tmp_path):
    evidence = _evidence(
        outbox={"event_count": 10, "published_count": 8, "failed_count": 2},
        c1=_summary(valid_count=0, violation_count=1, approval_expired=1),
    )
    _set(("observations", key, *path), value)(evidence)
    _recompute(evidence)
    _rejected_by_both(evidence, tmp_path / "out", ".")


def test_o1_pass_without_metrics_or_deployment_is_rejected(tmp_path):
    evidence = _evidence()
    evidence["observations"]["O1"] = {"status": "MEASURED_PASS", "reason": "clean"}
    _rejected_by_both(_recompute(evidence), tmp_path / "out", "O1")


@pytest.mark.parametrize("field", ["publishedCount", "maxPublishAttempts"])
def test_missing_zero_count_does_not_default_on_import(field, tmp_path):
    evidence = _evidence(outbox={"event_count": 0})
    del evidence["observations"]["O1"]["metrics"][field]
    _rejected_by_both(evidence, tmp_path / "out", field)


def test_empty_outbox_with_positive_max_attempts_is_rejected(tmp_path):
    evidence = _evidence(outbox={"event_count": 0})
    evidence["observations"]["O1"]["metrics"]["maxPublishAttempts"] = 1
    _rejected_by_both(evidence, tmp_path / "out", "empty outbox")


# O1 window binding.  Before it, a windowed MEASURED_FAIL could be swapped for
# the no-window row (verdict FAIL -> NOT_OBSERVED, exit 1 -> 3) and a windowless
# receipt could carry injected outbox counts; both validated and were written.


def _historical(name, writer):
    return deepcopy(
        next(
            r["evidence"]
            for r in HISTORICAL["receipts"]
            if r["writerRevision"] == writer and r["name"] == name
        )
    )


@pytest.mark.parametrize("writer", WRITERS)
def test_windowed_failure_cannot_be_relabelled_as_no_window(writer, tmp_path):
    evidence = _historical("outbox-failed-window", writer)
    collector.validate_evidence(deepcopy(evidence))
    assert evidence["verdict"] == "FAIL"
    evidence["observations"]["O1"] = collector.evaluate_outbox_summary(None)
    _recompute(evidence)
    assert evidence["verdict"] == "NOT_OBSERVED"
    _rejected_by_both(evidence, tmp_path / "out", "windowStartedAt is recorded")


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize(
    "outbox",
    [
        {"event_count": 10, "published_count": 8, "failed_count": 2},
        {"event_count": 120, "published_count": 120},
        {"event_count": 0},
    ],
    ids=["fail", "recorded-only", "empty"],
)
def test_windowless_receipt_cannot_carry_outbox_counts(writer, outbox, tmp_path):
    evidence = _historical("c1-clean", writer)
    evidence["observations"]["O1"] = collector.evaluate_outbox_summary(outbox)
    _rejected_by_both(_recompute(evidence), tmp_path / "out", "require source.windowStartedAt")


@pytest.mark.parametrize(
    "window",
    [
        "yesterday",
        5,
        ["2026-09-28T00:00:00Z"],
        "2026-09-28T09:00:00+09:00",
        "2026-09-28T00:00:00.5Z",
        "2026-02-30T00:00:00Z",
        "",
    ],
)
def test_malformed_window_is_refused(window, tmp_path):
    evidence = _historical("outbox-clean-window", WRITERS[-1])
    evidence["source"]["windowStartedAt"] = window
    _rejected_by_both(evidence, tmp_path / "out", "windowStartedAt")


def test_missing_window_key_is_refused(tmp_path):
    evidence = _historical("c1-clean", WRITERS[-1])
    del evidence["source"]["windowStartedAt"]
    _rejected_by_both(evidence, tmp_path / "out", "windowStartedAt must be present")


def test_window_after_snapshot_cannot_contain_events(tmp_path):
    evidence = _evidence(outbox={"event_count": 120, "published_count": 120})
    evidence["source"]["windowStartedAt"] = "2026-09-29T00:00:02Z"
    _rejected_by_both(evidence, tmp_path / "out", "contains no outbox events")


@pytest.mark.parametrize("window", ["2026-09-29T00:00:01Z", "2026-09-29T00:00:02Z"])
def test_reader_shaped_late_windows_still_round_trip(window, tmp_path):
    # Same-second and later windows: the reader's query over an empty interval
    # returns zero rows, and a same-second window may still hold events.
    database = _database(outbox={"event_count": 0})
    database["windowStartedAt"] = window
    evidence = collector.build_evidence(
        database=database, provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )
    json_path, _ = collector.write_evidence(evidence, tmp_path, "receipt")
    collector.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))
    database = _database(outbox={"event_count": 5, "published_count": 5})
    database["windowStartedAt"] = "2026-09-29T00:00:01Z"
    collector.build_evidence(
        database=database, provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )


def test_writer_refuses_outbox_counts_without_a_window():
    database = _database(outbox={"event_count": 10, "published_count": 8, "failed_count": 2})
    database["windowStartedAt"] = None
    with pytest.raises(ValueError, match="require source.windowStartedAt"):
        collector.build_evidence(
            database=database, provenance=_provenance(), source_env="INV_AUDIT_DSN"
        )


# inputBindingSha256 is recomputed from the fields it hashes, each of which is
# also emitted elsewhere in the receipt.  Before, only its hex shape was
# checked, so the window (or any bound field) could be edited freely.


def _binding(evidence):
    source = evidence["source"]
    return {
        "codeSha": evidence["codeSha"],
        "collectorSha256": evidence["provenance"]["collectorSha256"],
        "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
        "snapshotSha256": source["database"]["snapshotSha256"],
        "sourceStartedAt": source["sourceStartedAt"],
        "sourceFinishedAt": source["sourceFinishedAt"],
        "windowStartedAt": source["windowStartedAt"],
    }


def _rebind(evidence):
    """What an editor who also recomputes the unkeyed hash would write."""
    evidence["source"]["inputBindingSha256"] = input_binding_sha256(_binding(evidence))
    return evidence


@pytest.mark.parametrize(
    "receipt", READER_SHAPED, ids=[f"{r['writerRevision'][:8]}-{r['name']}" for r in READER_SHAPED]
)
def test_historical_bindings_recompute_from_emitted_fields(receipt):
    evidence = receipt["evidence"]
    assert evidence["source"]["inputBindingSha256"] == input_binding_sha256(_binding(evidence))


_BOUND_EDITS = {
    "codeSha": lambda e: e.update(codeSha="2" * 40),
    "collectorSha256": lambda e: e["provenance"].update(collectorSha256="d" * 64),
    "databaseIdentitySha256": lambda e: e["source"]["database"].update(
        databaseIdentitySha256="e" * 64
    ),
    "snapshotSha256": lambda e: e["source"]["database"].update(snapshotSha256="f" * 64),
    "sourceStartedAt": lambda e: e["source"].update(sourceStartedAt="2026-09-28T23:59:59Z"),
    "sourceFinishedAt": lambda e: e["source"].update(sourceFinishedAt="2026-09-29T00:00:02Z"),
    "windowStartedAt": lambda e: e["source"].update(windowStartedAt="2026-09-28T00:00:01Z"),
    "inputBindingSha256": lambda e: e["source"].update(inputBindingSha256="0" * 64),
}


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("field", _BOUND_EDITS)
def test_edited_bound_field_is_refused(writer, field, tmp_path):
    evidence = _historical("outbox-clean-window", writer)
    _BOUND_EDITS[field](evidence)
    _rejected_by_both(evidence, tmp_path / "out", "inputBindingSha256 does not match")


@pytest.mark.parametrize("writer", WRITERS)
def test_failure_to_unobserved_edit_is_refused(writer, tmp_path):
    # The coordinated edit: null the window and use the no-window O1 row, so the
    # window/O1 pair is self-consistent and the verdict drops FAIL -> NOT_OBSERVED.
    evidence = _historical("outbox-failed-window", writer)
    assert evidence["verdict"] == "FAIL"
    evidence["source"]["windowStartedAt"] = None
    evidence["observations"]["O1"] = collector.evaluate_outbox_summary(None)
    _recompute(evidence)
    assert evidence["verdict"] == "NOT_OBSERVED"
    _rejected_by_both(evidence, tmp_path / "out", "inputBindingSha256 does not match")


def test_recomputed_unkeyed_binding_is_the_documented_boundary():
    # Not a defect this validator can close: the receipt carries no key, so an
    # editor who recomputes the hash is indistinguishable from a genuine run.
    evidence = _historical("outbox-failed-window", WRITERS[-1])
    evidence["source"]["windowStartedAt"] = None
    evidence["observations"]["O1"] = collector.evaluate_outbox_summary(None)
    collector.validate_evidence(_rebind(_recompute(evidence)))


# stalePendingCount: OUTBOX_SQL counts pending rows with
# windowStartedAt <= created_at < sourceFinishedAt - 10 minutes.  Both instants
# are serialized truncated to whole seconds, so a serialized interval d means a
# real one in (d - 1, d + 1): under 600 serialized seconds no stale row can
# exist; exactly 600 may hide a real 600.x seconds and stays accepted.

STALE_OUTBOX = {"event_count": 3, "published_count": 2, "stale_pending_count": 1}


def test_stale_threshold_matches_the_reader_sql():
    assert collector.STALE_PENDING_SECONDS == 600
    assert "created_at < %(finished_at)s - interval '10 minutes'" in collector.OUTBOX_SQL


def _windowed(outbox, window, finished="2026-09-29T00:10:00Z"):
    database = _database(outbox=outbox)
    database["windowStartedAt"] = window
    database["sourceStartedAt"] = finished
    database["sourceFinishedAt"] = finished
    return database


def _build(database):
    return collector.build_evidence(
        database=database, provenance=_provenance(), source_env="INV_AUDIT_DSN"
    )


@pytest.mark.parametrize(
    "window",
    ["2026-09-29T00:10:00Z", "2026-09-29T00:09:59Z", "2026-09-29T00:00:01Z"],
    ids=["0s", "1s", "599s"],
)
def test_writer_refuses_stale_rows_in_a_short_window(window):
    with pytest.raises(ValueError, match="stalePendingCount requires a window longer"):
        _build(_windowed(STALE_OUTBOX, window))


@pytest.mark.parametrize(
    "window", ["2026-09-29T00:09:59Z", "2026-09-29T00:00:01Z"], ids=["1s", "599s"]
)
def test_short_window_stale_receipt_is_refused_even_when_rebound(window, tmp_path):
    evidence = _build(_windowed(STALE_OUTBOX, "2026-09-28T00:00:00Z"))
    assert evidence["observations"]["O1"]["status"] == "MEASURED_FAIL"
    evidence["source"]["windowStartedAt"] = window
    _rejected_by_both(_rebind(evidence), tmp_path / "out", "stalePendingCount requires")


@pytest.mark.parametrize(
    "window", ["2026-09-29T00:00:00Z", "2026-09-28T23:59:59Z"], ids=["600s", "601s"]
)
def test_stale_rows_at_and_beyond_the_threshold_round_trip(window, tmp_path):
    evidence = _build(_windowed(STALE_OUTBOX, window))
    assert evidence["observations"]["O1"]["status"] == "MEASURED_FAIL"
    json_path, _ = collector.write_evidence(evidence, tmp_path, "receipt")
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(receipt)
    assert receipt == evidence


@pytest.mark.parametrize(
    ("window", "finished", "accepted"),
    [
        # real 600.9s: a stale row is genuinely possible; serialized 600 -> kept
        ("2026-09-29T00:00:00.000000", "2026-09-29T00:10:00.900000", True),
        # real 599.2s: impossible, but serialized 600 is indistinguishable -> kept
        ("2026-09-29T00:00:00.900000", "2026-09-29T00:10:00.100000", True),
        # real 599.9s: serialized 599 -> every real value is under 600 -> refused
        ("2026-09-29T00:00:00.100000", "2026-09-29T00:09:59.999999", False),
        # real 600.000001s: truncation serializes 601, never under 600 -> kept
        ("2026-09-29T00:00:00.999999", "2026-09-29T00:10:01.000000", True),
    ],
    ids=["real-600.9", "real-599.2", "real-599.9", "real-600.000001"],
)
def test_sub_second_instants_serialize_to_the_preserved_boundary(window, finished, accepted):
    utc = dt.timezone.utc
    start = iso(dt.datetime.fromisoformat(window).replace(tzinfo=utc))
    end = iso(dt.datetime.fromisoformat(finished).replace(tzinfo=utc))
    database = _windowed(STALE_OUTBOX, start, end)
    if accepted:
        collector.validate_evidence(_build(database))
    else:
        with pytest.raises(ValueError, match="stalePendingCount requires"):
            _build(database)


def test_short_window_without_stale_rows_still_round_trips(tmp_path):
    outbox = {"event_count": 10, "published_count": 8, "failed_count": 2}
    evidence = _build(_windowed(outbox, "2026-09-29T00:09:59Z"))
    json_path, _ = collector.write_evidence(evidence, tmp_path, "receipt")
    collector.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("key", ["O6", "O9"])
@pytest.mark.parametrize("legacy_target", [True, False], ids=["historical", "current"])
def test_version_specific_reasons_cannot_be_interchanged(key, legacy_target, tmp_path):
    old = deepcopy(READER_SHAPED[0]["evidence"])
    new = _evidence()
    assert new["schemaVersion"] == "s04-s08-operational-evidence:1.2"
    target, other = (old, new) if legacy_target else (new, old)
    target["observations"][key]["reason"] = other["observations"][key]["reason"]
    _rejected_by_both(target, tmp_path / "out", key)


def test_current_o6_o9_reasons_are_published_in_both_formats(tmp_path):
    evidence = _evidence()
    json_path, markdown_path = collector.write_evidence(evidence, tmp_path, "receipt")
    published = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(published)
    markdown = markdown_path.read_text(encoding="utf-8")
    for key in ("O6", "O9"):
        row = published["observations"][key]
        assert row["status"] == "NOT_REGISTERED"
        assert row["reason"] in markdown


@pytest.mark.parametrize("key", ["O6", "O9"])
@pytest.mark.parametrize("change", [{"status": "RECORDED_ONLY"}, {"metrics": {"observed": 1}}])
def test_legacy_reasons_do_not_authorize_measurements(key, change, tmp_path):
    receipt = deepcopy(READER_SHAPED[0]["evidence"])
    receipt["observations"][key].update(change)
    _rejected_by_both(_recompute(receipt), tmp_path / "out", key)


def _o8_import_and_database(**options):
    from test_s08_o8_record_only import _pair

    start, end = _pair(**options)
    pair = collector.O8Import(start, end, start["snapshotTakenAt"], end["snapshotTakenAt"])
    database = _database()
    database["identity"] = deepcopy(end["database"])
    return pair, database


def _build_import(pair, database):
    return collector.build_evidence(
        database=database,
        provenance=_provenance(),
        source_env="INV_TEST_DATABASE_URL",
        o8_import=pair,
    )


@pytest.mark.parametrize(
    "tamper", ["metrics", "binding", "capture", "window", "target", "schema", "missing"]
)
def test_import_writer_requires_matching_originals(tamper, tmp_path):
    from dataclasses import replace

    pair, db = _o8_import_and_database(
        end_rows={"a": "changed", "b": "bravo", "c": "charlie", "d": "new"}
    )
    ev = _build_import(pair, db)
    if tamper == "metrics":
        # A changed row plus an addition can be disguised as just an addition in an aggregate.
        row = ev["observations"]["O8"]
        metrics = dict(preserved=3, changed=0, removed=0, added=1, netChange=0)
        ev["observations"]["O8"] = collector.o8.o8_outcome(row["endpoints"], metrics)
        ev["verdict"] = overall_verdict(ev["observations"], collector.REQUIRED_OBSERVATIONS)
    elif tamper == "binding":
        ev["source"]["o8Import"]["start"]["captureSha256"] = "b" * 64
        ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    elif tamper == "capture":
        pair.start["database"]["observedAt"] = "2026-12-03T03:00:00Z"
    elif tamper == "window":
        pair = replace(pair, window_start=pair.window_end)
    elif tamper == "target":
        ev["source"]["database"]["databaseIdentitySha256"] = "c" * 64
    elif tamper == "schema":
        ev["schemaVersion"] = collector.SCHEMA_VERSION
    else:
        pair = None
    with pytest.raises(ValueError):
        collector.validate_evidence(ev, o8_import=pair)
    with pytest.raises(ValueError):
        collector.write_evidence(ev, tmp_path / "out", "bad", o8_import=pair)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("extra_grant,expected", [(False, "NOT_OBSERVED"), (True, "MEASURED_FAIL")])
def test_o8_import_preserves_independent_grants_under_schema_drift(extra_grant, expected):
    pair, db = _o8_import_and_database()
    pair.end["audit"]["columnsSha256"] = "a" * 64
    if extra_grant:
        pair.start["grants"]["effectiveTablePrivileges"] = ["INSERT", "UPDATE"]
    ev = _build_import(pair, db)
    assert ev["observations"]["O8"]["status"] == expected
    assert ev["observations"]["O8_PRIME"] == collector.default_unobserved()["O8_PRIME"]
    assert not ev["acceptanceClaim"]


def test_o8_cli_partial_import_rejected_before_database_access(monkeypatch, tmp_path):
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "fixture")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: _provenance())

    def unexpected_read(*args, **kwargs):
        pytest.fail("partial import attempted to read the database")

    monkeypatch.setattr(collector, "collect_database", unexpected_read)
    assert (
        collector.main(
            [
                "--dsn-env",
                "INV_TEST_DATABASE_URL",
                "--o8-start-capture",
                str(tmp_path / "start"),
                "--out-dir",
                str(tmp_path / "out"),
            ]
        )
        == 2
    )
    assert not (tmp_path / "out").exists()


# Optional O6 import.  The receipt is a structurally real producer receipt bound
# to the commit that last touched tools/collect_o6_window.py, so the producer's
# own source revalidation (committed blob, migration pin, ancestry) really runs.
O6_TENANT = "5d0f5d2e-6b1c-4f51-9c43-0e6f3b2a1c7d"
O6_START = "2026-12-03T01:00:00.000000Z"
O6_END = "2026-12-03T01:00:05.250000Z"
O6_TEN = dict(
    episodes=10, credited=5, unresolved=3, raw_exits=2, missing_audits=0,
    later_decisions=0, post_discard_exits=0, carryover_closed=1,
    unknown_age_entries=0, opening_backlog=1, coverage_complete=True,
    coverage_start="2026-12-03T00:59:00.000000Z",
    raw_exits_by_exit_time=dict(updates=1, deletions=1, after_discard=0, carryover=0),
)
O6_CASES = {
    "recorded-failures": ({}, "MEASURED_FAIL", "FAIL"),
    "clean-complete": (
        dict(episodes=5, credited=5, unresolved=0, raw_exits=0,
             raw_exits_by_exit_time=dict(updates=0, deletions=0, after_discard=0, carryover=0)),
        "RECORDED_ONLY", "NOT_OBSERVED",
    ),
    "incomplete": (
        dict(episodes=4, credited=2, unresolved=1, raw_exits=0, missing_audits=1,
             coverage_complete=False,
             raw_exits_by_exit_time=dict(updates=0, deletions=0, after_discard=0, carryover=0)),
        "NOT_OBSERVED", "NOT_OBSERVED",
    ),
    "incomplete-raw-exit": (
        dict(episodes=4, credited=2, unresolved=1, raw_exits=1, coverage_complete=False,
             raw_exits_by_exit_time=dict(updates=1, deletions=0, after_discard=0, carryover=0)),
        "MEASURED_FAIL", "FAIL",
    ),
    # The three genuine receipts of the 65b63391 review (carryover, post-discard, late).
    "carryover-transition": (
        dict(episodes=0, credited=0, unresolved=0, raw_exits=0, carryover_closed=0,
             raw_exits_by_exit_time=dict(updates=1, deletions=0, after_discard=0, carryover=1)),
        "MEASURED_FAIL", "FAIL",
    ),
    "post-discard-transition": (
        dict(episodes=1, credited=1, unresolved=0, raw_exits=0, post_discard_exits=1,
             carryover_closed=0, opening_backlog=0,
             raw_exits_by_exit_time=dict(updates=1, deletions=0, after_discard=1, carryover=0)),
        "MEASURED_FAIL", "FAIL",
    ),
    "late-decision": (
        dict(episodes=1, credited=0, unresolved=1, raw_exits=0, later_decisions=1,
             carryover_closed=0, opening_backlog=0,
             raw_exits_by_exit_time=dict(updates=0, deletions=0, after_discard=0, carryover=0)),
        "MEASURED_FAIL", "FAIL",
    ),
    "incomplete-carryover-deletion": (
        dict(episodes=0, credited=0, unresolved=0, raw_exits=0, coverage_complete=False,
             carryover_closed=0,
             raw_exits_by_exit_time=dict(updates=0, deletions=1, after_discard=0, carryover=1)),
        "MEASURED_FAIL", "FAIL",
    ),
}
# The collector snapshot of these fixtures starts after every receipt finished.
O6_SNAPSHOT = "2026-12-03T01:00:07Z"
O6_FINISHED = "2026-12-03T01:00:06.100000Z"


# The microsecond lower bound is read before the snapshot, in the same second.
O6_LOWER_BOUND = "2026-12-03T01:00:06.900000Z"


def _o6_clock(database):
    database["snapshotLowerBoundAt"] = O6_LOWER_BOUND
    database["sourceStartedAt"] = O6_SNAPSHOT
    database["sourceFinishedAt"] = "2026-12-03T01:00:08Z"
    return database


def _o6_database():
    return _o6_clock(_database())


def _o6_receipt(identity, *, include_start=True, finished=O6_FINISHED, **summary):
    import hashlib
    import subprocess
    from tools import collect_o6_window as producer

    root = str(Path(producer.__file__).resolve().parents[1])
    commit = subprocess.check_output(
        ["git", "-C", root, "log", "-1", "--format=%H", "--", producer.PRODUCER_PATH], text=True
    ).strip()
    blob = subprocess.check_output(["git", "-C", root, "show", f"{commit}:{producer.PRODUCER_PATH}"])
    receipt = {
        "schema": producer.SCHEMA,
        "targetClass": "disposable_fixture",
        "status": "RECORDED_ONLY",
        "acceptanceClaim": False,
        "pins": dict(producer.PINS),
        "producerCommit": commit,
        "producerSha256": hashlib.sha256(blob).hexdigest(),
        "database": {
            "databaseIdentitySha256": identity["databaseIdentitySha256"],
            "databaseNameSha256": identity["databaseNameSha256"],
            "databaseOid": identity["databaseOid"],
            "isolation": "read committed",
            "readOnly": True,
        },
        "readerSha256": "d" * 64,
        "tenantSha256": producer.sha256_text(O6_TENANT),
        "window": {"start": O6_START, "end": O6_END, "includeStart": include_start},
        "startedAt": "2026-12-03T01:00:06.000000Z",
        "finishedAt": finished,
        "summary": deepcopy({**O6_TEN, **summary}),
    }
    receipt["bindingSha256"] = producer.input_binding_sha256(receipt)
    producer.validate(receipt)
    return receipt


def _o6_import(receipt, **changes):
    values = dict(tenant=O6_TENANT, window_start=O6_START, window_end=O6_END, include_start=True)
    values.update(changes)
    return collector.O6Import(receipt, **values)


def _build_o6(database, o6_import, o8_import=None):
    return collector.build_evidence(
        database=database,
        provenance=_provenance(),
        source_env="INV_TEST_DATABASE_URL",
        o8_import=o8_import,
        o6_import=o6_import,
    )


def test_reviewed_o6_producer_pin_matches_the_composed_producer():
    import hashlib
    from tools import collect_o6_window as producer

    text = Path(producer.__file__).read_text(encoding="utf-8").encode("utf-8")
    assert hashlib.sha256(text).hexdigest() == collector.REVIEWED_O6_PRODUCER_SHA256


@pytest.mark.parametrize("case", O6_CASES)
def test_o6_import_alone_follows_coverage_and_recorded_failures(case, tmp_path):
    summary, status, verdict = O6_CASES[case]
    database = _o6_database()
    pair = _o6_import(_o6_receipt(database["identity"], **summary))
    ev = _build_o6(database, pair)
    row = ev["observations"]["O6"]
    assert ev["schemaVersion"] == collector.O6_IMPORT_VERSION
    assert (row["status"], ev["verdict"], ev["acceptanceClaim"]) == (status, verdict, False)
    assert row["recordOnly"] is True and row["targetClass"] == "disposable_fixture"
    assert row["operationalStatus"] == "NOT_REGISTERED"
    assert row["reason"].endswith("operational O6 remains NOT_REGISTERED")
    assert row["metrics"]["raw_exits"] == pair.receipt["summary"]["raw_exits"]
    assert ev["observations"]["O8"] == collector.default_unobserved()["O8"]
    assert "o8Import" not in ev["source"]
    binding = ev["source"]["o6Import"]
    assert binding["window"] == {"start": O6_START, "end": O6_END, "includeStart": True}
    assert binding["tenantSha256"] == pair.receipt["tenantSha256"]
    assert binding["producerSha256"] == collector.REVIEWED_O6_PRODUCER_SHA256
    assert O6_TENANT not in json.dumps(ev)
    json_path, md_path = collector.write_evidence(ev, tmp_path, "o6", o6_import=pair)
    reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(reloaded, o6_import=pair)
    markdown = md_path.read_text(encoding="utf-8")
    assert "left endpoint included" in markdown and "Operational O6 remains NOT_REGISTERED" in markdown
    exits = pair.receipt["summary"]["raw_exits_by_exit_time"]
    assert row["metrics"]["rawTransitions"] == exits["updates"] + exits["deletions"]
    assert row["metrics"]["credited"] == pair.receipt["summary"]["credited"]
    if case == "recorded-failures":
        assert row["reason"].startswith(
            "2 raw transitions moved failed rows without an audited requeue (1 updates, "
            "1 deletions; 0 entered failed before the window, 0 followed an audited discard; "
            "5 audited credits kept)"
        )
        assert "3 failed episodes were undisposed" in row["reason"]
    if case == "carryover-transition":
        assert row["reason"].startswith("1 raw transitions") and "1 entered failed before" in row["reason"]
    if case == "post-discard-transition":
        assert "1 followed an audited discard; 1 audited credits kept" in row["reason"]
    if case == "late-decision":
        assert row["reason"].startswith("1 failed episodes were undisposed at the window end")
    if case == "incomplete-carryover-deletion":
        assert "coverage incomplete" in row["reason"] and "1 deletions" in row["reason"]
    if case == "incomplete-raw-exit":
        assert "undisposed" not in row["reason"] and "coverage incomplete" in row["reason"]


@pytest.mark.parametrize("include_start,forged", [(True, 1), (False, 0)])
def test_o6_binding_flag_must_be_a_json_boolean(include_start, forged, tmp_path):
    database = _o6_database()
    receipt = _o6_receipt(database["identity"], include_start=include_start)
    pair = _o6_import(receipt, include_start=include_start)
    ev = _build_o6(database, pair)
    collector.validate_evidence(deepcopy(ev), o6_import=pair)
    ev["source"]["o6Import"]["window"]["includeStart"] = forged
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    assert ev["source"]["o6Import"]["window"]["includeStart"] == include_start  # Python equates them
    for attempt in (
        lambda: collector.validate_evidence(ev, o6_import=pair),
        lambda: collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair),
    ):
        with pytest.raises(ValueError, match="JSON boolean"):
            attempt()
    assert not (tmp_path / "out").exists()
    # The same flag as text fails the canonical comparison too.
    ev["source"]["o6Import"]["window"]["includeStart"] = include_start
    ev["source"]["o6Import"]["window"]["start"] = O6_START.replace("Z", "+00:00")
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    with pytest.raises(ValueError, match="binding mismatch"):
        collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "finished,accepted",
    [
        ("2026-12-03T01:00:06.100000Z", True),  # genuine earlier receipt
        ("2026-12-03T01:00:06.899999Z", True),
        ("2026-12-03T01:00:06.900000Z", True),  # equality boundary
        ("2026-12-03T01:00:06.900001Z", False),  # one microsecond after the bound
        ("2026-12-03T01:00:07.500000Z", False),  # same second as sourceStartedAt
        ("2026-12-03T01:00:30.000000Z", False),
    ],
)
def test_o6_receipt_must_finish_by_the_snapshot_lower_bound(finished, accepted, tmp_path):
    database = _o6_database()
    pair = _o6_import(_o6_receipt(database["identity"], finished=finished))
    if not accepted:
        with pytest.raises(ValueError, match="after the collector snapshot lower bound"):
            _build_o6(database, pair)
        return
    ev = _build_o6(database, pair)
    assert ev["source"]["snapshotLowerBoundAt"] == O6_LOWER_BOUND
    json_path, md_path = collector.write_evidence(ev, tmp_path / "ok", "ok", o6_import=pair)
    collector.validate_evidence(json.loads(json_path.read_text(encoding="utf-8")), o6_import=pair)
    assert f"before the snapshot lower bound {O6_LOWER_BOUND}" in md_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "change,match",
    [
        ({"snapshotLowerBoundAt": "2026-12-03T01:00:06.000000Z"}, "after the collector snapshot"),
        ({"snapshotLowerBoundAt": "2026-12-03T01:00:08.000000Z"}, "must precede sourceStartedAt"),
        ({"snapshotLowerBoundAt": "2026-12-03T01:00:07Z"}, "O6 evidence contract"),
        ({"snapshotLowerBoundAt": None}, "O6 evidence contract"),
        ({"sourceStartedAt": "2026-12-03T01:00:05Z"}, "must precede sourceStartedAt"),
        ("drop", "exactly for an O6 import"),
    ],
)
def test_o6_lower_bound_is_bound_and_checked_without_output(change, match, tmp_path):
    database = _o6_database()
    pair = _o6_import(_o6_receipt(database["identity"]))
    ev = _build_o6(database, pair)
    if change == "drop":
        del ev["source"]["snapshotLowerBoundAt"]
    else:
        ev["source"].update(change)
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    with pytest.raises(ValueError, match=match):
        collector.validate_evidence(ev, o6_import=pair)
    with pytest.raises(ValueError, match=match):
        collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair)
    assert not (tmp_path / "out").exists()


def test_o6_lower_bound_relabel_without_rebinding_is_refused(tmp_path):
    database = _o6_database()
    pair = _o6_import(_o6_receipt(database["identity"]))
    ev = _build_o6(database, pair)
    ev["source"]["snapshotLowerBoundAt"] = "2026-12-03T01:00:06.950000Z"
    with pytest.raises(ValueError, match="inputBindingSha256"):
        collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair)
    assert not (tmp_path / "out").exists()
    with pytest.raises(ValueError, match="after the collector snapshot"):
        _build_o6({**database, "snapshotLowerBoundAt": "2026-12-03T01:00:06.000000Z"}, pair)
    with pytest.raises(ValueError, match="UTC microsecond"):
        _build_o6({k: v for k, v in database.items() if k != "snapshotLowerBoundAt"}, pair)


@pytest.mark.parametrize("schema", [collector.SCHEMA_VERSION, collector.O8_IMPORT_VERSION])
def test_lower_bound_is_not_recorded_without_an_o6_import(schema, tmp_path):
    if schema == collector.SCHEMA_VERSION:
        ev, kwargs = _evidence(), {}
    else:
        pair, db = _o8_import_and_database()
        ev, kwargs = _build_import(pair, db), {"o8_import": pair}
    assert "snapshotLowerBoundAt" not in ev["source"] and ev["schemaVersion"] == schema
    collector.validate_evidence(deepcopy(ev), **kwargs)
    ev["source"]["snapshotLowerBoundAt"] = O6_LOWER_BOUND
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    with pytest.raises(ValueError, match="exactly for an O6 import"):
        collector.write_evidence(ev, tmp_path / "out", "bad", **kwargs)
    assert not (tmp_path / "out").exists()


def test_o6_and_o8_imports_together_bind_both(tmp_path):
    o8_pair, database = _o8_import_and_database()
    _o6_clock(database)
    o6_pair = _o6_import(_o6_receipt(database["identity"], **O6_CASES["clean-complete"][0]))
    ev = _build_o6(database, o6_pair, o8_pair)
    assert ev["schemaVersion"] == collector.O6_IMPORT_VERSION
    assert ev["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert ev["observations"]["O6"]["status"] == "RECORDED_ONLY"
    assert {"o6Import", "o8Import"} <= set(ev["source"])
    collector.validate_evidence(ev, o8_import=o8_pair, o6_import=o6_pair)
    for kwargs in ({"o8_import": o8_pair}, {"o6_import": o6_pair}, {}):
        with pytest.raises(ValueError):
            collector.validate_evidence(ev, **kwargs)
        with pytest.raises(ValueError):
            collector.write_evidence(ev, tmp_path / "out", "bad", **kwargs)
    assert not (tmp_path / "out").exists()
    json_path, _ = collector.write_evidence(
        ev, tmp_path / "ok", "both", o8_import=o8_pair, o6_import=o6_pair
    )
    assert json.loads(json_path.read_text(encoding="utf-8")) == ev


def test_o8_alone_keeps_its_schema_and_refuses_an_o6_receipt(tmp_path):
    o8_pair, database = _o8_import_and_database()
    _o6_clock(database)
    ev = _build_import(o8_pair, database)
    assert ev["schemaVersion"] == collector.O8_IMPORT_VERSION and "o6Import" not in ev["source"]
    assert ev["observations"]["O6"] == collector.default_unobserved()["O6"]
    o6_pair = _o6_import(_o6_receipt(database["identity"]))
    with pytest.raises(ValueError):
        collector.validate_evidence(ev, o8_import=o8_pair, o6_import=o6_pair)
    with pytest.raises(ValueError):
        collector.write_evidence(ev, tmp_path / "out", "bad", o8_import=o8_pair, o6_import=o6_pair)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "schema",
    [collector.LEGACY_SCHEMA_VERSION, collector.SCHEMA_VERSION, collector.O8_IMPORT_VERSION],
)
def test_legacy_schemas_cannot_carry_an_o6_import(schema, tmp_path):
    database = _o6_database()
    pair = _o6_import(_o6_receipt(database["identity"], **O6_CASES["clean-complete"][0]))
    ev = _build_o6(database, pair)
    ev["schemaVersion"] = schema
    with pytest.raises(ValueError):
        collector.validate_evidence(ev, o6_import=pair)
    with pytest.raises(ValueError):
        collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair)
    plain = _evidence()
    plain["schemaVersion"] = collector.O6_IMPORT_VERSION
    with pytest.raises(ValueError):
        collector.validate_evidence(plain)
    assert not (tmp_path / "out").exists()


def test_historical_and_plain_receipts_still_validate_without_imports():
    collector.validate_evidence(_evidence())
    for receipt in READER_SHAPED[:3]:
        collector.validate_evidence(deepcopy(receipt["evidence"]))


def _rebind_receipt(receipt, **summary):
    from tools import collect_o6_window as producer

    receipt = deepcopy(receipt)
    receipt["summary"].update(summary)
    receipt.pop("bindingSha256")
    receipt["bindingSha256"] = producer.input_binding_sha256(receipt)
    return receipt


@pytest.mark.parametrize(
    "tamper",
    [
        "tenant", "window-start", "window-end", "left", "database", "missing-import",
        "self-consistent-receipt", "unbound-receipt-edit", "producer-sha", "producer-commit",
        "forged-row", "forged-binding", "schema",
    ],
)
def test_o6_import_rejected_before_output(tamper, tmp_path):
    database = _o6_database()
    receipt = _o6_receipt(database["identity"])
    pair = _o6_import(receipt)
    ev = _build_o6(database, pair)
    if tamper == "tenant":
        pair = _o6_import(receipt, tenant="5d0f5d2e-6b1c-4f51-9c43-0e6f3b2a1c7e")
    elif tamper == "window-start":
        pair = _o6_import(receipt, window_start="2026-12-03T01:00:00.000001Z")
    elif tamper == "window-end":
        pair = _o6_import(receipt, window_end="2026-12-03T01:00:05.25Z")
    elif tamper == "left":
        pair = _o6_import(receipt, include_start=False)
    elif tamper == "database":
        ev["source"]["database"]["databaseOid"] = "16385"
    elif tamper == "missing-import":
        pair = None
    elif tamper == "self-consistent-receipt":
        # Passes the producer's own checks, but no longer the bound original.
        pair = _o6_import(_rebind_receipt(receipt, credited=4, unresolved=4))
    elif tamper == "unbound-receipt-edit":
        pair = _o6_import({**deepcopy(receipt), "summary": {**receipt["summary"], "credited": 4}})
    elif tamper == "producer-sha":
        forged = deepcopy(receipt)
        forged["producerSha256"] = "e" * 64
        pair = _o6_import(forged)
    elif tamper == "producer-commit":
        forged = deepcopy(receipt)
        forged["producerCommit"] = collector.o6.SOURCE
        pair = _o6_import(forged)
    elif tamper == "forged-row":
        ev["observations"]["O6"] = collector.o6_outcome(
            {**receipt["summary"], **O6_CASES["clean-complete"][0]}
        )
        _recompute(ev)
    elif tamper == "forged-binding":
        ev["source"]["o6Import"]["window"]["includeStart"] = False
        ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    else:
        ev["schemaVersion"] = collector.O8_IMPORT_VERSION
    with pytest.raises(ValueError):
        collector.validate_evidence(ev, o6_import=pair)
    with pytest.raises(ValueError):
        collector.write_evidence(ev, tmp_path / "out", "bad", o6_import=pair)
    assert not (tmp_path / "out").exists()


def _o6_cli(tmp_path, monkeypatch, receipt_path, **overrides):
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "fixture")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: _provenance())

    def unexpected_read(*args, **kwargs):
        pytest.fail("an unbindable O6 import attempted to read the database")

    monkeypatch.setattr(collector, "collect_database", unexpected_read)
    options = {
        "--o6-receipt": str(receipt_path),
        "--o6-tenant": O6_TENANT,
        "--o6-window-start": O6_START,
        "--o6-window-end": O6_END,
        "--o6-left": "included",
    }
    options.update(overrides)
    argv = ["--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out")]
    for key, value in options.items():
        if value is not None:
            argv += [key, value]
    return collector.main(argv)


@pytest.mark.parametrize(
    "overrides",
    [
        {"--o6-tenant": None},
        {"--o6-left": None},
        {"--o6-tenant": "5d0f5d2e-6b1c-4f51-9c43-0e6f3b2a1c7e"},
        {"--o6-left": "excluded"},
        {"--o6-window-end": "2026-12-03T01:00:05.250001Z"},
        {"duplicate-key": True},
    ],
)
def test_o6_cli_rejects_unbindable_imports_before_database_access(
    overrides, tmp_path, monkeypatch
):
    receipt = _o6_receipt(_o6_database()["identity"])
    text = json.dumps(receipt)
    if overrides.pop("duplicate-key", None):
        text = text.replace('"acceptanceClaim": false', '"acceptanceClaim": true, "acceptanceClaim": false', 1)
    path = tmp_path / "receipt.json"
    path.write_text(text, encoding="utf-8")
    assert _o6_cli(tmp_path, monkeypatch, path, **overrides) == 2
    assert not (tmp_path / "out").exists()


def test_o6_cli_writes_the_bound_import(tmp_path, monkeypatch):
    database = _o6_database()
    receipt = _o6_receipt(database["identity"], **O6_CASES["clean-complete"][0])
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    # The secret scan refuses any env value found in the output ("fixture" is).
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "postgresql://unused-o6-import-dsn")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: _provenance())
    monkeypatch.setattr(collector, "collect_database", lambda dsn, window_start=None: database)
    assert database["sourceStartedAt"] == O6_SNAPSHOT
    argv = [
        "--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out"),
        "--label", "o6", "--o6-receipt", str(path), "--o6-tenant", O6_TENANT.upper(),
        "--o6-window-start", O6_START, "--o6-window-end", O6_END, "--o6-left", "included",
    ]
    assert collector.main(argv) == 3
    evidence = json.loads((tmp_path / "out/o6.json").read_text(encoding="utf-8"))
    collector.validate_evidence(evidence, o6_import=_o6_import(receipt))
    assert evidence["observations"]["O6"]["status"] == "RECORDED_ONLY"

def _o7_input(*, status="RECORDED_ONLY", mixed=False, historical_hash=None):
    from test_collect_rls_o7_receipt import _build, _snapshot

    imports = {}
    if mixed:
        imports["o8_import"], database = _o8_import_and_database()
    else:
        database = _database()
    snapshot = _snapshot()
    original = snapshot["database"]
    for key in collector.O9_DATABASE_KEYS:
        original[key] = database["identity"][key]
    snapshot["tenants"]["tenantASha256"] = collector.sha256_text(O6_TENANT)
    if status == "MEASURED_FAIL":
        snapshot["observation"]["roles"]["inv_kernel"]["scopeUnset"]["inv.tenants"] = {"rows": 2}
    elif status == "NOT_OBSERVED":
        snapshot["observation"]["roles"]["inv_kernel"] = {"present": False}
    receipt = _build(snapshot)
    if historical_hash is not None:
        from tools import collect_rls_evidence as producer

        receipt["provenance"]["collectorSha256"] = historical_hash
        receipt["source"]["inputBindingSha256"] = producer._o7_binding(receipt)
    assert receipt["observations"]["O7"]["status"] == status
    database["snapshotLowerBoundAt"] = "2026-12-03T10:00:02.000000Z"
    database["sourceStartedAt"] = database["sourceFinishedAt"] = "2026-12-03T10:00:02Z"
    database["identity"]["observedAt"] = database["sourceStartedAt"]
    imports["o7_import"] = collector.O7Import(
        receipt, O6_TENANT, snapshot["snapshotLowerBoundAt"], snapshot["databaseUpperBoundAt"]
    )
    return database, imports


@pytest.mark.parametrize("status", ["RECORDED_ONLY", "MEASURED_FAIL", "NOT_OBSERVED"])
def test_o7_original_and_o8_pair_survive_build_validate_write(tmp_path, status):
    database, imports = _o7_input(status=status, mixed=True)
    ev = collector.build_evidence(database=database, provenance=_provenance(), source_env="INV_TEST_DATABASE_URL", **imports)
    assert ev["schemaVersion"] == collector.O7_IMPORT_VERSION
    row = ev["observations"]["O7"]
    assert row["status"] == status and row["operationalStatus"] == "NOT_OBSERVED"
    assert ev["verdict"] == ("FAIL" if status == "MEASURED_FAIL" else "NOT_OBSERVED")
    assert ev["observations"]["O8"]["status"] == "RECORDED_ONLY"
    path, _ = collector.write_evidence(ev, tmp_path, "both", **imports)
    assert json.loads(path.read_text(encoding="utf-8")) == ev
    assert O6_TENANT not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("change", ["role", "transaction", "tenant", "bounds", "database", "later",
                                     "producer", "baseline", "v1", "discard-original", "hide-failure", "binding"])
@pytest.mark.parametrize("historical_hash", [None, "a218ee40f535315872168e8f2283c3c1301cc943b2333d79c0ba930f15ed3687"])
def test_o7_mismatch_is_refused_before_publication(tmp_path, change, historical_hash):
    from dataclasses import replace
    from test_collect_rls_o7_receipt import V1_RECEIPT

    database, imports = _o7_input(status="MEASURED_FAIL", historical_hash=historical_hash)
    ev = collector.build_evidence(database=database, provenance=_provenance(), source_env="INV_TEST_DATABASE_URL", **imports)
    original = imports["o7_import"]
    receipt = original.receipt
    if change == "role":
        receipt["source"]["readers"].pop()
    elif change == "transaction":
        receipt["observation"]["roles"]["inv_kernel"]["transactionSha256"]["end"] = "f" * 64
    elif change == "tenant":
        imports["o7_import"] = replace(original, tenant="00000000-0000-4000-8000-000000000000")
    elif change == "bounds":
        imports["o7_import"] = replace(original, window_end=original.window_start)
    elif change == "database":
        ev["source"]["database"]["databaseOid"] = "999"
    elif change == "later":
        ev["source"]["snapshotLowerBoundAt"] = original.window_start
    elif change == "producer":
        receipt["provenance"]["collectorSha256"] = "b" * 64
    elif change == "baseline":
        receipt["source"]["baseline"]["accepted"] = [{"rule": "unknown"}]
    elif change == "v1":
        imports["o7_import"] = replace(original, receipt=json.loads(V1_RECEIPT.read_text(encoding="utf-8")))
    elif change == "discard-original":
        imports.clear()
    elif change == "hide-failure":
        ev["observations"]["O7"]["status"] = "RECORDED_ONLY"
        ev["verdict"] = "NOT_OBSERVED"
    else:
        ev["source"]["o7Import"]["receiptSha256"] = "0" * 64
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    with pytest.raises(ValueError):
        collector.write_evidence(ev, tmp_path / "refused", "bad", **imports)
    assert not (tmp_path / "refused").exists()


@pytest.mark.parametrize("producer_hash", [
    "a218ee40f535315872168e8f2283c3c1301cc943b2333d79c0ba930f15ed3687",
    "85c53cf469c9924ddc3c54eeb3a3e3cd691c6c62afb3ccca0a1c40d8b2b86cbf",
])
@pytest.mark.parametrize("status", ["RECORDED_ONLY", "MEASURED_FAIL"])
def test_approved_v2_receipt_preserves_provenance_and_verdict(tmp_path, producer_hash, status):
    database, imports = _o7_input(status=status, historical_hash=producer_hash)
    evidence = collector.build_evidence(database=database, provenance=_provenance(),
                                        source_env="INV_TEST_DATABASE_URL", **imports)
    path, _ = collector.write_evidence(evidence, tmp_path, "historical", **imports)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["source"]["o7Import"]["producerSha256"] == producer_hash
    assert stored["observations"]["O7"]["status"] == status
    assert stored["observations"]["O7"]["operationalStatus"] == "NOT_OBSERVED"


def test_historical_producer_is_not_an_authorized_runtime_verifier(monkeypatch):
    _, imports = _o7_input()
    historical = "a218ee40f535315872168e8f2283c3c1301cc943b2333d79c0ba930f15ed3687"
    monkeypatch.setattr(collector, "collector_sha256", lambda _: historical)
    with pytest.raises(ValueError, match="verifier differs"):
        imports["o7_import"].check_receipt()
