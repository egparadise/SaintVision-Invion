"""S03-DB AC-03 acceptance evidence runner: PG-free unit tests plus one real-PG run."""

from __future__ import annotations

import ast
import json
import subprocess
import os
import re
from pathlib import Path

import pytest

from tools import collect_s03_acceptance_evidence as tool

REPO_ROOT = Path(__file__).resolve().parents[1]


def _junit(cases: dict[str, str]) -> bytes:
    body = []
    for case_id, outcome in cases.items():
        classname, name = case_id.split("::")
        inner = {"failed": '<failure message="postgresql://u:secret-pw@h/db">x</failure>',
                 "error": "<error>e</error>", "skipped": '<skipped message="s"/>'}.get(outcome, "")
        body.append(f'<testcase classname="{classname}" name="{name}" time="0.1">{inner}</testcase>')
    return (f'<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="{len(cases)}">'
            f'{"".join(body)}</testsuite></testsuites>').encode()


def _all_cases() -> dict[str, str]:
    return {case: "passed" for spec in tool.AC03_CLAUSES.values() for case in spec["cases"]}


# --------------------------------------------------------------------------
# Reuse contract
# --------------------------------------------------------------------------


def test_every_mapped_case_exists_in_its_file_and_is_unique():
    mapped = [case for spec in tool.AC03_CLAUSES.values() for case in spec["cases"]]
    assert len(mapped) == len(set(mapped))
    missing = []
    for case in mapped:
        module, name = case.split("::")
        path = REPO_ROOT / (module.replace(".", "/") + ".py")
        defined = {n.name for n in ast.parse(path.read_text(encoding="utf-8-sig")).body
                   if isinstance(n, ast.FunctionDef)}
        if name not in defined:
            missing.append(case)
    assert not missing, missing
    assert len(mapped) == 27


def test_every_mapped_module_is_covered_by_a_pg_only_suite_and_containment_is_docker_lane_only():
    modules = {case.split("::")[0].replace(".", "/") + ".py"
               for spec in tool.AC03_CLAUSES.values() for case in spec["cases"]}
    covered = {path for spec in tool.SUITES for path in spec["paths"]}
    assert modules <= covered, modules - covered
    assert "tests/integration/test_containment.py" not in covered
    assert tool.DOCKER_LANE_SUITE["paths"] == [
        "tests/integration/test_containment.py::test_running_kill_preempts_network_call_and_releases_only_after_real_stop"
    ]
    assert tool.DOCKER_LANE_SUITE["docker"] is True
    assert not any("test_containment" in case for spec in tool.AC03_CLAUSES.values() for case in spec["cases"])


def test_docker_lane_defaults_to_not_run_and_keeps_partial_verdict():
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()],
                                   lanes=_lanes(verdict="PASS", db=True, container=True))
    assert evidence["dockerLane"]["status"] == "not_run" and evidence["dockerLane"]["value"] is None
    assert evidence["verdict"] == "PASS_MEASURED_PARTIAL"
    result = {**_suite(), "outcomes": {tool.DOCKER_LANE_NOT_RUN["case"]: "passed"},
              "counts": {"passed": 1, "failed": 0, "error": 0, "skipped": 0}}
    measured = {**tool.DOCKER_LANE_NOT_RUN, "status": "complete", "suite_result": result}
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()],
                                   lanes=_lanes(verdict="PASS", db=True, container=True), docker_lane=measured)
    assert evidence["verdict"] == "PASS"
    assert "outcomes" not in evidence["dockerLane"]["suite_result"]


def test_unmapped_failure_in_any_suite_fails_closed():
    """Revival: 27 mapped pass + one unmapped failed case in a suite → FAIL, never PARTIAL/PASS."""
    outcomes = {**_all_cases(), "tests.test_execution::test_retry_budget_is_enforced": "failed"}
    suite = _suite(status="failed", outcomes=outcomes, exit_code=1)
    suite["counts"] = {"passed": 27, "failed": 1, "error": 0, "skipped": 0}
    evidence = tool.build_evidence(provenance=_prov(), suites=[suite],
                                   lanes=_lanes(verdict="PASS", db=True, container=True,
                                                violations={"C1": 0, "C2": 0, "C3": 0, "C4": 0}))
    assert {c["status"] for c in evidence["clauses"].values()} == {"pass"}
    assert evidence["verdict"] == "FAIL"


