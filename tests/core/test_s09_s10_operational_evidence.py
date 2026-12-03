"""Fail-closed contract tests for the S09/S10 operational collector.

Every test here answers one question: can an observation nobody measured end up
looking like a pass?  The answer has to be no on each path, including the paths
a later edit is most likely to take -- a sample that is too small, a count that
does not add up, a threshold that was not recorded, and a verdict written by hand
instead of recomputed.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from tools import collect_s09_s10_operational_evidence as collector
from tools import operational_evidence as shared


SHA = "1" * 40
SEED = collector.O2_SAMPLE_SEED
DIGEST = "a" * 64


def _database(context=None, reverse=None, enforcement=None, freshness=None):
    return {
        "identity": {
            "databaseIdentitySha256": DIGEST,
            "databaseNameSha256": "b" * 64,
            "systemIdentifierObserved": True,
            "databaseOid": "16384",
            "serverVersionNum": "160004",
            "migrationHead": "0054_model_version_measurements",
            "transactionIsolation": "repeatable read",
            "transactionReadOnly": "on",
            "snapshotSha256": "c" * 64,
            "observedAt": "2026-09-29T00:00:00Z",
        },
        "sourceStartedAt": "2026-09-29T00:00:00Z",
        "sourceFinishedAt": "2026-09-29T00:00:05Z",
        "context": context,
        "reverse": reverse,
        "enforcement": enforcement,
        "freshness": freshness,
    }


def _provenance():
    return {
        "commit_sha": SHA,
        "branch": "agent/claude/card128-s09-s10-collector",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "Claude",
    }


def _evidence(**database_kwargs):
    return collector.build_evidence(
        database=_database(**database_kwargs),
        provenance=_provenance(),
        source_env="INV_AUDIT_DSN",
    )


# --------------------------------------------------------------- the four gates


def test_nothing_measured_is_not_observed_and_claims_nothing():
    evidence = _evidence()
    assert evidence["verdict"] == "NOT_OBSERVED"
    assert evidence["acceptanceClaim"] is False
    statuses = {key: value["status"] for key, value in evidence["observations"].items()}
    assert "MEASURED_PASS" not in statuses.values()


def test_o2_below_the_registered_sample_is_not_a_pass():
    below = collector.evaluate_context_reproducibility(
        {"sampled": 19, "verified": 19, "mismatched": 0, "errored": 0, "sampleSeed": SEED}
    )
    assert below["status"] == "NOT_OBSERVED"
    assert below["minimumSample"] == 20
    at = collector.evaluate_context_reproducibility(
        {"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0, "sampleSeed": SEED}
    )
    assert at["status"] == "MEASURED_PASS"


@pytest.mark.parametrize(
    "summary",
    [
        {"sampled": 40, "verified": 39, "mismatched": 1, "errored": 0, "sampleSeed": SEED},
        {"sampled": 40, "verified": 39, "mismatched": 0, "errored": 1, "sampleSeed": SEED},
    ],
)
def test_o2_one_bad_bundle_fails_however_large_the_sample(summary):
    assert collector.evaluate_context_reproducibility(summary)["status"] == "MEASURED_FAIL"


def test_o2_accounting_that_does_not_add_up_fails():
    result = collector.evaluate_context_reproducibility(
        {"sampled": 40, "verified": 10, "mismatched": 0, "errored": 0, "sampleSeed": SEED}
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "add up" in result["reason"]


def test_o6_below_the_registered_sample_is_not_a_pass():
    below = collector.evaluate_reverse_lookup({"sampled": 29, "matched": 29, "mismatched": 0})
    assert below["status"] == "NOT_OBSERVED"
    assert below["minimumSample"] == 30
    at = collector.evaluate_reverse_lookup({"sampled": 30, "matched": 30, "mismatched": 0})
    assert at["status"] == "MEASURED_PASS"


def test_o6_a_single_arithmetic_mismatch_fails():
    result = collector.evaluate_reverse_lookup(
        {"sampled": 100, "matched": 99, "mismatched": 1, "excludedTruncated": 3}
    )
    assert result["status"] == "MEASURED_FAIL"
    assert result["excludedTruncated"] == 3


def test_o6_truncated_samples_are_excluded_not_counted_as_matches():
    result = collector.evaluate_reverse_lookup(
        {"sampled": 30, "matched": 30, "mismatched": 0, "excludedTruncated": 12}
    )
    assert result["status"] == "MEASURED_PASS"
    assert result["sampled"] == 30
    assert result["excludedTruncated"] == 12


def test_o11_prime_fails_when_the_installed_shape_differs():
    result = collector.evaluate_enforcement_shape(
        {
            "checkPresent": True,
            "checkMatchesExpected": False,
            "checkValidated": True,
            "fkPresent": True,
            "fkMatchesExpected": True,
            "fkValidated": True,
            "nonOwnerUpdateGrantCount": 0,
        }
    )
    assert result["status"] == "MEASURED_FAIL"


def test_o11_prime_fails_when_the_constraint_is_gone():
    result = collector.evaluate_enforcement_shape(
        {
            "checkPresent": False,
            "checkMatchesExpected": False,
            "checkValidated": None,
            "fkPresent": True,
            "fkMatchesExpected": True,
            "fkValidated": True,
            "nonOwnerUpdateGrantCount": 0,
        }
    )
    assert result["status"] == "MEASURED_FAIL"
    assert result["checkPresent"] is False


def test_o14_without_a_recorded_bound_fails():
    result = collector.evaluate_measurement_freshness(
        {"verifiedRows": 5, "staleRows": 0, "unmatchedRows": 0, "maxAgeSeconds": None}
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "bound" in result["reason"]


def test_o14_stale_or_unmatched_rows_fail():
    assert (
        collector.evaluate_measurement_freshness(
            {"verifiedRows": 5, "staleRows": 1, "unmatchedRows": 0, "maxAgeSeconds": 86_400}
        )["status"]
        == "MEASURED_FAIL"
    )
    assert (
        collector.evaluate_measurement_freshness(
            {"verifiedRows": 5, "staleRows": 0, "unmatchedRows": 1, "maxAgeSeconds": 86_400}
        )["status"]
        == "MEASURED_FAIL"
    )


def test_o14_no_verified_row_is_not_a_pass():
    result = collector.evaluate_measurement_freshness(
        {"verifiedRows": 0, "staleRows": 0, "unmatchedRows": 0, "maxAgeSeconds": 86_400}
    )
    assert result["status"] == "NOT_OBSERVED"
    assert result["maxAgeSeconds"] == 86_400


def test_o14_records_the_bound_it_judged_with():
    result = collector.evaluate_measurement_freshness(
        {"verifiedRows": 3, "staleRows": 0, "unmatchedRows": 0, "maxAgeSeconds": 600}
    )
    assert result["status"] == "MEASURED_PASS"
    assert result["maxAgeSeconds"] == 600


# ------------------------------------------------- the verdict cannot be forged


def test_one_failure_makes_the_whole_verdict_fail():
    # A reader-shaped summary: the CHECK definition differs from migration 0054.
    evidence = _evidence(enforcement={**PASSING_ENFORCEMENT, "checkMatchesExpected": False})
    assert evidence["observations"]["O11_PRIME"]["status"] == "MEASURED_FAIL"
    assert evidence["verdict"] == "FAIL"
    assert evidence["acceptanceClaim"] is False


def test_an_unknown_status_is_a_defect_not_a_pass():
    with pytest.raises(ValueError):
        shared.overall_verdict({"O1": {"status": "PROBABLY_FINE"}}, ("O1",))


def test_pass_requires_every_registered_observation():
    all_pass = {key: {"status": "MEASURED_PASS"} for key in collector.REQUIRED_OBSERVATIONS}
    assert shared.overall_verdict(all_pass, collector.REQUIRED_OBSERVATIONS) == "PASS"
    one_short = deepcopy(all_pass)
    one_short["O8"] = {"status": "NOT_OBSERVED"}
    assert shared.overall_verdict(one_short, collector.REQUIRED_OBSERVATIONS) == "NOT_OBSERVED"


@pytest.mark.parametrize("key", ["O1", "O12"])
def test_validation_refuses_a_net_change_observation_that_claims_a_pass(key):
    evidence = _evidence()
    evidence["observations"][key] = {"status": "MEASURED_PASS"}
    evidence["verdict"] = shared.overall_verdict(
        evidence["observations"], collector.REQUIRED_OBSERVATIONS
    )
    evidence["acceptanceClaim"] = evidence["verdict"] == "PASS"
    with pytest.raises(ValueError, match="net-change"):
        collector.validate_evidence(evidence)


def test_validation_refuses_o8_passing_without_a_threshold():
    evidence = _evidence()
    evidence["observations"]["O8"] = {"status": "MEASURED_PASS"}
    evidence["verdict"] = shared.overall_verdict(
        evidence["observations"], collector.REQUIRED_OBSERVATIONS
    )
    evidence["acceptanceClaim"] = evidence["verdict"] == "PASS"
    with pytest.raises(ValueError, match="threshold"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("key", ["O3", "O5", "O9", "O10", "O13"])
def test_validation_refuses_an_external_observation_that_stops_saying_so(key):
    evidence = _evidence()
    evidence["observations"][key] = {"status": "NOT_OBSERVED", "reason": "quietly reclassified"}
    with pytest.raises(ValueError, match="external precondition"):
        collector.validate_evidence(evidence)


def test_validation_refuses_a_hand_written_verdict():
    evidence = _evidence()
    evidence["verdict"] = "PASS"
    evidence["acceptanceClaim"] = True
    with pytest.raises(ValueError, match="recomputed"):
        collector.validate_evidence(evidence)


def test_validation_refuses_an_acceptance_claim_without_a_pass():
    evidence = _evidence()
    evidence["acceptanceClaim"] = True
    with pytest.raises(ValueError, match="acceptanceClaim"):
        collector.validate_evidence(evidence)


def test_validation_refuses_a_shortened_observation_set():
    evidence = _evidence()
    del evidence["observations"]["O13"]
    with pytest.raises(ValueError):
        collector.validate_evidence(evidence)


def test_validation_refuses_a_rewritten_measured_here_list():
    evidence = _evidence()
    evidence["measuredHere"] = ["O2", "O6", "O11_PRIME", "O14", "O8"]
    with pytest.raises(ValueError, match="measuredHere"):
        collector.validate_evidence(evidence)


def test_validation_refuses_a_dirty_source_tree():
    provenance = _provenance()
    provenance["content_clean_diff"] = False
    with pytest.raises(ValueError, match="clean"):
        collector.build_evidence(
            database=_database(), provenance=provenance, source_env="INV_AUDIT_DSN"
        )


def test_validation_refuses_reversed_source_timestamps():
    database = _database()
    database["sourceFinishedAt"] = "2026-09-28T23:59:00Z"
    with pytest.raises(ValueError, match="reversed"):
        collector.build_evidence(
            database=database, provenance=_provenance(), source_env="INV_AUDIT_DSN"
        )


def test_the_excluded_boundaries_stay_excluded():
    evidence = _evidence()
    evidence["excludedBoundaries"]["O6-http"]["status"] = "MEASURED_PASS"
    with pytest.raises(ValueError, match="O6-http"):
        collector.validate_evidence(evidence)


# ----------------------------------------------------------------- entry points


def test_main_without_a_dsn_is_unavailable_not_a_pass(monkeypatch):
    monkeypatch.delenv("INV_AUDIT_DSN", raising=False)
    assert collector.main(["--dsn-env", "INV_AUDIT_DSN"]) == 2


def test_main_rejects_an_unsafe_label(monkeypatch):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://example/invalid")
    assert collector.main(["--label", "../escape"]) == 2


def test_main_rejects_an_out_of_range_sample_limit(monkeypatch):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://example/invalid")
    assert collector.main(["--o6-limit", "0"]) == 2


def test_exit_codes_never_map_an_unmeasured_verdict_to_zero():
    assert shared.EXIT_BY_VERDICT["NOT_OBSERVED"] == 3
    assert shared.EXIT_BY_VERDICT["FAIL"] == 1
    assert shared.EXIT_BY_VERDICT["PASS"] == 0


def test_the_criteria_binding_names_the_reviewed_document():
    evidence = _evidence()
    assert evidence["criteria"]["version"] == "1.2.0"
    assert evidence["criteria"]["path"].endswith("S09-DB_S10-DB_S10-ST_운영_판정_기준.md")
    assert len(evidence["criteria"]["sourceHead"]) == 40


def test_the_expectation_comes_from_the_migration_not_a_copy():
    shapes = collector.load_enforcement_expectation()
    assert shapes["expected_check"][0] == "c"
    assert "verified_at IS NULL" in shapes["expected_check"][1]
    assert shapes["expected_check"][2] is True
    assert shapes["expected_fk"][0] == "f"
    assert "pg_constraint" in shapes["check_sql"]


# ------------------------------------------------- F1-F3 regressions (card 128 r2)


def test_o2_without_a_recorded_seed_cannot_pass():
    """A sample nobody can redraw is not a measurement."""
    result = collector.evaluate_context_reproducibility(
        {"sampled": 40, "verified": 40, "mismatched": 0, "errored": 0}
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "seed" in result["reason"]


def test_o2_sample_is_ordered_by_a_seeded_digest_not_by_id():
    """Ordering by id would only ever look at the oldest bundles."""
    assert "md5(%(seed)s || b.bundle_id)" in collector.O2_BUNDLE_SQL
    assert "ORDER BY b.bundle_id" not in collector.O2_BUNDLE_SQL
    assert collector.O2_SAMPLE_SEED


def test_o2_pass_carries_the_seed_it_sampled_with():
    result = collector.evaluate_context_reproducibility(
        {
            "sampled": 25,
            "verified": 25,
            "mismatched": 0,
            "errored": 0,
            "sampleSeed": SEED,
            "sampleOrder": "md5(seed || bundle_id)",
        }
    )
    assert result["status"] == "MEASURED_PASS"
    assert result["sampleSeed"] == SEED


def test_o11_prime_fails_when_public_holds_the_update_grant():
    result = collector.evaluate_enforcement_shape(
        {
            "checkPresent": True,
            "checkMatchesExpected": True,
            "checkValidated": True,
            "fkPresent": True,
            "fkMatchesExpected": True,
            "fkValidated": True,
            "nonOwnerUpdateGrantCount": 2,
            "updateGranteesMatchExpected": False,
            "publicUpdateGrant": True,
        }
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "PUBLIC" in result["reason"]


def test_o11_prime_fails_on_an_extra_grantee_even_without_public():
    result = collector.evaluate_enforcement_shape(
        {
            "checkPresent": True,
            "checkMatchesExpected": True,
            "checkValidated": True,
            "fkPresent": True,
            "fkMatchesExpected": True,
            "fkValidated": True,
            "nonOwnerUpdateGrantCount": 2,
            "updateGranteesMatchExpected": False,
            "publicUpdateGrant": False,
        }
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "grantees" in result["reason"]


def test_o11_prime_passes_only_when_the_grantees_match_the_migration():
    result = collector.evaluate_enforcement_shape(
        {
            "checkPresent": True,
            "checkMatchesExpected": True,
            "checkValidated": True,
            "fkPresent": True,
            "fkMatchesExpected": True,
            "fkValidated": True,
            "nonOwnerUpdateGrantCount": 1,
            "updateGranteesMatchExpected": True,
            "publicUpdateGrant": False,
        }
    )
    assert result["status"] == "MEASURED_PASS"
    assert result["grantShapeSource"] == "information_schema.column_privileges"


def test_the_expected_grantee_comes_from_the_migration_grant_statement():
    shapes = collector.load_enforcement_expectation()
    assert shapes["expected_update_grantees"] == ("inv_app",)


def test_o6_and_its_independent_count_share_one_connection_by_construction():
    """The snapshot handle exists so the SQL cannot get a second connection.

    If someone reintroduces a separate engine or psycopg.connect for the count,
    this assertion is the thing that notices.
    """
    import inspect

    source = inspect.getsource(collector.collect_database)
    assert "SnapshotHandle(session)" in source
    assert "psycopg.connect" not in source
    handle_source = inspect.getsource(collector.SnapshotHandle)
    assert "session.connection().connection.driver_connection" in handle_source


def test_o2_refuses_a_seed_the_executor_chose():
    """Recording a seed gives reproducibility, not pre-registration.

    An executor free to pick the seed could try several and submit only the run
    whose sample misses a corrupted bundle; the report would look self-consistent.
    Only the registered seed carries a verdict.
    """
    result = collector.evaluate_context_reproducibility(
        {
            "sampled": 40,
            "verified": 40,
            "mismatched": 0,
            "errored": 0,
            "sampleSeed": "attacker-chosen",
            "sampleOrder": "md5(seed || bundle_id)",
        }
    )
    assert result["status"] == "MEASURED_FAIL"
    assert "pre-registered" in result["reason"]
    assert result["registeredSeed"] == collector.O2_SAMPLE_SEED


def test_the_seed_is_not_an_operator_flag():
    """A flag would make the seed the executor's choice; there must not be one."""
    import argparse

    options = {
        action.option_strings[0]
        for action in collector.parser()._actions
        if isinstance(action, argparse.Action) and action.option_strings
    }
    assert "--o2-seed" not in options
    assert "--o2-limit" in options