from saintvision.ids import PREFIXES as _CORE_PREFIXES

_KERNEL_PREFIXES = ["apr", "chk", "dtl", "evd", "lse", "mdl", "mdv", "nod", "node", "plan", "pool", "prj",
                    "rep", "res", "run", "stc", "user", "usr", "wkl", "wld", "wsp"]


@pytest.mark.parametrize("sample", [
    "inv_s03_" + "a" * 32, "inv_rls_" + "b" * 32, "inv_backend_test_" + "c" * 32,
    "ff5d8e54-3ac6-4fbb-924e-a7f2f88bbf53", "192.168.45.74:18443",
    *[f"{prefix}_01HZZZZZZZZZZZZZZZZZZZZZZZ" for prefix in sorted(set(_CORE_PREFIXES.values()) | set(_KERNEL_PREFIXES))],
])
def test_sanitizer_replaces_each_identifier_class_and_negative_guard_refuses(sample, tmp_path):
    assert sample not in tool.redact_text(f"x {sample} y")
    with pytest.raises(ValueError, match="unredacted"):
        tool.assert_redacted(f"x {sample} y")
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()], lanes=_lanes(), note=f"raw {sample}")
    with pytest.raises(ValueError, match="unredacted"):
        tool.write_evidence(evidence, tmp_path, "raw")


def test_lane_artifacts_are_rewritten_in_place_with_placeholders(tmp_path):
    raw = {"db": {"name": "inv_s03_" + "d" * 32, "runs": [{"run_id": "run_01HZZZZZZZZZZZZZZZZZZZZZZZ",
           "tenant_id": "ff5d8e54-3ac6-4fbb-924e-a7f2f88bbf53"}]},
           "container": {"probes": [{"stdout_head": "probe-stdout\n", "sqlState": "55P03"}]}, "git_sha": "1e8baf04"}
    (tmp_path / "l.json").write_text(json.dumps(raw), encoding="utf-8")
    (tmp_path / "l.md").write_text("db inv_s03_" + "d" * 32 + " run run_01HZZZZZZZZZZZZZZZZZZZZZZZ at 10.0.0.1:5432\n",
                                   encoding="utf-8")
    summary = tool.redact_lane_artifacts(tmp_path, "l")
    assert summary["redacted"] is True and summary["rawJsonSha256"] != summary["jsonSha256"]
    redacted = json.loads((tmp_path / "l.json").read_text(encoding="utf-8"))
    assert redacted["db"]["name"] == "inv_disposable_<redacted>"
    assert redacted["db"]["runs"][0] == {"run_id": "<id:redacted>", "tenant_id": "<uuid:redacted>"}
    assert redacted["container"]["probes"][0] == {"stdout_head": "probe-stdout\n", "sqlState": "55P03"}
    assert redacted["git_sha"] == "1e8baf04"
    for name in ("l.json", "l.md"):
        tool.assert_redacted((tmp_path / name).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# JUnit and clause rules
# --------------------------------------------------------------------------


def test_parse_junit_keeps_worst_outcome_per_parametrized_case_and_no_failure_text():
    raw = _junit({"tests.x::test_a[1]": "passed"}).replace(b"</testsuite>",
        b'<testcase classname="tests.x" name="test_a[2]"><failure message="postgresql://u:secret-pw@h/db">x</failure></testcase></testsuite>')
    parsed = tool.parse_junit(raw)
    assert parsed["outcomes"] == {"tests.x::test_a": "failed"}
    assert parsed["counts"] == {"passed": 1, "failed": 1, "error": 0, "skipped": 0}
    assert "secret-pw" not in json.dumps(parsed)


@pytest.mark.parametrize("mutate, expected", [
    ({}, "pass"),
    ({"tests.test_execution::test_the_database_refuses_a_success_without_evidence": "failed"}, "fail"),
    ({"tests.test_execution::test_the_database_refuses_a_success_without_evidence": "skipped"}, "not_run"),
    ({"tests.test_execution::test_the_database_refuses_a_success_without_evidence": None}, "not_run"),
])
def test_clause_pass_requires_every_case_passed(mutate, expected):
    cases = _all_cases()
    for case, outcome in mutate.items():
        cases.pop(case) if outcome is None else cases.__setitem__(case, outcome)
    outcomes = tool.parse_junit(_junit(cases))["outcomes"]
    zeros = {"C1": 0, "C2": 0, "C3": 0, "C4": 0}  # a measured lane states every rule explicitly
    clause = tool.evaluate_clauses(outcomes, zeros, db_measured=True)["evidence-id-and-output-hash-enforced"]
    assert clause["status"] == expected


def test_db_lane_violation_fails_the_owning_clause_only():
    outcomes = tool.parse_junit(_junit(_all_cases()))["outcomes"]
    clauses = tool.evaluate_clauses(outcomes, {"C1": 0, "C2": 1, "C3": 0, "C4": 0}, db_measured=True)
    assert clauses["evidence-id-and-output-hash-enforced"]["status"] == "fail"
    assert clauses["evidence-id-and-output-hash-enforced"]["dbLaneRules"] == {"C2": 1, "C3": 0}
    assert clauses["resources-reclaimed-after-exit"]["status"] == "pass"
    assert clauses["allowed-execution-succeeds"]["status"] == "pass"


# --------------------------------------------------------------------------
# Verdicts
# --------------------------------------------------------------------------


def _suite(status="complete", outcomes=None, exit_code=0):
    return {"id": "all", "paths": ["x"], "select": None, "postgres": True, "exitCode": exit_code,
            "elapsedSeconds": 1.0, "junitSha256": "0" * 64,
            "counts": {"passed": 28, "failed": 0, "error": 0, "skipped": 0},
            "outcomes": tool.parse_junit(_junit(outcomes or _all_cases()))["outcomes"], "status": status}


def _lanes(verdict="UNMEASURED", db=False, container=False, violations=None, status="complete"):
    if violations is None:  # a measured lane states every judged rule explicitly; {} stays {} when passed
        violations = {"C1": 0, "C2": 0, "C3": 0, "C4": 0} if db else {}
    return {"status": status, "verdict": verdict, "exitCode": {"PASS": 0, "VIOLATIONS": 1, "UNAVAILABLE": 2,
            "UNMEASURED": 3}[verdict], "ledgerSource": "empty-disposable-database", "evidenceJson": "l.json",
            "db": {"measured": db, "runs": 0, "leases": 0}, "container": {"measured": container, "probes": 0,
            "reason": None if container else "docker unavailable"}, "violationsByRule": violations}


def _prov():
    return {"commit_sha": "a" * 40, "branch": "b", "integration_ref": "o", "integration_sha": "a" * 40,
            "integration_check_mode": "local", "working_tree_clean_status": True, "content_clean_diff": True,
            "modified_paths": [], "interpreter": "py", "runtime_python": "3.14", "timestamp_kst": "t",
            "executor": "Claude", "os_platform": "win"}


@pytest.mark.parametrize("suite_kwargs, lanes_kwargs, expected", [
    ({}, {}, "PASS_MEASURED_PARTIAL"),
    ({}, {"verdict": "PASS", "db": True, "container": True}, "PASS_MEASURED_PARTIAL"),  # docker lane not run
    ({}, {"verdict": "PASS", "db": True, "container": False}, "PASS_MEASURED_PARTIAL"),
    ({"outcomes": {**_all_cases(), "tests.test_run_state::test_the_happy_path_is_walkable": "failed"}}, {}, "FAIL"),
    ({}, {"verdict": "VIOLATIONS", "db": True, "violations": {"C1": 2}}, "FAIL"),
    ({"outcomes": {**_all_cases(), "tests.test_run_state::test_the_happy_path_is_walkable": "skipped"}}, {}, "NOT_RUN"),
    ({"status": "unavailable"}, {}, "UNAVAILABLE"),
    ({}, {"verdict": "UNAVAILABLE", "status": "unavailable"}, "UNAVAILABLE"),
])
def test_overall_verdict_never_promotes_unmeasured_lanes(suite_kwargs, lanes_kwargs, expected):
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite(**suite_kwargs)], lanes=_lanes(**lanes_kwargs))
    assert evidence["verdict"] == expected
    assert evidence["acceptanceClaim"] is False
    assert tool.EXIT_BY_VERDICT[expected] in (0, 1, 2, 3)