# ------------------------- FK shape must be read positionally (train-2 failure)


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeShapeConn:
    """Answers the two shape queries positionally, like the migration does.

    Migration 0054's FK_SHAPE selects two unnamed array_agg columns, so a mapping
    row factory keeps only one of them. This fake returns the ten-element tuple a
    positional read gives, which is what the collector must ask for.
    """

    def __init__(self, fk_row, check_row, grantees=("inv_app",)):
        self.fk_row = fk_row
        self.check_row = check_row
        self.grantees = grantees
        self.positional_calls = 0

    def execute_positional(self, statement, params=None):
        self.positional_calls += 1
        if "pg_get_constraintdef" in statement:
            return _FakeCursor([self.check_row])
        return _FakeCursor([self.fk_row])

    def execute(self, statement, params=None):
        assert "column_privileges" in statement, (
            "shape queries must not be read through the mapping cursor"
        )
        return _FakeCursor([{"grantee": name} for name in self.grantees])


def _expected_rows():
    shapes = collector.load_enforcement_expectation()
    check = shapes["expected_check"]
    fk = shapes["expected_fk"]
    return (
        tuple(fk[:2]) + (list(fk[2]), list(fk[3])) + tuple(fk[4:7]) + (fk[7], fk[8], fk[9]),
        (check[0], check[1], check[2]),
    )


def test_the_fk_shape_is_read_positionally_and_keeps_all_ten_elements():
    fk_row, check_row = _expected_rows()
    conn = _FakeShapeConn(fk_row, check_row)
    summary = collector.read_enforcement_shape(conn)
    assert conn.positional_calls == 2, "both shape queries must use the positional cursor"
    assert summary["fkShapeElementCount"] == 10, (
        "a mapping read collapses the two array_agg columns to nine elements"
    )
    assert summary["fkMatchesExpected"] is True
    assert summary["checkMatchesExpected"] is True
    assert collector.evaluate_enforcement_shape(summary)["status"] == "MEASURED_PASS"


def test_a_genuinely_changed_fk_still_fails():
    """The positional read must not turn the check into a rubber stamp."""
    fk_row, check_row = _expected_rows()
    tampered = list(fk_row)
    tampered[6] = "f"  # confmatchtype: FULL instead of the expected SIMPLE
    summary = collector.read_enforcement_shape(_FakeShapeConn(tuple(tampered), check_row))
    assert summary["fkMatchesExpected"] is False
    assert collector.evaluate_enforcement_shape(summary)["status"] == "MEASURED_FAIL"


def test_a_missing_fk_row_is_reported_as_absent():
    fk_row, check_row = _expected_rows()
    conn = _FakeShapeConn(fk_row, check_row)
    conn.execute_positional = lambda statement, params=None: _FakeCursor([])
    summary = collector.read_enforcement_shape(conn)
    assert summary["fkPresent"] is False
    assert summary["checkPresent"] is False
    assert summary["fkShapeElementCount"] == 0
    assert collector.evaluate_enforcement_shape(summary)["status"] == "MEASURED_FAIL"


# ------------------------------- labels the collector cannot or did not derive
#
# Dispatch 63123265 priority 2: with the empty fixture, replacing O1, O8 or O12
# by MEASURED_FAIL and recomputing the verdict validated as FAIL, and O2 or O6
# accepted a bare MEASURED_PASS without a sample.  The controls after these
# keep genuinely measured failures and valid samples accepted.


def _recomputed(evidence):
    evidence["verdict"] = shared.overall_verdict(
        evidence["observations"], collector.REQUIRED_OBSERVATIONS
    )
    evidence["acceptanceClaim"] = evidence["verdict"] == "PASS"
    return evidence


UNMEASURABLE = [
    ("O1", "5-1", "net-change"),
    ("O12", "5-1", "net-change"),
    ("O8", "3-2", "threshold"),
]


@pytest.mark.parametrize(("key", "section", "message"), UNMEASURABLE)
def test_validation_refuses_an_unmeasurable_observation_that_claims_a_failure(
    key, section, message
):
    evidence = _evidence()
    evidence["observations"][key] = {
        "status": "MEASURED_FAIL",
        "criteriaSection": section,
        "reason": "one reading",
    }
    _recomputed(evidence)
    assert evidence["verdict"] == "FAIL"  # the unsupported verdict the defect produced
    with pytest.raises(ValueError, match=message):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(("key", "section", "message"), UNMEASURABLE)
@pytest.mark.parametrize(
    "status", ["MEASURED_PASS", "BLOCKED_EXTERNAL", "RECORDED_ONLY", "NOT_REGISTERED"]
)
def test_validation_permits_only_not_observed_for_an_unmeasurable_observation(
    key, section, message, status
):
    evidence = _evidence()
    evidence["observations"][key] = {**evidence["observations"][key], "status": status}
    _recomputed(evidence)
    with pytest.raises(ValueError, match=message):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(("key", "section", "message"), UNMEASURABLE)