def test_bundle_lists_waits_without_values_and_hides_outcomes():
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()], lanes=_lanes())
    assert all(item["value"] is None for item in evidence["physicalWaits"])
    assert evidence["linuxDockerOnly"]["status"] == "not_run_here"
    assert "outcomes" not in evidence["suites"][0]
    assert evidence["provenance"]["runnerSha256"]
    text = tool.render_markdown(evidence)
    assert "PASS_MEASURED_PARTIAL" in text and "not_run_here" in text


# --------------------------------------------------------------------------
# Redaction, stale outputs, stubbed end-to-end
# --------------------------------------------------------------------------


def test_secret_guard_and_write_refusal(monkeypatch, tmp_path):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:top-secret@127.0.0.1:55432/postgres")
    with pytest.raises(ValueError):
        tool.assert_no_secrets("x top-secret y")
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()], lanes=_lanes(), note="top-secret")
    with pytest.raises(ValueError):
        tool.write_evidence(evidence, tmp_path, "x")
    assert not (tmp_path / "x.json").exists()


def test_existing_outputs_are_refused_never_deleted_and_missing_dsn_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _prov())
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    (tmp_path / "s-lanes.md").write_text("prior", encoding="utf-8")  # a lone sibling artifact blocks the label
    assert tool.main(["--out-dir", str(tmp_path), "--label", "s", "--junit-dir", str(tmp_path / "j")]) == 2
    assert (tmp_path / "s-lanes.md").read_text(encoding="utf-8") == "prior" and not (tmp_path / "s.json").exists()
    monkeypatch.delenv("INV_TEST_ADMIN_DSN", raising=False)
    assert tool.main(["--out-dir", str(tmp_path), "--label", "n", "--junit-dir", str(tmp_path / "j")]) == 2


def test_dirty_tree_is_refused_by_default_and_recorded_when_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance",
                        lambda executor=None: {**_prov(), "working_tree_clean_status": False})
    monkeypatch.setattr(tool, "run_suite", lambda spec, junit_dir, python=None: {**_suite(), "id": spec["id"]})
    monkeypatch.setattr(tool, "run_lanes", lambda out_dir, label, dsn, container_image, note: _lanes())
    assert tool.main(["--out-dir", str(tmp_path), "--label", "d", "--junit-dir", str(tmp_path / "j")]) == 2
    assert not (tmp_path / "d.json").exists()
    assert tool.main(["--out-dir", str(tmp_path), "--label", "d", "--junit-dir", str(tmp_path / "j"),
                      "--allow-dirty-tree"]) == 0
    payload = json.loads((tmp_path / "d.json").read_text(encoding="utf-8"))
    assert payload["provenance"]["dirtyTreeAllowed"] is True
    assert payload["provenance"]["working_tree_clean_status"] is False


def test_default_label_carries_sha_and_utc_timestamp(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _prov())
    monkeypatch.setattr(tool, "run_suite", lambda spec, junit_dir, python=None: {**_suite(), "id": spec["id"]})
    monkeypatch.setattr(tool, "run_lanes", lambda out_dir, label, dsn, container_image, note: _lanes())
    assert tool.main(["--out-dir", str(tmp_path), "--junit-dir", str(tmp_path / "j")]) == 0
    names = [p.name for p in tmp_path.glob("s03-acceptance-*.json")]
    assert len(names) == 1 and re.fullmatch(r"s03-acceptance-a{12}-\d{8}T\d{6}Z\.json", names[0]), names


@pytest.mark.parametrize("suites, lanes_kwargs", [
    ([_suite(outcomes={**_all_cases(), "tests.test_run_state::test_the_happy_path_is_walkable": "failed"}, exit_code=1)],
     {"verdict": "UNAVAILABLE", "status": "unavailable"}),
    ([_suite(status="unavailable"), _suite(exit_code=1)], {}),
    ([_suite(status="unavailable")], {"verdict": "VIOLATIONS", "db": True, "violations": {"C1": 1}}),
])
def test_failure_outranks_unavailable(suites, lanes_kwargs):
    assert tool.build_evidence(provenance=_prov(), suites=suites, lanes=_lanes(**lanes_kwargs))["verdict"] == "FAIL"


def test_provenance_is_computed_from_the_repo_root(tmp_path, monkeypatch):
    seen = {}

    def fake_collect(executor=None):
        seen["cwd"] = Path(os.getcwd()).resolve()
        return _prov()
    monkeypatch.setattr(tool, "collect_provenance", fake_collect)
    monkeypatch.chdir(tmp_path)
    tool.collect_provenance_at_repo_root("Claude")
    assert seen["cwd"] == tool.REPO_ROOT.resolve()
    assert Path(os.getcwd()).resolve() == tmp_path.resolve()


def test_main_bundles_stubbed_suites_and_lanes(tmp_path, monkeypatch):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:stub-pw@127.0.0.1:1/postgres")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _prov())
    monkeypatch.setattr(tool, "run_suite", lambda spec, junit_dir, python=None: {**_suite(), "id": spec["id"]})
    monkeypatch.setattr(tool, "run_lanes", lambda out_dir, label, dsn, container_image, note: _lanes())
    code = tool.main(["--out-dir", str(tmp_path), "--label", "b", "--junit-dir", str(tmp_path / "j")])
    assert code == 0
    payload = json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))
    assert payload["verdict"] == "PASS_MEASURED_PARTIAL"
    assert {k: v["status"] for k, v in payload["clauses"].items()} == {
        "allowed-execution-succeeds": "pass", "forbidden-path-or-command-blocked": "pass",
        "resources-reclaimed-after-exit": "not_run", "evidence-id-and-output-hash-enforced": "not_run"}
    assert payload["passScope"]["passed"] == ["allowed-execution-succeeds", "forbidden-path-or-command-blocked"]
    assert payload["passScope"]["notRunUnmeasuredLane"] == ["resources-reclaimed-after-exit", "evidence-id-and-output-hash-enforced"]
    assert payload["clauses"]["resources-reclaimed-after-exit"]["dbLaneRules"] == {"C1": None, "C4": None}
    assert "pass scope" in (tmp_path / "b.md").read_text(encoding="utf-8")
    assert [s["id"] for s in payload["suites"]] == [s["id"] for s in tool.SUITES]
    text = (tmp_path / "b.json").read_text(encoding="utf-8") + (tmp_path / "b.md").read_text(encoding="utf-8")
    assert "stub-pw" not in text


@pytest.mark.parametrize(("target", "extra", "expected"), [
    ("passed", False, "PASS"),
    ("parameter-only", False, "UNAVAILABLE"),
    (None, True, "UNAVAILABLE"),
    ("skipped", True, "UNAVAILABLE"),
    ("passed", True, "UNAVAILABLE"),
    ("failed", True, "FAIL"),
])
def test_cli_binds_docker_lane_to_requested_case(tmp_path, monkeypatch, target, extra, expected):
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://localhost/stub")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _prov())
    monkeypatch.setattr(tool, "run_lanes", lambda *args, **kwargs: _lanes(verdict="PASS", db=True, container=True))
    original = tool.run_suite

    def pytest_process(command, **kwargs):
        junit = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml="))
        cases = {tool.DOCKER_LANE_NOT_RUN["case"]: target} if target else {}
        if target == "parameter-only":
            cases = {tool.DOCKER_LANE_NOT_RUN["case"] + "[variant]": "passed"}
        if extra:
            cases[tool.DOCKER_LANE_NOT_RUN["case"] + "_other"] = "passed"
        Path(junit).write_bytes(_junit(cases))
        return subprocess.CompletedProcess(command, int(target == "failed"))

    monkeypatch.setattr(tool.subprocess, "run", pytest_process)
    monkeypatch.setattr(tool, "run_suite", lambda spec, path: original(spec, path) if spec.get("docker") else _suite())
    code = tool.main(["--docker-lane", "--out-dir", str(tmp_path), "--label", "review",
                      "--junit-dir", str(tmp_path / "junit")])
    report = json.loads((tmp_path / "review.json").read_text(encoding="utf-8"))
    assert report["verdict"] == expected
    assert code == tool.EXIT_BY_VERDICT[expected]
    assert (report["dockerLane"]["status"] == "complete") == (expected == "PASS")