def test_validation_binds_an_unmeasurable_observation_to_its_criteria_section(
    key, section, message
):
    evidence = _evidence()
    assert evidence["observations"][key]["criteriaSection"] == section
    evidence["observations"][key]["criteriaSection"] = "9-9"
    with pytest.raises(ValueError, match=message):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("key", ["O2", "O6", "O11_PRIME", "O14"])
def test_validation_refuses_a_bare_measured_pass(key):
    evidence = _evidence()
    evidence["observations"][key] = {"status": "MEASURED_PASS"}
    _recomputed(evidence)
    with pytest.raises(ValueError, match="evaluator|O11_PRIME"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("key", ["O2", "O6", "O11_PRIME", "O14"])
def test_validation_refuses_a_bare_measured_failure(key):
    evidence = _evidence()
    evidence["observations"][key] = {"status": "MEASURED_FAIL"}
    _recomputed(evidence)
    with pytest.raises(ValueError, match="evaluator|O11_PRIME"):
        collector.validate_evidence(evidence)


def _o2(sampled, verified, mismatched=0, errored=0, seed=SEED):
    return collector.evaluate_context_reproducibility(
        {"sampled": sampled, "verified": verified, "mismatched": mismatched,
         "errored": errored, "sampleSeed": seed}
    )


def _o6(sampled, matched, mismatched=0, excluded=0):
    return collector.evaluate_reverse_lookup(
        {"sampled": sampled, "matched": matched, "mismatched": mismatched,
         "excludedTruncated": excluded}
    )


def _relabelled(observation, status):
    return {**observation, "status": status}


@pytest.mark.parametrize(
    ("key", "observation"),
    [
        # a pass below the pre-registered minimum sample
        ("O2", _relabelled(_o2(19, 19), "MEASURED_PASS")),
        ("O6", _relabelled(_o6(29, 29), "MEASURED_PASS")),
        # a pass whose counts contain a mismatch or an error
        ("O2", _relabelled(_o2(40, 39, mismatched=1), "MEASURED_PASS")),
        ("O2", _relabelled(_o2(40, 39, errored=1), "MEASURED_PASS")),
        ("O6", _relabelled(_o6(40, 39, mismatched=1), "MEASURED_PASS")),
        # a pass whose counts do not add up
        ("O2", {**_o2(20, 20), "verified": 10}),
        ("O6", {**_o6(30, 30), "matched": 10}),
        # a pass sampled with a seed nobody registered
        ("O2", {**_o2(20, 20), "sampleSeed": "chosen-after-the-fact"}),
        # a minimum sample rewritten next to the counts
        ("O2", {**_o2(5, 5), "minimumSample": 5, "status": "MEASURED_PASS"}),
        # a failure whose counts pass
        ("O2", _relabelled(_o2(20, 20), "MEASURED_FAIL")),
        ("O6", _relabelled(_o6(30, 30), "MEASURED_FAIL")),
        # NOT_OBSERVED hiding a measured mismatch
        ("O2", _relabelled(_o2(40, 39, mismatched=1), "NOT_OBSERVED")),
        ("O6", _relabelled(_o6(40, 39, mismatched=1), "NOT_OBSERVED")),
        # NOT_OBSERVED with no record of what was read
        ("O2", {"status": "NOT_OBSERVED"}),
        ("O6", {"status": "NOT_OBSERVED"}),
    ],
)
def test_validation_refuses_a_label_its_counts_do_not_produce(key, observation):
    evidence = _evidence()
    evidence["observations"][key] = observation
    _recomputed(evidence)
    with pytest.raises(ValueError, match="evaluator"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(
    ("key", "observation"),
    [
        ("O2", {**_o2(20, 20), "sampled": True, "verified": True}),
        ("O2", {**_o2(20, 20), "sampled": 20.0}),
        ("O2", {**_o2(40, 39, mismatched=1), "mismatched": -1, "verified": 41}),
        ("O6", {**_o6(30, 30), "sampled": 30.0, "matched": 30.0}),
        ("O6", {**_o6(30, 30), "excludedTruncated": -3}),
        ("O14", {**collector.evaluate_measurement_freshness(
            {"verifiedRows": 3, "staleRows": 0, "unmatchedRows": 0, "maxAgeSeconds": 600}
        ), "maxAgeSeconds": True}),
    ],
)
def test_validation_refuses_counts_that_are_not_non_negative_integers(key, observation):
    evidence = _evidence()
    evidence["observations"][key] = observation
    _recomputed(evidence)
    with pytest.raises(ValueError, match="non-negative integer"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("value", ["twenty", [20], {"n": 20}])
def test_validation_refuses_counts_that_are_not_readable(value):
    evidence = _evidence()
    evidence["observations"]["O2"] = {**_o2(20, 20), "sampled": value}
    _recomputed(evidence)
    with pytest.raises(ValueError):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("key", ["O2", "O6", "O11_PRIME", "O14"])
def test_validation_refuses_a_measured_observation_that_is_not_an_object(key):
    evidence = _evidence()
    evidence["observations"][key] = "MEASURED_PASS"
    with pytest.raises(ValueError, match="observation object"):
        collector.validate_evidence(evidence)


# Positive controls: everything an evaluator genuinely produces still builds,
# validates and keeps its recomputed verdict.

def _summary(sampled, verified, mismatched=0, errored=0, seed=SEED):
    return {
        "sampled": sampled,
        "verified": verified,
        "mismatched": mismatched,
        "errored": errored,
        "sampleSeed": seed,
    }


def _freshness(verified, stale=0, unmatched=0, max_age=600):
    return {
        "verifiedRows": verified,
        "staleRows": stale,
        "unmatchedRows": unmatched,
        "maxAgeSeconds": max_age,
    }


def _grantees_sha256(*names):
    """The reader's grantee digest: sorted names joined by NUL."""
    return shared.sha256_text("\0".join(sorted(names)))


#: The expected digest an actual migration 0054 reader records (GRANT ... TO
#: inv_app).  Written out here so the test does not reuse the collector's own
#: derivation.
DECLARED_GRANTEES_SHA256 = "47fe7b428ac44854b1ccef36b13bf729f429d9939bc83abe67961f9ca3dccb4f"

PASSING_ENFORCEMENT = {
    "checkPresent": True,
    "checkMatchesExpected": True,
    "checkValidated": True,
    "fkPresent": True,
    "fkMatchesExpected": True,
    "fkValidated": True,
    "nonOwnerUpdateGrantCount": 1,
    "updateGranteesSha256": DECLARED_GRANTEES_SHA256,
    "expectedUpdateGranteesSha256": DECLARED_GRANTEES_SHA256,
    "updateGranteesMatchExpected": True,
    "publicUpdateGrant": False,
}

#: What the reader returns when PUBLIC also holds the UPDATE grant.
PUBLIC_GRANT_ENFORCEMENT = {
    **PASSING_ENFORCEMENT,
    "nonOwnerUpdateGrantCount": 2,
    "updateGranteesSha256": _grantees_sha256("PUBLIC", "inv_app"),
    "updateGranteesMatchExpected": False,
    "publicUpdateGrant": True,
}


@pytest.mark.parametrize(
    ("kwargs", "key", "status", "verdict"),
    [
        ({"context": _summary(40, 39, mismatched=1)},
         "O2", "MEASURED_FAIL", "FAIL"),
        ({"context": _summary(40, 39, errored=1)},
         "O2", "MEASURED_FAIL", "FAIL"),
        ({"context": _summary(40, 10)},
         "O2", "MEASURED_FAIL", "FAIL"),
        ({"context": {"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0}},
         "O2", "MEASURED_FAIL", "FAIL"),
        ({"context": _summary(20, 20, seed="other")},
         "O2", "MEASURED_FAIL", "FAIL"),
        ({"context": _summary(19, 19)},
         "O2", "NOT_OBSERVED", "NOT_OBSERVED"),
        ({"context": _summary(20, 20)},
         "O2", "MEASURED_PASS", "NOT_OBSERVED"),
        ({"reverse": {"sampled": 100, "matched": 99, "mismatched": 1, "excludedTruncated": 3}},
         "O6", "MEASURED_FAIL", "FAIL"),
        ({"reverse": {"sampled": 40, "matched": 10, "mismatched": 0, "excludedTruncated": 0}},
         "O6", "MEASURED_FAIL", "FAIL"),
        ({"reverse": {"sampled": 29, "matched": 29, "mismatched": 0, "excludedTruncated": 2}},
         "O6", "NOT_OBSERVED", "NOT_OBSERVED"),
        ({"reverse": {"sampled": 30, "matched": 30, "mismatched": 0, "excludedTruncated": 12}},
         "O6", "MEASURED_PASS", "NOT_OBSERVED"),
        ({"enforcement": PASSING_ENFORCEMENT}, "O11_PRIME", "MEASURED_PASS", "NOT_OBSERVED"),
        ({"enforcement": PUBLIC_GRANT_ENFORCEMENT}, "O11_PRIME", "MEASURED_FAIL", "FAIL"),
        ({"freshness": _freshness(3, stale=0, unmatched=0, max_age=600)},
         "O14", "MEASURED_PASS", "NOT_OBSERVED"),
        ({"freshness": _freshness(5, stale=1, unmatched=0, max_age=600)},
         "O14", "MEASURED_FAIL", "FAIL"),
        ({"freshness": _freshness(0, stale=0, unmatched=0, max_age=600)},
         "O14", "NOT_OBSERVED", "NOT_OBSERVED"),
        ({"freshness": _freshness(5, stale=0, unmatched=0, max_age=None)},
         "O14", "MEASURED_FAIL", "FAIL"),
    ],
)
def test_genuinely_measured_results_still_build_and_keep_their_verdict(
    kwargs, key, status, verdict
):
    evidence = _evidence(**kwargs)
    assert evidence["observations"][key]["status"] == status
    assert evidence["verdict"] == verdict
    assert evidence["acceptanceClaim"] is False
    collector.validate_evidence(deepcopy(evidence))
    for unmeasurable, section, _ in UNMEASURABLE:
        assert evidence["observations"][unmeasurable] == {
            **evidence["observations"][unmeasurable],
            "status": "NOT_OBSERVED",
            "criteriaSection": section,
        }


def test_a_valid_sample_across_every_measured_observation_still_validates():
    evidence = _evidence(
        context={"sampled": 25, "verified": 25, "mismatched": 0, "errored": 0, "sampleSeed": SEED},
        reverse={"sampled": 31, "matched": 31, "mismatched": 0, "excludedTruncated": 0},
        enforcement=PASSING_ENFORCEMENT,
        freshness={"verifiedRows": 2, "staleRows": 0, "unmatchedRows": 0, "maxAgeSeconds": 600},
    )
    for key in ("O2", "O6", "O11_PRIME", "O14"):
        assert evidence["observations"][key]["status"] == "MEASURED_PASS"
    # O1/O8/O12 and the externally blocked rows keep the overall verdict open.
    assert evidence["verdict"] == "NOT_OBSERVED"
    assert evidence["acceptanceClaim"] is False
    collector.validate_evidence(deepcopy(evidence))


@pytest.mark.parametrize(
    "summary",
    [
        {"sampled": 40, "verified": 10, "mismatched": 0, "errored": 0, "sampleSeed": SEED},
        {"sampled": 40, "verified": 39, "mismatched": 1, "errored": 0, "sampleSeed": SEED},
        {"sampled": 19, "verified": 19, "mismatched": 0, "errored": 0, "sampleSeed": SEED},
        {"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0, "sampleSeed": SEED},
        {"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0, "sampleSeed": "other"},
        {"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0},
    ],
)
def test_o2_records_every_input_it_judged(summary):
    result = collector.evaluate_context_reproducibility(summary)
    assert collector.evaluate_context_reproducibility(result) == result


@pytest.mark.parametrize(
    "summary",
    [
        {"sampled": 40, "matched": 10, "mismatched": 0},
        {"sampled": 100, "matched": 99, "mismatched": 1, "excludedTruncated": 3},
        {"sampled": 29, "matched": 29, "mismatched": 0, "excludedTruncated": 2},
        {"sampled": 30, "matched": 30, "mismatched": 0, "excludedTruncated": 12},
    ],
)
def test_o6_records_every_input_it_judged(summary):
    result = collector.evaluate_reverse_lookup(summary)
    assert collector.evaluate_reverse_lookup(result) == result


# ------------------------------------------------ version-1 receipts (63123265)
#
# Review of 65f330a8: the original writer omitted inputs the current evaluator
# records, under the same schema version, so genuine v1 receipts were refused.
# These receipts were written and accepted by the 63123265 collector itself
# (tests/core/fixtures/s09_s10_v1/generate_receipts.py).

V1_RECEIPTS_PATH = (
    Path(__file__).parent / "fixtures" / "s09_s10_v1" / "receipts_63123265.json"
)
V1_DOCUMENT = json.loads(V1_RECEIPTS_PATH.read_text(encoding="utf-8"))
V1_RECEIPTS = {item["name"]: item for item in V1_DOCUMENT["receipts"]}


def _v1(name):
    return deepcopy(V1_RECEIPTS[name]["evidence"])


def test_the_v1_receipts_come_from_the_original_writer():
    assert V1_DOCUMENT["writerRevision"] == "63123265405fdb2f3226222c2c637a0d2b4f4a3b"
    assert len(V1_RECEIPTS) == 30
    for item in V1_RECEIPTS.values():
        assert item["evidence"]["schemaVersion"] == collector.SCHEMA_VERSION
        assert item["evidence"]["provenance"]["collectorSha256"] == V1_DOCUMENT["writerSha256"]


@pytest.mark.parametrize("name", sorted(V1_RECEIPTS))
def test_every_v1_receipt_is_still_accepted_unchanged(name):
    evidence = _v1(name)
    collector.validate_evidence(evidence)
    assert evidence == V1_RECEIPTS[name]["evidence"]


@pytest.mark.parametrize(
    ("name", "key", "omitted"),
    [
        ("o2-hash-mismatch", "O2", {"sampleSeed"}),
        ("o2-rebuild-error", "O2", {"sampleSeed"}),
        ("o2-accounting", "O2", {"sampleSeed"}),
        ("o2-below-minimum", "O2", {"verified", "mismatched", "errored", "sampleSeed"}),
        ("o2-empty-sample", "O2", {"verified", "mismatched", "errored", "sampleSeed"}),
        ("o6-below-minimum-one", "O6", {"matched", "mismatched"}),
        ("o6-empty", "O6", {"matched", "mismatched"}),
    ],
)
def test_the_v1_shapes_are_read_without_adding_the_omitted_inputs(name, key, omitted):
    v1 = V1_RECEIPTS[name]
    record = v1["evidence"]["observations"][key]
    current = _evidence(**v1["inputs"])["observations"][key]
    assert set(current) - set(record) == omitted
    assert {name: current[name] for name in record} == record
    # the reader checks the v1 record; it does not rewrite it
    evidence = _v1(name)
    collector.validate_evidence(evidence)
    assert evidence["observations"][key] == record


V1_COMPLETE = sorted(n for n, r in V1_RECEIPTS.items() if r["readerCountsComplete"])
V1_OMITTING = sorted(n for n, r in V1_RECEIPTS.items() if not r["readerCountsComplete"])


@pytest.mark.parametrize("name", V1_COMPLETE)
def test_the_current_writer_keeps_each_v1_label_and_verdict(name):
    v1 = V1_RECEIPTS[name]
    current = _evidence(**v1["inputs"])
    assert current["verdict"] == v1["evidence"]["verdict"]
    for key in collector.REQUIRED_OBSERVATIONS:
        assert (
            current["observations"][key]["status"]
            == v1["evidence"]["observations"][key]["status"]
        )
    collector.validate_evidence(deepcopy(current))


@pytest.mark.parametrize(
    ("name", "key", "change"),
    [
        # a v1 record relabelled as a pass, which no v1 shape can carry
        ("o2-below-minimum", "O2", {"status": "MEASURED_PASS"}),
        ("o2-hash-mismatch", "O2", {"status": "MEASURED_PASS"}),
        ("o6-below-minimum-one", "O6", {"status": "MEASURED_PASS"}),
        # a v1 below-minimum record whose sample reaches the minimum
        ("o2-below-minimum", "O2", {"sampled": 25}),
        ("o6-below-minimum-one", "O6", {"sampled": 30}),
        # a v1 failure whose counts pass
        ("o2-hash-mismatch", "O2", {"verified": 20, "mismatched": 0}),
        ("o2-accounting", "O2", {"verified": 40}),
        # a v1 failure with a rewritten reason or minimum
        ("o2-hash-mismatch", "O2", {"reason": "anything"}),
        ("o2-hash-mismatch", "O2", {"minimumSample": 5}),
        ("o6-below-minimum-one", "O6", {"minimumSample": 1}),
        # a v1 record that now claims NOT_OBSERVED for a measured failure
        ("o2-hash-mismatch", "O2", {"status": "NOT_OBSERVED"}),
        # a v1 shape mixed with part of the current one
        ("o2-below-minimum", "O2", {"verified": 19}),
    ],
)
def test_a_changed_v1_record_is_refused(name, key, change):
    evidence = _v1(name)
    evidence["observations"][key].update(change)
    _recomputed(evidence)
    with pytest.raises(ValueError, match="evaluator"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("name", ["o2-below-minimum", "o2-empty-sample", "o6-below-minimum-one"])
def test_no_v1_field_set_can_carry_a_pass(name):
    key = "O6" if name.startswith("o6") else "O2"
    evidence = _v1(name)
    record = evidence["observations"][key]
    record.update(status="MEASURED_PASS", sampled=40)
    record.pop("reason")
    _recomputed(evidence)
    with pytest.raises(ValueError, match="evaluator"):
        collector.validate_evidence(evidence)


def test_a_v1_record_cannot_drop_the_seed_from_a_pass():
    evidence = _v1("o2-pass")
    del evidence["observations"]["O2"]["sampleSeed"]
    with pytest.raises(ValueError, match="evaluator"):
        collector.validate_evidence(evidence)


# ---------------------------------------------- O11' must be a possible read


def test_the_o11_invariants_are_migration_0054s_own():
    shapes = collector.load_enforcement_expectation()
    assert shapes["expected_check"][2] is collector.O11_EXPECTED_VALIDATED
    assert shapes["expected_fk"][-1] is collector.O11_EXPECTED_VALIDATED
    assert collector.o11_declared_grantees() == ("inv_app",)
    assert collector.o11_expected_grantees_sha256() == DECLARED_GRANTEES_SHA256
    assert _grantees_sha256("inv_app") == DECLARED_GRANTEES_SHA256


@pytest.mark.parametrize(
    "declared",
    [
        None,  # migration 0054 as written: GRANT ... TO inv_app
        ("zeta_role", "alpha_role"),  # an unsorted multi-grantee declaration
    ],
)
def test_the_expected_grantee_digest_is_what_the_reader_records(monkeypatch, declared):
    """The validator's digest uses the reader's encoding: sorted, NUL-joined."""
    real = collector.load_enforcement_expectation()
    shapes = dict(real)
    if declared is not None:
        shapes["expected_update_grantees"] = declared
    grantees = list(reversed(shapes["expected_update_grantees"]))

    class _Rows:
        def fetchall(self):
            return [{"grantee": name} for name in grantees]

    class _Conn:
        def execute(self, statement, params=None):
            return _Rows()

    def _positional(conn, statement):
        if statement == shapes["check_sql"]:
            return [shapes["expected_check"]]
        return [tuple(shapes["expected_fk"])]

    monkeypatch.setattr(collector, "load_enforcement_expectation", lambda: shapes)
    monkeypatch.setattr(collector, "_positional_rows", _positional)
    collector.o11_declared_grantees.cache_clear()
    try:
        summary = collector.read_enforcement_shape(_Conn())
        assert summary["expectedUpdateGranteesSha256"] == (
            collector.o11_expected_grantees_sha256()
        )
        assert summary["expectedUpdateGranteesSha256"] == _grantees_sha256(
            *shapes["expected_update_grantees"]
        )
        assert summary["nonOwnerUpdateGrantCount"] == len(collector.o11_declared_grantees())
        evidence = _evidence(enforcement=summary)
        assert evidence["observations"]["O11_PRIME"]["status"] == "MEASURED_PASS"
        if declared is None:
            assert summary["expectedUpdateGranteesSha256"] == DECLARED_GRANTEES_SHA256
    finally:
        collector.o11_declared_grantees.cache_clear()


def test_validation_refuses_a_self_consistent_pass_for_another_role():
    """Both digests supplied by the record agree, but about a role 0054 never names."""
    other = _grantees_sha256("different_role")
    evidence = _evidence()
    evidence["observations"]["O11_PRIME"] = {
        **_o11_pass_record(),
        "updateGranteesSha256": other,
        "expectedUpdateGranteesSha256": other,
    }
    assert evidence["observations"]["O11_PRIME"]["status"] == "MEASURED_PASS"
    assert evidence["observations"]["O11_PRIME"]["nonOwnerUpdateGrantCount"] == 1
    _recomputed(evidence)
    with pytest.raises(ValueError, match="declared grantee set"):
        collector.validate_evidence(evidence)
    with pytest.raises(ValueError, match="declared grantee set"):
        _evidence(
            enforcement={
                **PASSING_ENFORCEMENT,
                "updateGranteesSha256": other,
                "expectedUpdateGranteesSha256": other,
            }
        )


def test_a_genuine_wrong_grantee_is_a_measured_failure():
    summary = {
        **PASSING_ENFORCEMENT,
        "updateGranteesSha256": _grantees_sha256("different_role"),
        "updateGranteesMatchExpected": False,
    }
    evidence = _evidence(enforcement=summary)
    record = evidence["observations"]["O11_PRIME"]
    assert record["status"] == "MEASURED_FAIL"
    assert record["expectedUpdateGranteesSha256"] == DECLARED_GRANTEES_SHA256
    assert evidence["verdict"] == "FAIL"
    collector.validate_evidence(deepcopy(evidence))
    # claiming that wrong grantee matches is refused
    evidence["observations"]["O11_PRIME"]["updateGranteesMatchExpected"] = True
    with pytest.raises(ValueError, match="O11_PRIME"):
        collector.validate_evidence(evidence)


def _o11_pass_record():
    return deepcopy(_evidence(enforcement=PASSING_ENFORCEMENT)["observations"]["O11_PRIME"])


@pytest.mark.parametrize(
    "change",
    [
        {"checkValidated": False},
        {"checkValidated": None},
        {"fkValidated": False},
        {"fkPresent": False},
        {"fkPresent": False, "fkValidated": None},
        {"checkPresent": False, "checkValidated": None},
        {"expectedUpdateGranteesSha256": "not-a-digest"},
        {"updateGranteesSha256": "D" * 64, "expectedUpdateGranteesSha256": "D" * 64},
        {"updateGranteesSha256": "e" * 64},
        {"expectedUpdateGranteesSha256": "e" * 64},
        {"nonOwnerUpdateGrantCount": True},
        {"nonOwnerUpdateGrantCount": 0},
        {"nonOwnerUpdateGrantCount": 2},
        {"nonOwnerUpdateGrantCount": -1},
        {"nonOwnerUpdateGrantCount": None},
        {"checkPresent": 1},
        {"publicUpdateGrant": None},
    ],
)
def test_validation_refuses_an_impossible_o11_pass(change):
    evidence = _evidence()
    evidence["observations"]["O11_PRIME"] = {**_o11_pass_record(), **change}
    _recomputed(evidence)
    with pytest.raises(ValueError, match="O11_PRIME"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(
    "summary",
    [
        # absent yet matching, or absent with a validated state
        {**PASSING_ENFORCEMENT, "checkPresent": False, "checkValidated": None,
         "fkMatchesExpected": False},
        {**PASSING_ENFORCEMENT, "checkPresent": False, "checkMatchesExpected": False},
        # matching while unvalidated (the whole tuple includes convalidated)
        {**PASSING_ENFORCEMENT, "fkValidated": False, "publicUpdateGrant": True},
        # present but with no validated state read
        {**PASSING_ENFORCEMENT, "checkMatchesExpected": False, "checkValidated": None},
        {**PASSING_ENFORCEMENT, "fkMatchesExpected": False, "fkValidated": "true"},
        # grantee match that contradicts the digests or the PUBLIC grant
        {**PUBLIC_GRANT_ENFORCEMENT, "updateGranteesMatchExpected": True},
        {**PUBLIC_GRANT_ENFORCEMENT, "updateGranteesSha256": DECLARED_GRANTEES_SHA256},
        {**PUBLIC_GRANT_ENFORCEMENT, "nonOwnerUpdateGrantCount": 0},
        # an observed grantee digest that no reader writes
        {**PASSING_ENFORCEMENT, "updateGranteesSha256": "not-a-digest",
         "updateGranteesMatchExpected": False},
    ],
)
def test_validation_refuses_an_impossible_o11_failure(summary):
    evidence = _evidence()
    evidence["observations"]["O11_PRIME"] = collector.evaluate_enforcement_shape(summary)
    assert evidence["observations"]["O11_PRIME"]["status"] == "MEASURED_FAIL"
    _recomputed(evidence)
    with pytest.raises(ValueError, match="O11_PRIME"):
        collector.validate_evidence(evidence)
    with pytest.raises(ValueError, match="O11_PRIME"):
        _evidence(enforcement=summary)


@pytest.mark.parametrize(
    "summary",
    [
        # the constraint is gone
        {**PASSING_ENFORCEMENT, "checkPresent": False, "checkMatchesExpected": False,
         "checkValidated": None},
        {**PASSING_ENFORCEMENT, "fkPresent": False, "fkMatchesExpected": False,
         "fkValidated": None},
        # present but not validated
        {**PASSING_ENFORCEMENT, "checkMatchesExpected": False, "checkValidated": False},
        {**PASSING_ENFORCEMENT, "fkMatchesExpected": False, "fkValidated": False},
        # definition changed
        {**PASSING_ENFORCEMENT, "fkMatchesExpected": False},
        # PUBLIC or an undeclared grantee holds the UPDATE grant
        PUBLIC_GRANT_ENFORCEMENT,
        {**PASSING_ENFORCEMENT, "nonOwnerUpdateGrantCount": 2,
         "updateGranteesSha256": _grantees_sha256("inv_app", "other_role"),
         "updateGranteesMatchExpected": False},
        # no grant at all
        {**PASSING_ENFORCEMENT, "nonOwnerUpdateGrantCount": 0,
         "updateGranteesSha256": _grantees_sha256(), "updateGranteesMatchExpected": False},
    ],
)
def test_genuine_o11_failures_are_still_measured(summary):
    evidence = _evidence(enforcement=summary)
    assert evidence["observations"]["O11_PRIME"]["status"] == "MEASURED_FAIL"
    assert evidence["verdict"] == "FAIL"
    collector.validate_evidence(deepcopy(evidence))


# ------------------------------------------------ O14 counts must be possible


@pytest.mark.parametrize(
    "summary",
    [
        _freshness(0, stale=2),
        _freshness(1, stale=1, unmatched=1),
        _freshness(3, stale=2, unmatched=2),
    ],
)
def test_validation_refuses_more_stale_or_unmatched_rows_than_verified(summary):
    evidence = _evidence()
    evidence["observations"]["O14"] = collector.evaluate_measurement_freshness(summary)
    assert evidence["observations"]["O14"]["status"] == "MEASURED_FAIL"
    _recomputed(evidence)
    with pytest.raises(ValueError, match="cannot exceed"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("staleRows", "oops"),
        ("unmatchedRows", "2"),
        ("verifiedRows", [3]),
        ("verifiedRows", None),
        ("maxAgeSeconds", "600"),
    ],
)
def test_validation_refuses_o14_counts_that_are_not_integers(name, value):
    evidence = _evidence(freshness=_freshness(3))
    assert evidence["observations"]["O14"]["status"] == "MEASURED_PASS"
    evidence["observations"]["O14"][name] = value
    with pytest.raises(ValueError, match=f"O14.{name} must be an integer"):
        collector.validate_evidence(evidence)


def test_validation_refuses_a_zero_bound_on_an_o14_failure():
    evidence = _evidence(freshness=_freshness(5, stale=1))
    evidence["observations"]["O14"]["maxAgeSeconds"] = 0
    with pytest.raises(ValueError, match="positive bound"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize(
    ("summary", "status"),
    [
        (_freshness(0), "NOT_OBSERVED"),
        (_freshness(2, stale=2), "MEASURED_FAIL"),
        (_freshness(2, unmatched=2), "MEASURED_FAIL"),
        (_freshness(4, stale=1, unmatched=3), "MEASURED_FAIL"),
        (_freshness(4, stale=1, unmatched=1), "MEASURED_FAIL"),
    ],
)
def test_possible_o14_results_still_build(summary, status):
    evidence = _evidence(freshness=summary)
    assert evidence["observations"]["O14"]["status"] == status
    collector.validate_evidence(deepcopy(evidence))


# ----------------------------------------------------- malformed containers


@pytest.mark.parametrize("observations", [["O2"], "O2", 1, True, None])
def test_malformed_observations_are_refused_cleanly(observations):
    evidence = _evidence()
    evidence["observations"] = observations
    with pytest.raises(ValueError, match="observations must be an object"):
        collector.validate_evidence(evidence)


@pytest.mark.parametrize("evidence", [[], "evidence", None])
def test_malformed_evidence_is_refused_cleanly(evidence):
    with pytest.raises(ValueError, match="evidence must be an object"):
        collector.validate_evidence(evidence)


# -------------------------------------------- raw counts are checked as read
#
# Review of d1f54bb8: the evaluators converted raw counts with int() before any
# check, so build_evidence truncated 0.5 stale rows to a pass, read True as a
# row and "3" as three, and raised TypeError on None.

MALFORMED_COUNTS = [0.5, 2.0, True, False, "0", "3", None, -1, [1]]
O14_COUNTS = ("verifiedRows", "staleRows", "unmatchedRows")


@pytest.mark.parametrize("value", MALFORMED_COUNTS)
@pytest.mark.parametrize("name", O14_COUNTS)
def test_o14_build_refuses_a_malformed_raw_count(name, value):
    summary = {**_freshness(3), name: value}
    with pytest.raises(ValueError, match=f"{name} must be a non-negative integer count"):
        collector.evaluate_measurement_freshness(summary)
    with pytest.raises(ValueError, match=f"{name} must be a non-negative integer count"):
        _evidence(freshness=summary)


@pytest.mark.parametrize("value", [0.5, 0.9, False, "0"])
def test_a_fractional_or_textual_stale_count_is_no_longer_a_pass(value):
    """These all built a MEASURED_PASS at d1f54bb8."""
    with pytest.raises(ValueError):
        _evidence(freshness={**_freshness(3), "staleRows": value})


@pytest.mark.parametrize("value", MALFORMED_COUNTS)
@pytest.mark.parametrize("name", O14_COUNTS)
@pytest.mark.parametrize(
    "summary",
    [_freshness(3), _freshness(5, stale=1, unmatched=1), _freshness(0)],
    ids=["pass", "fail", "not-observed"],
)
def test_o14_validation_refuses_a_malformed_recorded_count(summary, name, value):
    evidence = _evidence(freshness=summary)
    evidence["observations"]["O14"][name] = value
    _recomputed(evidence)
    with pytest.raises(ValueError):
        collector.validate_evidence(evidence)


def test_o14_build_refuses_a_boolean_bound():
    with pytest.raises(ValueError, match="boolean"):
        _evidence(freshness=_freshness(3, max_age=True))


@pytest.mark.parametrize("bound", [None, 600.0, "600", 0, -5])
def test_o14_an_unusable_bound_is_still_a_measured_failure(bound):
    """Historical semantics: a bound that is not a positive int was not recorded."""
    evidence = _evidence(freshness=_freshness(3, max_age=bound))
    record = evidence["observations"]["O14"]
    assert record == {
        "status": "MEASURED_FAIL",
        "reason": "the configured freshness bound was not recorded",
    }
    collector.validate_evidence(deepcopy(evidence))


@pytest.mark.parametrize(
    ("row", "status"),
    [
        ({"verified_rows": 3, "stale_rows": 0, "unmatched_rows": 0}, "MEASURED_PASS"),
        ({"verified_rows": 5, "stale_rows": 1, "unmatched_rows": 2}, "MEASURED_FAIL"),
        ({"verified_rows": 0, "stale_rows": 0, "unmatched_rows": 0}, "NOT_OBSERVED"),
    ],
)
def test_legitimate_o14_reader_output_still_builds(row, status):
    class _Result:
        def fetchone(self):
            return row

    class _Conn:
        def execute(self, statement, params=None):
            return _Result()

    summary = collector.read_measurement_freshness(_Conn(), max_age_seconds=86_400)
    assert all(type(value) is int for value in summary.values())
    evidence = _evidence(freshness=summary)
    assert evidence["observations"]["O14"]["status"] == status
    collector.validate_evidence(deepcopy(evidence))


@pytest.mark.parametrize("value", [20.5, True, "20", None, -1])
@pytest.mark.parametrize("name", ["sampled", "verified", "mismatched", "errored"])
def test_o2_build_refuses_a_malformed_raw_count(name, value):
    with pytest.raises(ValueError, match=f"{name} must be a non-negative integer count"):
        _evidence(context={**_summary(20, 20), name: value})


@pytest.mark.parametrize("value", [30.5, True, "30", None, -1])
@pytest.mark.parametrize("name", ["sampled", "matched", "mismatched", "excludedTruncated"])
def test_o6_build_refuses_a_malformed_raw_count(name, value):
    summary = {"sampled": 30, "matched": 30, "mismatched": 0, "excludedTruncated": 0}
    with pytest.raises(ValueError, match=f"{name} must be a non-negative integer count"):
        _evidence(reverse={**summary, name: value})


def test_absent_counts_still_read_as_zero():
    """Records of the not-observed branches omit counts; that stays readable."""
    assert collector.evaluate_measurement_freshness({"maxAgeSeconds": 600})["status"] == (
        "NOT_OBSERVED"
    )
    assert collector.evaluate_reverse_lookup({})["status"] == "NOT_OBSERVED"


@pytest.mark.parametrize("status", [["MEASURED_PASS"], {"s": 1}, None, 1])
@pytest.mark.parametrize("key", ["O14", "O2", "O1", "O3"])
def test_a_status_that_is_not_a_name_is_refused_cleanly(key, status):
    """An unhashable status used to reach the shared verdict as TypeError."""
    evidence = _evidence()
    evidence["observations"][key]["status"] = status
    with pytest.raises(ValueError, match="status must be a status name"):
        collector.validate_evidence(evidence)


# ------------------------------------- supplied summaries carry every count
#
# Review of 13c9069a: an absent count still read as zero when evidence was
# built, so a supplied summary missing staleRows (or mismatched, errored,
# excludedTruncated ...) could build a pass.  None means "not read"; a supplied
# summary must carry every count its reader returns, explicit zeros included.

#: Written out here rather than imported from the collector under test.
READER_COUNTS = {
    "context": ("sampled", "verified", "mismatched", "errored"),
    "reverse": ("sampled", "matched", "mismatched", "excludedTruncated"),
    "freshness": ("verifiedRows", "staleRows", "unmatchedRows"),
}
OBSERVATION_OF = {"context": "O2", "reverse": "O6", "freshness": "O14"}


def _explicit_zero(source):
    summary = {name: 0 for name in READER_COUNTS[source]}
    if source == "context":
        summary.update(sampleSeed=SEED, sampleOrder="md5(seed || bundle_id)")
    if source == "freshness":
        summary["maxAgeSeconds"] = 86_400
    return summary


def _passing(source):
    return {
        "context": {**_summary(20, 20), "sampleOrder": "md5(seed || bundle_id)"},
        "reverse": {"sampled": 30, "matched": 30, "mismatched": 0, "excludedTruncated": 0},
        "freshness": _freshness(3),
    }[source]


def test_the_build_check_names_the_readers_own_fields():
    assert collector.READER_COUNT_FIELDS == READER_COUNTS


@pytest.mark.parametrize(
    ("source", "name"),
    [(source, name) for source, names in READER_COUNTS.items() for name in names],
)
@pytest.mark.parametrize("base", ["explicit-zero", "passing"])
def test_build_refuses_a_summary_omitting_one_reader_count(source, name, base):
    summary = _explicit_zero(source) if base == "explicit-zero" else _passing(source)
    del summary[name]
    with pytest.raises(ValueError, match=f"{source} summary omits reader count fields: {name}$"):
        _evidence(**{source: summary})


@pytest.mark.parametrize("source", sorted(READER_COUNTS))
@pytest.mark.parametrize("base", ["explicit-zero", "passing", "empty"])
def test_build_refuses_a_summary_omitting_every_reader_count(source, base):
    if base == "empty":
        summary = {}
    else:
        summary = _explicit_zero(source) if base == "explicit-zero" else _passing(source)
        for name in READER_COUNTS[source]:
            del summary[name]
    expected = ", ".join(READER_COUNTS[source])
    with pytest.raises(ValueError, match=f"omits reader count fields: {expected}$"):
        _evidence(**{source: summary})


def test_build_refuses_omissions_in_several_summaries_at_once():
    with pytest.raises(ValueError, match="omits reader count fields"):
        _evidence(
            context={"sampleSeed": SEED},
            reverse={},
            freshness={"maxAgeSeconds": 600},
        )


@pytest.mark.parametrize("source", sorted(READER_COUNTS))
def test_build_refuses_a_summary_that_is_not_an_object(source):
    with pytest.raises(ValueError, match=f"{source} summary must be an object"):
        _evidence(**{source: [0, 0, 0, 0]})


@pytest.mark.parametrize("source", sorted(READER_COUNTS))
def test_explicit_zeros_are_a_read_and_none_is_not(source):
    key = OBSERVATION_OF[source]
    unread = _evidence()["observations"][key]
    zero = _evidence(**{source: _explicit_zero(source)})["observations"][key]
    assert unread["status"] == zero["status"] == "NOT_OBSERVED"
    assert unread != zero
    assert "not read" in unread["reason"] or "not walked" in unread["reason"]
    assert all(zero.get(name, 0) == 0 for name in READER_COUNTS[source])


def _run_main(monkeypatch, tmp_path, database):
    monkeypatch.setenv("INV_AUDIT_DSN", "postgresql://disposable.invalid/none")
    monkeypatch.setattr(collector, "collect_provenance_at_root", lambda executor: _provenance())
    monkeypatch.setattr(collector, "resolve_max_age", lambda explicit: 86_400)
    monkeypatch.setattr(collector, "collect_database", lambda dsn, **kwargs: database)
    out = tmp_path / "out"
    code = collector.main(["--out-dir", str(out), "--label", "omission-probe"])
    return code, out


@pytest.mark.parametrize(
    ("source", "omitted"),
    [(source, (name,)) for source, names in READER_COUNTS.items() for name in names]
    + [(source, names) for source, names in READER_COUNTS.items()],
)
def test_main_writes_nothing_for_an_omitted_count(monkeypatch, tmp_path, capsys, source, omitted):
    summary = _explicit_zero(source)
    for name in omitted:
        del summary[name]
    code, out = _run_main(monkeypatch, tmp_path, _database(**{source: summary}))
    assert code == 2
    assert "collector unavailable: ValueError" in capsys.readouterr().err
    assert not out.exists() or list(out.iterdir()) == []


@pytest.mark.parametrize("source", sorted(READER_COUNTS))
def test_main_writes_explicit_zero_evidence_that_validates(monkeypatch, tmp_path, source):
    code, out = _run_main(monkeypatch, tmp_path, _database(**{source: _explicit_zero(source)}))
    assert code == shared.EXIT_BY_VERDICT["NOT_OBSERVED"]
    written = json.loads((out / "omission-probe.json").read_text(encoding="utf-8"))
    assert (out / "omission-probe.md").exists()
    collector.validate_evidence(written)
    assert written["observations"][OBSERVATION_OF[source]]["status"] == "NOT_OBSERVED"


def test_main_writes_complete_passing_summaries(monkeypatch, tmp_path):
    database = _database(**{source: _passing(source) for source in READER_COUNTS})
    code, out = _run_main(monkeypatch, tmp_path, database)
    written = json.loads((out / "omission-probe.json").read_text(encoding="utf-8"))
    collector.validate_evidence(written)
    for source, key in OBSERVATION_OF.items():
        assert written["observations"][key]["status"] == "MEASURED_PASS"
    assert code == shared.EXIT_BY_VERDICT[written["verdict"]]


@pytest.mark.parametrize("name", V1_OMITTING)
def test_a_v1_receipt_built_from_omitted_counts_still_validates(name):
    """The v1 writer read omitted counts as zero; its receipts stay readable."""
    v1 = V1_RECEIPTS[name]
    evidence = deepcopy(v1["evidence"])
    collector.validate_evidence(evidence)
    assert evidence == v1["evidence"]


@pytest.mark.parametrize("name", V1_OMITTING)
def test_the_current_writer_refuses_what_v1_read_as_zero(name):
    v1 = V1_RECEIPTS[name]
    with pytest.raises(ValueError, match="omits reader count fields"):
        _evidence(**v1["inputs"])
    # The same reading with explicit zeros keeps the v1 label and every v1
    # field; the current below-minimum shapes additionally record the inputs.
    (source, summary), = v1["inputs"].items()
    completed = {**{field: 0 for field in READER_COUNTS[source]}, **summary}
    current = _evidence(**{source: completed})
    key = OBSERVATION_OF[source]
    record = current["observations"][key]
    historical = v1["evidence"]["observations"][key]
    assert {field: record[field] for field in historical} == historical
    assert current["verdict"] == v1["evidence"]["verdict"]
    collector.validate_evidence(deepcopy(current))


def test_the_v1_fixture_marks_exactly_the_omitting_inputs():
    assert V1_OMITTING == [
        "o14-counts-omitted",
        "o14-stale-omitted",
        "o2-counts-omitted",
        "o2-failures-omitted",
        "o6-counts-omitted",
        "o6-excluded-omitted",
    ]


# ------------------------------------------------------------ input binding
#
# Dispatch reconciliation at 4308cc50: validation checked only the shape of
# source.inputBindingSha256, so changing codeSha, snapshotSha256 or the digest
# itself on the real-PG receipt to another valid shape was accepted and written.
# The digest is now recomputed from the emitted fields when reading and before
# writing.  It is unkeyed: a coordinated edit that recomputes it is not detected.

FIXTURES = Path(__file__).parent / "fixtures"
REAL_PG = json.loads(
    (FIXTURES / "s09_s10_real_pg" / "eb469add-run-121310a6.json").read_text(encoding="utf-8")
)
WRITER_DOCUMENT = json.loads(
    (FIXTURES / "s09_s10_v1" / "receipts_writers.json").read_text(encoding="utf-8")
)
WRITER_RECEIPTS = WRITER_DOCUMENT["receipts"]
WRITER_IDS = [f"{r['writerRevision'][:8]}-{r['name']}" for r in WRITER_RECEIPTS]
SEEDLESS_WRITER = "c92f1471602db0b4a54051f228fe592583a7ece2"


def _refused_by_both(evidence, out_dir, match):
    with pytest.raises(ValueError, match=match):
        collector.validate_evidence(evidence)
    with pytest.raises(ValueError, match=match):
        collector.write_evidence(evidence, out_dir, "refused")
    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def _round_trips(evidence, out_dir):
    before = deepcopy(evidence)
    collector.validate_evidence(evidence)
    json_path, _ = collector.write_evidence(evidence, out_dir, "receipt")
    reloaded = json.loads(json_path.read_text(encoding="utf-8"))
    collector.validate_evidence(reloaded)
    assert reloaded == before == evidence


def test_the_real_pg_receipt_is_the_one_reviewed():
    assert REAL_PG["codeSha"] == "eb469add998a2119759638f158afa7437e6de1c9"
    assert REAL_PG["source"]["inputBindingSha256"] == (
        "d82e1d1183cb7d359cee4a03368464fa4c2328c1e6a64f2ef1062a80fb618994"
    )


def test_the_real_pg_receipt_round_trips(tmp_path):
    _round_trips(deepcopy(REAL_PG), tmp_path)


_REPORTED_EDITS = {
    "codeSha": lambda e: e.update(codeSha="2" * 40),
    "snapshotSha256": lambda e: e["source"]["database"].update(snapshotSha256="d" * 64),
    "inputBindingSha256": lambda e: e["source"].update(inputBindingSha256="e" * 64),
}
_OTHER_BOUND_EDITS = {
    "collectorSha256": lambda e: e["provenance"].update(collectorSha256="f" * 64),
    "databaseIdentitySha256": lambda e: e["source"]["database"].update(
        databaseIdentitySha256="0" * 64
    ),
    "sourceStartedAt": lambda e: e["source"].update(sourceStartedAt="2026-12-02T21:03:20Z"),
    "sourceFinishedAt": lambda e: e["source"].update(sourceFinishedAt="2026-12-02T21:03:23Z"),
    "maxAgeSeconds": lambda e: e["observations"]["O14"].update(maxAgeSeconds=600),
}


@pytest.mark.parametrize("field", list(_REPORTED_EDITS) + list(_OTHER_BOUND_EDITS))
def test_an_edited_bound_field_on_the_real_receipt_is_refused(field, tmp_path):
    evidence = deepcopy(REAL_PG)
    {**_REPORTED_EDITS, **_OTHER_BOUND_EDITS}[field](evidence)
    _refused_by_both(evidence, tmp_path / "out", "inputBindingSha256 does not match")


OPERATOR_SEED_WRITER = "c517a4c7249b61624b37a37bd36b8eef8460c599"
WRITER_FORMS = {
    "c92f1471602db0b4a54051f228fe592583a7ece2": "seedless",
    OPERATOR_SEED_WRITER: "operator-seed",
    "14b133f8982479120096f65169f45b645711fd27": "registered-seed",
    "5f1a2cd147cc355a68978032f0da7543938b5235": "registered-seed",
}


def _unverifiable(receipt):
    """A c517a4c7 record that omits the operator-chosen seed its digest hashed."""
    return (
        receipt["writerRevision"] == OPERATOR_SEED_WRITER
        and receipt["originalO2Seed"] not in (None, "", SEED)
        and "sampleSeed" not in receipt["evidence"]["observations"]["O2"]
    )


UNVERIFIABLE = [r for r in WRITER_RECEIPTS if _unverifiable(r)]
VERIFIABLE = [r for r in WRITER_RECEIPTS if not _unverifiable(r)]


def _ids(receipts):
    return [f"{r['writerRevision'][:8]}-{r['name']}" for r in receipts]


def test_the_writer_fixture_covers_every_v1_writer():
    revisions = [w["revision"] for w in WRITER_DOCUMENT["writers"]]
    assert revisions[0] == SEEDLESS_WRITER
    assert revisions[-1] == "4308cc5072381f324b58e46af5989e109636df28"
    assert {r["writerRevision"] for r in WRITER_RECEIPTS} == set(revisions)
    # Both historical binding forms are present: seedless, and a hashed seed the
    # failure record does not repeat.
    assert any(r["writerRevision"] == SEEDLESS_WRITER for r in WRITER_RECEIPTS)
    assert any(
        r["originalO2Seed"] == SEED and "sampleSeed" not in r["evidence"]["observations"]["O2"]
        for r in WRITER_RECEIPTS
    )
    cli = next(r for r in WRITER_RECEIPTS if r["name"] == "o2-custom-seed-cli-empty")
    assert cli["via"] == "main --o2-seed=legitimate-sample-123 (exit 3)"
    assert cli["evidence"]["observations"]["O2"]["status"] == "NOT_OBSERVED"
    assert {r["name"] for r in UNVERIFIABLE} == {
        "o2-custom-seed-empty",
        "o2-custom-seed-below-minimum",
        "o2-custom-seed-mismatch",
        "o2-custom-seed-cli-empty",
    }


def test_the_historical_seed_table_is_the_writers_sources():
    by_revision = {w["revision"]: w["writerSha256"] for w in WRITER_DOCUMENT["writers"]}
    expected = {by_revision[revision]: form for revision, form in WRITER_FORMS.items()}
    assert collector.HISTORICAL_SEED_BINDING == expected
    for receipt in WRITER_RECEIPTS:
        assert receipt["evidence"]["provenance"]["collectorSha256"] == (
            by_revision[receipt["writerRevision"]]
        )


@pytest.mark.parametrize("receipt", VERIFIABLE, ids=_ids(VERIFIABLE))
def test_every_writers_verifiable_receipt_is_verified_and_round_trips(receipt, tmp_path):
    evidence = deepcopy(receipt["evidence"])
    assert collector.validate_evidence(deepcopy(evidence)) == collector.BINDING_VERIFIED
    _round_trips(evidence, tmp_path)


@pytest.mark.parametrize("receipt", UNVERIFIABLE, ids=_ids(UNVERIFIABLE))
def test_c517_custom_seed_receipts_are_compatible_but_not_verified(receipt, tmp_path):
    evidence = deepcopy(receipt["evidence"])
    before = deepcopy(evidence)
    assert collector.validate_evidence(evidence) == collector.BINDING_UNVERIFIED_HISTORICAL_SEED
    assert evidence == before
    with pytest.raises(ValueError, match="not verified"):
        collector.write_evidence(evidence, tmp_path / "refused", "receipt")
    assert not (tmp_path / "refused").exists()
    for wrong in (SEED, "another-seed"):
        with pytest.raises(ValueError, match="inputBindingSha256 does not match"):
            collector.validate_evidence(evidence, original_o2_seed=wrong)
    with pytest.raises(ValueError, match="empty original --o2-seed"):
        collector.validate_evidence(evidence, original_o2_seed="")
    seed = receipt["originalO2Seed"]
    assert collector.validate_evidence(evidence, original_o2_seed=seed) == (
        collector.BINDING_VERIFIED
    )
    json_path, _ = collector.write_evidence(
        evidence, tmp_path / "verified", "receipt", original_o2_seed=seed
    )
    assert json.loads(json_path.read_text(encoding="utf-8")) == before


EMPTY_SEED_CLI = next(r for r in WRITER_RECEIPTS if r["name"] == "o2-empty-seed-cli")
#: c517a4c7's own O2 records that an empty --o2-seed cannot produce: its
#: evaluator returns the seed-not-recorded failure before reading any count.
UNREACHABLE_WITH_EMPTY_SEED = {
    r["name"]: r["evidence"]["observations"]["O2"]
    for r in WRITER_RECEIPTS
    if r["writerRevision"] == OPERATOR_SEED_WRITER
    and r["name"]
    in (
        "nothing-read",
        "o2-hash-mismatch",
        "o2-below-minimum",
        "o2-custom-seed-empty",
        "o2-custom-seed-mismatch",
        "all-read",
    )
}


def test_the_genuine_empty_seed_cli_receipt_is_verified(tmp_path):
    receipt = EMPTY_SEED_CLI
    assert receipt["via"] == "main --o2-seed= (exit 1)"
    assert receipt["originalO2Seed"] == ""
    evidence = deepcopy(receipt["evidence"])
    assert evidence["observations"]["O2"] == collector.evaluate_context_reproducibility({})
    assert collector.validate_evidence(deepcopy(evidence)) == collector.BINDING_VERIFIED
    assert collector.validate_evidence(deepcopy(evidence), original_o2_seed="") == (
        collector.BINDING_VERIFIED
    )
    _round_trips(deepcopy(evidence), tmp_path / "plain")
    json_path, _ = collector.write_evidence(
        deepcopy(evidence), tmp_path / "explicit", "receipt", original_o2_seed=""
    )
    assert json.loads(json_path.read_text(encoding="utf-8")) == evidence


def test_the_seed_not_recorded_record_binds_only_the_claimed_empty_seed():
    # c517a4c7's build_evidence without a seed hashed null; claiming an empty
    # original seed for it is a different input and does not match.
    seedless = next(
        r
        for r in WRITER_RECEIPTS
        if r["writerRevision"] == OPERATOR_SEED_WRITER and r["name"] == "o2-no-seed"
    )
    evidence = deepcopy(seedless["evidence"])
    assert evidence["observations"]["O2"] == collector.evaluate_context_reproducibility({})
    assert collector.validate_evidence(deepcopy(evidence)) == collector.BINDING_VERIFIED
    with pytest.raises(ValueError, match="inputBindingSha256 does not match"):
        collector.validate_evidence(evidence, original_o2_seed="")


def test_unreachable_shapes_are_all_c517_records():
    assert sorted(UNREACHABLE_WITH_EMPTY_SEED) == sorted(
        [
            "all-read",
            "nothing-read",
            "o2-below-minimum",
            "o2-custom-seed-empty",
            "o2-custom-seed-mismatch",
            "o2-hash-mismatch",
        ]
    )
    for record in UNREACHABLE_WITH_EMPTY_SEED.values():
        assert record != collector.evaluate_context_reproducibility({})


@pytest.mark.parametrize("shape", sorted(UNREACHABLE_WITH_EMPTY_SEED))
def test_an_empty_original_seed_cannot_verify_an_unreachable_record(shape, tmp_path, monkeypatch):
    """Review of e45ea9d0: the genuine --o2-seed= receipt with O2 replaced by
    another c517a4c7 record kept its digest, read as unverified, and supplying
    the empty original seed upgraded it to VERIFIED and published both files."""
    evidence = deepcopy(EMPTY_SEED_CLI["evidence"])
    evidence["observations"]["O2"] = deepcopy(UNREACHABLE_WITH_EMPTY_SEED[shape])
    _recomputed(evidence)
    omitted = "sampleSeed" not in evidence["observations"]["O2"] and shape != "nothing-read"
    if omitted:
        # Without a seed nothing is verified and nothing is published.
        assert collector.validate_evidence(deepcopy(evidence)) == (
            collector.BINDING_UNVERIFIED_HISTORICAL_SEED
        )
    else:
        with pytest.raises(ValueError, match="inputBindingSha256 does not match"):
            collector.validate_evidence(deepcopy(evidence))
    with pytest.raises(ValueError, match="empty original --o2-seed"):
        collector.validate_evidence(deepcopy(evidence), original_o2_seed="")
    with pytest.raises(ValueError, match="empty original --o2-seed"):
        collector.write_evidence(evidence, tmp_path / "out", "receipt", original_o2_seed="")
    with pytest.raises(ValueError):
        collector.write_evidence(evidence, tmp_path / "out", "receipt")
    assert not (tmp_path / "out").exists()
    monkeypatch.setenv("INV_AUDIT_DSN", "disposable-unused-dsn")
    monkeypatch.setattr(collector, "collect_provenance_at_root", lambda executor: _provenance())
    monkeypatch.setattr(collector, "collect_database", lambda dsn, **options: {})
    monkeypatch.setattr(collector, "build_evidence", lambda **kwargs: evidence)
    assert collector.main(["--label", "receipt", "--out-dir", str(tmp_path / "cli")]) == 2
    assert not (tmp_path / "cli").exists()


@pytest.mark.parametrize("receipt", UNVERIFIABLE, ids=_ids(UNVERIFIABLE))
def test_an_empty_original_seed_cannot_verify_a_custom_seed_receipt(receipt, tmp_path):
    evidence = deepcopy(receipt["evidence"])
    with pytest.raises(ValueError, match="empty original --o2-seed"):
        collector.validate_evidence(evidence, original_o2_seed="")
    with pytest.raises(ValueError, match="empty original --o2-seed"):
        collector.write_evidence(evidence, tmp_path / "out", "receipt", original_o2_seed="")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("field", list(_REPORTED_EDITS))
@pytest.mark.parametrize("receipt", WRITER_RECEIPTS, ids=WRITER_IDS)
def test_reported_edits_on_every_writers_receipt_are_refused(receipt, field, tmp_path):
    evidence = deepcopy(receipt["evidence"])
    _REPORTED_EDITS[field](evidence)
    o2 = evidence["observations"]["O2"]
    hidden_operator_seed = (
        receipt["writerRevision"] == OPERATOR_SEED_WRITER
        and "sampleSeed" not in o2
        and o2 != collector.evaluate_context_reproducibility(None)
        and o2 != collector.evaluate_context_reproducibility({})
    )
    if not hidden_operator_seed:
        _refused_by_both(evidence, tmp_path / "out", "inputBindingSha256 does not match")
        return
    # The documented limit: without the original --o2-seed nothing is verified,
    # so the edit is reported as unverified, never published, and refused once
    # the original seed is supplied.
    assert collector.validate_evidence(evidence) == collector.BINDING_UNVERIFIED_HISTORICAL_SEED
    with pytest.raises(ValueError, match="not verified"):
        collector.write_evidence(evidence, tmp_path / "out", "receipt")
    assert not (tmp_path / "out").exists()
    with pytest.raises(ValueError, match="inputBindingSha256 does not match"):
        collector.validate_evidence(evidence, original_o2_seed=receipt["originalO2Seed"])


def _seed_not_recorded(evidence):
    evidence["observations"]["O2"] = collector.evaluate_context_reproducibility({})
    return _recomputed(evidence)


SEEDED_HISTORICAL = [
    r
    for r in WRITER_RECEIPTS
    if r["writerRevision"] != SEEDLESS_WRITER
    and r["originalO2Seed"] not in (None, "")
    and r["evidence"]["observations"]["O2"] != collector.evaluate_context_reproducibility({})
]


@pytest.mark.parametrize("receipt", SEEDED_HISTORICAL, ids=_ids(SEEDED_HISTORICAL))
def test_historical_seed_cannot_be_swapped_for_a_missing_seed(receipt, tmp_path):
    evidence = _seed_not_recorded(deepcopy(receipt["evidence"]))
    _refused_by_both(evidence, tmp_path / "out", "inputBindingSha256 does not match")


def _current_failure():
    context = {"sampled": 20, "verified": 19, "mismatched": 1, "errored": 0, "sampleSeed": SEED}
    evidence = _evidence(context=context)
    assert evidence["observations"]["O2"]["status"] == "MEASURED_FAIL"
    assert collector.validate_evidence(deepcopy(evidence)) == collector.BINDING_VERIFIED
    return evidence


@pytest.mark.parametrize(
    "swap",
    [
        lambda o2: collector.evaluate_context_reproducibility({}),
        lambda o2: collector.evaluate_context_reproducibility(
            {"sampled": 20, "verified": 19, "mismatched": 1, "errored": 0, "sampleSeed": ""}
        ),
        lambda o2: {
            **{k: v for k, v in o2.items() if k != "sampleSeed"},
        },
    ],
    ids=["missing-seed-record", "empty-seed-record", "seed-dropped"],
)
def test_current_writer_binds_only_the_emitted_seed(swap, tmp_path, monkeypatch):
    """Review of 546392b2: the stale registered-seed digest was accepted after
    O2 was replaced by its missing-seed failure, then written and published."""
    evidence = _current_failure()
    evidence["observations"]["O2"] = swap(evidence["observations"]["O2"])
    _recomputed(evidence)
    with pytest.raises(ValueError):
        collector.validate_evidence(evidence)
    with pytest.raises(ValueError):
        collector.write_evidence(evidence, tmp_path / "out", "receipt")
    assert not (tmp_path / "out").exists()
    monkeypatch.setenv("INV_AUDIT_DSN", "disposable-unused-dsn")
    monkeypatch.setattr(collector, "collect_provenance_at_root", lambda executor: _provenance())
    monkeypatch.setattr(collector, "collect_database", lambda dsn, **options: {})
    monkeypatch.setattr(collector, "build_evidence", lambda **kwargs: evidence)
    code = collector.main(["--label", "receipt", "--out-dir", str(tmp_path / "cli")])
    assert code == 2
    assert not (tmp_path / "cli").exists()


def test_current_writer_missing_seed_failure_is_verified(tmp_path):
    evidence = _evidence(
        context={"sampled": 20, "verified": 19, "mismatched": 1, "errored": 0, "sampleSeed": ""}
    )
    assert "sampleSeed" not in evidence["observations"]["O2"]
    assert collector.validate_evidence(deepcopy(evidence)) == collector.BINDING_VERIFIED
    _round_trips(evidence, tmp_path)


def test_current_writer_has_no_historical_seed_form():
    assert collector.collector_sha256(collector.__file__) not in collector.HISTORICAL_SEED_BINDING
    evidence = _current_failure()
    evidence["source"]["inputBindingSha256"] = shared.input_binding_sha256(
        {
            "codeSha": evidence["codeSha"],
            "collectorSha256": evidence["provenance"]["collectorSha256"],
            "databaseIdentitySha256": evidence["source"]["database"]["databaseIdentitySha256"],
            "snapshotSha256": evidence["source"]["database"]["snapshotSha256"],
            "sourceStartedAt": evidence["source"]["sourceStartedAt"],
            "sourceFinishedAt": evidence["source"]["sourceFinishedAt"],
            "maxAgeSeconds": evidence["observations"]["O14"].get("maxAgeSeconds"),
            "o2SampleSeed": "another-seed",
        }
    )
    with pytest.raises(ValueError, match="inputBindingSha256 does not match"):
        collector.validate_evidence(evidence, original_o2_seed="another-seed")


def _seedless(evidence):
    source = evidence["source"]
    return shared.input_binding_sha256(
        {
            "codeSha": evidence["codeSha"],
            "collectorSha256": evidence["provenance"]["collectorSha256"],
            "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
            "snapshotSha256": source["database"]["snapshotSha256"],
            "sourceStartedAt": source["sourceStartedAt"],
            "sourceFinishedAt": source["sourceFinishedAt"],
            "maxAgeSeconds": evidence["observations"]["O14"].get("maxAgeSeconds"),
        }
    )


def test_the_seedless_binding_is_accepted_only_from_its_writer(tmp_path):
    seedless = next(r for r in WRITER_RECEIPTS if r["writerRevision"] == SEEDLESS_WRITER)
    evidence = deepcopy(seedless["evidence"])
    form = collector.HISTORICAL_SEED_BINDING[evidence["provenance"]["collectorSha256"]]
    assert form == "seedless"
    assert evidence["source"]["inputBindingSha256"] == _seedless(evidence)
    later = deepcopy(REAL_PG)
    later["source"]["inputBindingSha256"] = _seedless(later)
    _refused_by_both(later, tmp_path / "out", "inputBindingSha256 does not match")


@pytest.mark.parametrize("seed", ["", 5, ["x"]])
def test_an_unrecorded_seed_still_builds_its_failure(seed, tmp_path):
    """The writer binds the seed as the record reports it: not recorded -> null."""
    evidence = _evidence(
        context={"sampled": 20, "verified": 20, "mismatched": 0, "errored": 0, "sampleSeed": seed}
    )
    assert evidence["observations"]["O2"]["status"] == "MEASURED_FAIL"
    assert "sampleSeed" not in evidence["observations"]["O2"]
    _round_trips(evidence, tmp_path)


def test_reader_produced_bindings_are_unchanged_by_binding_the_record():
    # Raw summary values and recorded values coincide for every reader output,
    # so the digest of a reader-shaped build is what the raw form produced.
    for receipt in WRITER_RECEIPTS:
        if receipt["writerRevision"] != "4308cc5072381f324b58e46af5989e109636df28":
            continue
        rebuilt = collector.build_evidence(
            database=_database(**receipt["inputs"]),
            provenance={**_provenance(), "commit_sha": receipt["evidence"]["codeSha"]},
            source_env="INV_AUDIT_DSN",
        )
        raw = deepcopy(rebuilt["source"])
        context = receipt["inputs"].get("context")
        freshness = receipt["inputs"].get("freshness")
        binding = {
            "codeSha": rebuilt["codeSha"],
            "collectorSha256": rebuilt["provenance"]["collectorSha256"],
            "databaseIdentitySha256": raw["database"]["databaseIdentitySha256"],
            "snapshotSha256": raw["database"]["snapshotSha256"],
            "sourceStartedAt": raw["sourceStartedAt"],
            "sourceFinishedAt": raw["sourceFinishedAt"],
            "maxAgeSeconds": (freshness or {}).get("maxAgeSeconds"),
            "o2SampleSeed": (context or {}).get("sampleSeed"),
        }
        assert raw["inputBindingSha256"] == shared.input_binding_sha256(binding), receipt["name"]


@pytest.mark.parametrize(
    "excluded",
    [
        ["O6-http", "O11-prime-fail-closed-reader"],
        "O6-http",
        None,
        {"O6-http": ["NOT_OBSERVED"], "O11-prime-fail-closed-reader": {"status": "NOT_OBSERVED"}},
        {"O6-http": {"status": "NOT_OBSERVED"}, "O11-prime-fail-closed-reader": "NOT_OBSERVED"},
    ],
    ids=["list", "string", "null", "entry-list", "entry-string"],
)
def test_malformed_excluded_boundaries_are_a_validation_error(excluded, tmp_path):
    evidence = deepcopy(REAL_PG)
    evidence["excludedBoundaries"] = excluded
    _refused_by_both(evidence, tmp_path / "out", "excludedBoundaries|explicitly excluded")


def test_the_cli_publishes_through_the_validating_writer():
    import inspect

    source = inspect.getsource(collector.main)
    assert "write_evidence(evidence, args.out_dir, label)" in source
    assert "write_evidence_pair" not in source