@pytest.mark.parametrize(("case_name", "pytest_exit", "status", "verdict"), [
    ("test_renamed", 4, "failed", "FAIL"),
    (tool.DOCKER_LANE_TEST, 0, "not_run", "PASS_MEASURED_PARTIAL"),
])
def test_cli_distinguishes_missing_docker_node_from_collected_skip(
        tmp_path, monkeypatch, case_name, pytest_exit, status, verdict):
    # Use real pytest selection and JUnit output with just the containment module substituted.
    module = tmp_path / "tests/integration/test_containment.py"
    module.parent.mkdir(parents=True)
    module.write_text(f'import pytest\ndef {case_name}():\n    pytest.skip("Docker unavailable")\n',
                      encoding="utf-8")
    monkeypatch.setattr(tool, "REPO_ROOT", tmp_path)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://localhost/stub")
    monkeypatch.setattr(tool, "collect_provenance", lambda executor=None: _prov())
    monkeypatch.setattr(tool, "run_lanes", lambda *args, **kwargs: _lanes(verdict="PASS", db=True, container=True))
    run_suite = tool.run_suite
    monkeypatch.setattr(tool, "run_suite", lambda spec, path: run_suite(spec, path) if spec.get("docker") else _suite())

    code = tool.main(["--docker-lane", "--out-dir", str(tmp_path), "--label", "review",
                      "--junit-dir", str(tmp_path / "junit")])
    report = json.loads((tmp_path / "review.json").read_text(encoding="utf-8"))
    lane = report["dockerLane"]
    assert lane["suite_result"]["exitCode"] == pytest_exit
    assert lane["suite_result"]["counts"] == {"passed": 0, "failed": 0, "error": 0, "skipped": int(pytest_exit == 0)}
    assert lane["status"] == status
    assert report["verdict"] == verdict
    assert code == tool.EXIT_BY_VERDICT[verdict]


# --------------------------------------------------------------------------
# Real PostgreSQL: one full runner invocation
# --------------------------------------------------------------------------


@pytest.mark.postgres
def test_real_pg_runner_bundle(tmp_path):
    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        if os.environ.get("CI"):
            pytest.fail("CI requires INV_TEST_ADMIN_DSN; DB tests must not be skipped")
        pytest.skip("Set INV_TEST_ADMIN_DSN to a disposable PostgreSQL 16+ test server")
    code = tool.main(["--out-dir", str(tmp_path), "--label", "real", "--junit-dir", str(tmp_path / "j")])
    payload = json.loads((tmp_path / "real.json").read_text(encoding="utf-8"))
    assert code == tool.EXIT_BY_VERDICT[payload["verdict"]]
    assert payload["acceptanceClaim"] is False
    assert payload["lanes"]["status"] == "complete"
    assert payload["lanes"]["db"] == {"measured": False, "runs": 0, "leases": 0,
                                     "ruleObservations": dict.fromkeys(tool.LANE_RULES, 0)}
    assert payload["lanes"]["violationsByRule"] == {}
    for name, clause in tool.AC03_CLAUSES.items():
        if clause.get("lane_rules"):
            assert payload["clauses"][name]["status"] == "not_run"
            assert all(n is None for n in payload["clauses"][name]["dbLaneRules"].values())
    assert admin not in (tmp_path / "real.json").read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Codex #121 residual: unobserved violations are unknown, never 0
# --------------------------------------------------------------------------


def test_unmeasured_db_lane_never_passes_lane_dependent_clauses():
    """Revival: db.measured=false + violationsByRule={} must not yield pass or numeric zeros."""
    outcomes = tool.parse_junit(_junit(_all_cases()))["outcomes"]
    clauses = tool.evaluate_clauses(outcomes, {}, db_measured=False)
    for key in ("resources-reclaimed-after-exit", "evidence-id-and-output-hash-enforced"):
        assert clauses[key]["status"] == "not_run"
        assert clauses[key]["notRunReason"] == "db-lane-unmeasured"
        assert all(v is None for v in clauses[key]["dbLaneRules"].values())
        assert 0 not in clauses[key]["dbLaneRules"].values()
    assert clauses["allowed-execution-succeeds"]["status"] == "pass"
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()], lanes=_lanes(db=False))
    assert evidence["verdict"] == "PASS_MEASURED_PARTIAL"
    assert evidence["passScope"]["notRunUnmeasuredLane"] == [
        "resources-reclaimed-after-exit", "evidence-id-and-output-hash-enforced"]
    assert "not_run" in tool.render_markdown(evidence)


def test_measured_db_lane_with_explicit_zero_violations_passes_lane_clauses():
    """Only a measured DB lane with explicit C1..C4 = 0 may pass the lane-dependent clauses."""
    outcomes = tool.parse_junit(_junit(_all_cases()))["outcomes"]
    clauses = tool.evaluate_clauses(outcomes, {"C1": 0, "C2": 0, "C3": 0, "C4": 0}, db_measured=True)
    assert {c["status"] for c in clauses.values()} == {"pass"}
    assert clauses["evidence-id-and-output-hash-enforced"]["dbLaneRules"] == {"C2": 0, "C3": 0}
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()],
                                   lanes=_lanes(verdict="PASS", db=True, container=True,
                                                violations={"C1": 0, "C2": 0, "C3": 0, "C4": 0}))
    assert evidence["passScope"]["passed"] == list(tool.AC03_CLAUSES)
    assert evidence["verdict"] == "PASS_MEASURED_PARTIAL"  # docker lane still not_run


def test_measured_lane_with_empty_rule_map_is_invalid_evidence_not_pass():
    """Codex #121: db_measured=True + {} (or a missing key) must never be treated as zero."""
    outcomes = tool.parse_junit(_junit(_all_cases()))["outcomes"]
    for violations in ({}, {"C1": 0, "C2": 0, "C3": 0}, {"C1": 0, "C2": 0, "C3": 0, "C4": None},
                       {"C1": 0, "C2": 0, "C3": 0, "C4": True}):
        clauses = tool.evaluate_clauses(outcomes, violations, db_measured=True)
        for key in ("resources-reclaimed-after-exit", "evidence-id-and-output-hash-enforced"):
            if any(rule not in violations or not isinstance(violations.get(rule), int)
                   or isinstance(violations.get(rule), bool) for rule in tool.AC03_CLAUSES[key]["lane_rules"]):
                assert clauses[key]["status"] == "not_run", (violations, key)
                assert clauses[key]["notRunReason"] == "lane-rule-missing-invalid-evidence"
                assert 0 not in [v for r, v in clauses[key]["dbLaneRules"].items() if r in clauses[key]["laneRulesMissing"]]
    evidence = tool.build_evidence(provenance=_prov(), suites=[_suite()],
                                   lanes=_lanes(verdict="PASS", db=True, container=True, violations={}))
    assert evidence["verdict"] == "NOT_RUN"
    assert evidence["passScope"]["notRunOther"] == ["resources-reclaimed-after-exit", "evidence-id-and-output-hash-enforced"]


def test_reported_violation_dominates_a_missing_sibling_rule():
    outcomes = tool.parse_junit(_junit(_all_cases()))["outcomes"]
    clauses = tool.evaluate_clauses(outcomes, {"C2": 1}, db_measured=True)
    assert clauses["evidence-id-and-output-hash-enforced"]["status"] == "fail"
    assert clauses["resources-reclaimed-after-exit"]["status"] == "not_run"


def test_reported_violation_survives_unmeasured_run_population():
    clauses = tool.evaluate_clauses({}, {"C4": 1}, db_measured=False)
    reclaim = clauses["resources-reclaimed-after-exit"]
    assert reclaim["status"] == "fail"
    assert reclaim["dbLaneRules"] == {"C1": None, "C4": 1}


def test_run_lanes_serializes_every_judged_rule_explicitly(tmp_path, monkeypatch):
    from tools import collect_container_evidence as cce
    payload = {"db": {"measured": True, "counts": {"runs": 2, "leases": 3},
                      "ruleObservations": {"C1": 1, "C2": 0, "C3": 1, "C4": 3}}, "container": {"measured": False,
               "probes": [], "reason": "no docker"}, "violations": [{"rule": "C4", "run": "run_01HZZZZZZZZZZZZZZZZZZZZZZZ"}],
               "provenance": {"collector_sha256": "x"}}
    def fake_main(argv):
        out = Path(argv[argv.index("--out-dir") + 1]); label = argv[argv.index("--label") + 1]
        (out / f"{label}.json").write_text(json.dumps(payload), encoding="utf-8")
        (out / f"{label}.md").write_text("md", encoding="utf-8")
        return 1
    monkeypatch.setattr(cce, "main", fake_main)
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    summary = tool.run_lanes(tmp_path, "lanes", dsn=None, container_image=None, note=None)
    assert summary["violationsByRule"] == {"C1": 0, "C3": 0, "C4": 1}
    assert summary["verdict"] == "VIOLATIONS" and summary["db"]["measured"] is True


def test_zero_applicable_rows_leave_only_the_affected_clause_unmeasured():
    outcomes = {case: "passed" for spec in tool.AC03_CLAUSES.values() for case in spec["cases"]}
    observations = {"C1": 1, "C2": 1, "C3": 0, "C4": 2}
    violations = dict.fromkeys(tool.LANE_RULES, 0)  # even an explicit zero requires applicable rows
    clauses = tool.evaluate_clauses(outcomes, violations, db_measured=True, rule_observations=observations)
    assert clauses["resources-reclaimed-after-exit"]["status"] == "pass"
    evidence = clauses["evidence-id-and-output-hash-enforced"]
    assert evidence["dbLaneRules"] == {"C2": 0, "C3": None}
    assert evidence["notRunReason"] == "db-lane-unmeasured"
    assert tool.pass_scope(clauses)["notRunUnmeasuredLane"] == ["evidence-id-and-output-hash-enforced"]


def test_lane_evidence_outside_repo_is_recorded_as_placeholder_not_relative_to(tmp_path, monkeypatch):
    """Hosted CI writes to /tmp: relative_to(REPO_ROOT) must never raise or leak the absolute path."""
    from tools import collect_container_evidence as cce
    payload = {"db": {"measured": False, "counts": {"runs": 0, "leases": 0}}, "container": {"measured": False,
               "probes": [], "reason": "no docker"}, "violations": [], "provenance": {"collector_sha256": "x"}}
    def fake_main(argv):
        out = Path(argv[argv.index("--out-dir") + 1]); label = argv[argv.index("--label") + 1]
        (out / f"{label}.json").write_text(json.dumps(payload), encoding="utf-8")
        (out / f"{label}.md").write_text("md", encoding="utf-8")
        return 3
    monkeypatch.setattr(cce, "main", fake_main)
    monkeypatch.setenv("INV_TEST_ADMIN_DSN", "postgresql://inv:pw@127.0.0.1:1/postgres")
    outside = tmp_path / "outside"  # pytest tmp_path is outside the repository
    summary = tool.run_lanes(outside, "lanes", dsn=None, container_image=None, note=None)
    assert summary["evidenceJson"] == "<outside-repo>/lanes.json"
    assert str(outside) not in json.dumps(summary)
    assert tool.evidence_ref(REPO_ROOT / "docs" / "x.json") == "docs/x.json"
