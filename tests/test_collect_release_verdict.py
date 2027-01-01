"""The release verdict must fail on everything that is not an observed pass."""

import ast
import copy
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile

from _pytest.junitxml import bin_xml_escape, mangle_test_address
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import collect_release_verdict as verdict  # noqa: E402
from core import test_check_s12_acceptance_shape as s12  # noqa: E402

SHA = "a" * 40
SHIPPED = verdict.ACCEPTANCE
POLICY = {
    "repository": "example/repo", "artifactsNotRead": [], "limitations": ["synthetic"], "requiredTests": [],
    "runs": [
        {"title": "Suite", "workflow": "suite.yml", "jobs": [{"name": "suite", "minimumPassed": 2}],
         "reports": [{"title": "report", "file": r"report\.json", "pass": {"verdict": ["PASS"], "unmeasured": [[]]}}],
         "junit": [{"file": r"suite\.xml", "minimumPassed": 1, "tests": {"tests.a": ["one"], "tests.live": ["two"]}}]},
        {"title": "Live", "workflow": "live.yml", "jobs": [{"name": "live"}]},
    ],
    "exceptions": [],
}


LIVE = "2026-01-01T00:00:00.0Z PASSED tests/live.py::two\n2026-01-01T00:00:00.0Z 1 passed in 1.00s\n"


def run(number, workflow, job, conclusion="success", steps=(), created="2026-01-01T00:00:00Z"):
    return {"id": number, "workflow": workflow, "sha": SHA, "createdAt": created, "status": "completed", "conclusion": conclusion,
            "jobs": [{"id": number * 10, "name": job, "status": "completed", "conclusion": conclusion,
                      "steps": [{"name": n, "status": "completed", "conclusion": c} for n, c in steps]}], "attempt": 1}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def held(path):
    tests = {}
    for name, _ in verdict.cases(path):
        where, test = name.split("::", 1)
        tests.setdefault(where, []).append(test)
    return tests


def rule(row):
    """A JUnit entry of the policy without what its file holds, which has tests of its own below."""
    return {key: value for key, value in row.items() if key not in ("tests", "properties", "folder")}


@pytest.fixture
def saved(tmp_path, monkeypatch):
    # The synthetic policy asks nothing of devices or people; the shipped table has its own test.
    monkeypatch.setattr(verdict, "ACCEPTANCE", {})

    class Saved:
        files = ["tests/a.py", "tests/live.py"]
        exact = False  # True: the policy itself has to say what every JUnit file holds
        folder, runs, policy = tmp_path, [run(1, "suite.yml", "suite"), run(2, "live.yml", "live")], copy.deepcopy(POLICY)

        def put(self, number, name, content):
            path = tmp_path / "artifacts" / str(number) / "evidence" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

        def log(self, number, text):
            (tmp_path / "logs").mkdir(exist_ok=True)
            (tmp_path / "logs" / f"{number * 10}.log").write_text(text, encoding="utf-8")

        def judge(self):
            """Record what is in the folder, as fetch does, unless a test already recorded something else."""
            for one in self.runs:
                for job in one["jobs"]:
                    log = tmp_path / "logs" / f"{job['id']}.log"
                    job["logSha256"] = digest(log) if log.is_file() else None
            runs = [dict(one) for one in self.runs]
            for one in runs:
                folders = (tmp_path / "artifacts" / str(one["id"])).glob("*")
                one.setdefault("artifacts", [
                    {"id": number, "name": folder.name, "createdAt": one["createdAt"], "expired": False,
                     "files": {path.relative_to(folder).as_posix(): digest(path) for path in folder.rglob("*") if path.is_file()}}
                    for number, folder in enumerate(sorted(folders))])
            (tmp_path / "runs.json").write_text(json.dumps({"sha": SHA, "runs": runs, "testFiles": self.files}), encoding="utf-8")
            result = verdict.judge(SHA, tmp_path, self.policy if self.exact else self.accept_contents())
            assert verdict.markdown(result).startswith("# ")
            return result

        def accept_contents(self):
            """The policy, saying of each JUnit file that it holds what it does hold: most tests are about other rules."""
            policy = copy.deepcopy(self.policy)
            entries = {entry["workflow"]: entry for entry in policy["runs"]}
            for one in self.runs:
                for path in (tmp_path / "artifacts" / str(one["id"])).rglob("*.xml"):
                    artifact = path.relative_to(tmp_path / "artifacts" / str(one["id"])).parts[0]
                    rows = entries[one["workflow"]].setdefault("junit", [])
                    row = next((row for row in rows if re.fullmatch(row["file"], path.name)
                                and re.fullmatch(row.get("artifact", ".*"), artifact)), None)
                    if row is None:
                        row = {"file": re.escape(path.name), "artifact": re.escape(artifact), "minimumPassed": 0}
                        rows.append(row)
                    row["tests"] = held(path)
            return policy

        def problems(self):
            return [(p["kind"], p["subject"]) for p in self.judge()["problems"]]

    value = Saved()
    value.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "codeSha": SHA})
    value.put(1, "suite.xml", '<testsuite><testcase classname="tests.a" name="one"/>'
              '<testcase classname="tests.live" name="two"><skipped message="needs a server"/></testcase></testsuite>')
    value.log(1, "2026-01-01T00:00:00.0Z 2 passed, 1 skipped in 1.00s\n")
    value.log(2, LIVE)
    return value


@pytest.mark.parametrize("delay,limit,expected", [
    (60.0, 60.0, "PASS"), (60.000001, 60.0, "FAIL"), (60.016, 60.1, "FAIL"),
    (59.99, 60.1, "FAIL"), (None, 60, "FAIL"),
])
def test_ac07_checks_raw_samples_even_when_the_report_claims_success(saved, delay, limit, expected):
    saved.policy["runs"][0]["reports"].append({
        "title": "AC-07", "file": r"s07-recovery\.json", "pass": {"detectionSloMet": [True]},
    })
    saved.put(1, "s07-recovery.json", {
        "detectionSloMet": True, "maxDetectionSeconds": limit, "repetitions": 3,
        "livenessTimeoutSeconds": 45, "nodesPerRound": 5, "acceptanceShapeRequested": True,
        "detectionDelaySeconds": {"max": 60.0},
        "rounds": [{"detected": True, "detectionDelaySeconds": d} for d in (60.0, 59.0, delay)],
    })
    assert saved.judge()["verdict"] == expected


@pytest.mark.parametrize("key,value", [
    ("livenessTimeoutSeconds", 1), ("nodesPerRound", 3), ("repetitions", 2),
    ("acceptanceShapeRequested", False), ("acceptanceShapeRequested", 1),
])
def test_ac07_refuses_reduced_measurement(key, value):
    doc = dict(livenessTimeoutSeconds=45, nodesPerRound=5, repetitions=3,
               acceptanceShapeRequested=True, maxDetectionSeconds=60,
               detectionDelaySeconds={"max": 46},
               rounds=[{"detected": True, "detectionDelaySeconds": 46}] * 3)
    assert verdict.ac07_within_limit(doc)
    doc[key] = value
    if key == "repetitions":
        doc["rounds"] = doc["rounds"][:value]
    assert not verdict.ac07_within_limit(doc)


@pytest.mark.parametrize("surface", ["db", "api"])
def test_ac07_journey_counts_pre_kill_age_and_requires_all_observations(surface):
    timing = {
        "limitSeconds": 60, "heartbeatAgeAtKillSeconds": 2,
        "firstOfflineSeconds": dict.fromkeys(("db", "api", "ui"), 58),
        "fromHeartbeatSeconds": dict.fromkeys(("db", "api", "ui"), 60),
    }
    doc = {"cases": {"70s": {"status": "PASS", "ac07": timing}}}
    assert verdict.ac07_journey_within_limit(doc, "70s")
    assert not verdict.ac07_journey_within_limit(doc, "300s")
    timing["firstOfflineSeconds"][surface] = 58.001
    assert not verdict.ac07_journey_within_limit(doc, "70s")
    timing["fromHeartbeatSeconds"][surface] = 60.001
    assert not verdict.ac07_journey_within_limit(doc, "70s")
    del timing["firstOfflineSeconds"][surface]
    assert not verdict.ac07_journey_within_limit(doc, "70s")


def test_everything_observed_passes(saved):
    result = saved.judge()
    assert (result["verdict"], result["problems"], result["neverRan"]) == ("PASS", [], [])


@pytest.mark.parametrize("value", ["UNMEASURED", "NOT_OBSERVED", "MEASURED_FAIL", None, True])
def test_only_a_listed_value_passes_even_when_the_job_is_green(saved, value):
    saved.put(1, "report.json", {"verdict": value, "unmeasured": []})
    assert saved.problems() == [("report", "suite.yml / report")]


def test_unmeasured_entries_missing_reports_and_other_shas_fail(saved):
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": ["inv.example"]})
    assert saved.problems() == [("report", "suite.yml / report")]
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "sourceHeadSha": "b" * 40})
    assert saved.problems() == [("report", "suite.yml / report")]
    (saved.folder / "artifacts/1/evidence/report.json").unlink()
    assert saved.problems() == [("report", "suite.yml / report")]


def test_a_failed_job_names_the_steps_that_did_not_run(saved):
    saved.runs[1] = run(2, "live.yml", "live", "failure", [("first", "success"), ("second", "failure"), ("third", "skipped")])
    saved.log(2, "1 failed in 1.00s\n")
    result = saved.judge()
    row = next(row for row in result["jobs"] if row["job"] == "live.yml / live")
    assert row["stepsNotRun"] == ["third"] and "- third" in verdict.markdown(result)
    # Without that job nothing proves the test that the suite skipped.
    assert [n["test"] for n in result["neverRan"]] == ["tests.live::two"]


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", None])
def test_a_job_without_a_finished_execution_is_not_a_pass(saved, conclusion):
    saved.runs[1] = run(2, "live.yml", "live", conclusion)
    assert ("job", "live.yml / live") in saved.problems()


def test_the_newest_execution_counts_and_older_failures_stay_visible(saved):
    saved.runs.append(run(3, "live.yml", "live", "failure", created="2025-12-31T00:00:00Z"))
    result = saved.judge()
    assert result["verdict"] == "PASS" and result["jobs"][1]["earlierFailures"] == [3]
    saved.runs[-1]["createdAt"] = "2026-01-02T00:00:00Z"
    assert ("job", "live.yml / live") in saved.problems()

    # Product browser publication is stricter. Only a push counts, and both
    # trial and publication must have passed on their first attempt.
    saved.policy["runs"][1]["workflow"] = "product-browser.yml"
    for item in saved.runs[1:]:
        item.update(workflow="product-browser.yml", event="push")
    saved.runs[-1]["createdAt"] = "2025-12-31T00:00:00Z"
    assert ("attempt", "product-browser.yml") in saved.problems()
    saved.runs.pop()
    saved.runs[1]["event"] = "pull_request"
    assert ("job", "product-browser.yml / live") in saved.problems()
    saved.runs[1].update(event="push", attempt=2)
    assert ("attempt", "product-browser.yml") in saved.problems()
    saved.runs[1]["attempt"] = 1
    saved.runs.append(dict(run(4, "product-browser.yml", "live"), event="push"))
    saved.log(4, LIVE)
    result = saved.judge()
    assert result["verdict"] == "PASS" and result["jobs"][1]["run"] == 4


def test_too_few_tests_fail(saved):
    saved.log(1, "1 passed, 1 skipped in 1.00s\n")
    assert saved.problems() == [("count", "suite.yml / suite")]
    saved.log(1, "2 passed, 1 skipped in 1.00s\n")
    saved.policy["runs"][0]["junit"][0]["minimumPassed"] = 2
    assert saved.problems() == [("count", r"suite.yml / suite\.xml")]


def test_required_tests_and_go_tests_are_read_from_logs(saved):
    saved.policy["requiredTests"] = [{"test": "go::TestLive", "reason": "r"}]
    assert saved.problems() == [("required test", "go::TestLive")]
    saved.log(2, LIVE + "--- PASS: TestLive (0.10s)\n")
    assert saved.problems() == []
    saved.log(2, LIVE + "--- SKIP: TestLive (0.00s)\n")
    assert saved.problems() == [("required test", "go::TestLive"), ("test", "go::TestLive")]


def test_an_exception_is_exact_stays_listed_and_goes_stale(saved):
    saved.log(2, "1 passed in 1.00s\n")
    assert saved.problems() == [("test", "tests.live::two")]
    saved.policy["exceptions"] = [{"kind": "test", "subject": "tests.live::two", "value": "never ran", "reason": "no server"}]
    result = saved.judge()
    assert result["verdict"] == "PASS_WITH_EXCEPTIONS" and "no server" in verdict.markdown(result)
    saved.put(1, "suite.xml", '<testsuite><testcase classname="tests.live" name="two"><failure message="broke"/></testcase>'
              '<testcase classname="tests.a" name="one"/></testsuite>')
    saved.log(1, "2 passed in 1.00s\n")
    assert saved.problems() == [("test", "tests.live::two"), ("stale exception", "tests.live::two")]


def test_jobs_and_verdict_reports_outside_the_policy_fail(saved):
    saved.runs.append(run(4, "new.yml", "job"))
    saved.put(1, "surprise.json", {"verdict": "PASS"})
    assert saved.problems() == [("unlisted", "new.yml / job"), ("unlisted", "suite.yml / surprise.json")]


def test_a_file_that_no_suite_collected_is_reported(saved):
    saved.files = [*saved.files, "tests/integration/test_silent.py"]
    assert saved.problems() == [("test file", "tests/integration/test_silent.py")]
    saved.log(2, LIVE.replace("1 passed", "2 passed") + "tests/integration/test_silent.py::Case::test_it[a b] PASSED [100%]\n")
    assert saved.problems() == []


def test_a_file_left_to_another_suite_must_have_run_there(saved):
    saved.policy["runs"][0]["reports"][0]["filesRunIn"] = {"left": "live.yml"}
    report = {"verdict": "PASS", "unmeasured": [], "left": ["tests/live.py"]}
    saved.put(1, "report.json", report)
    saved.put(1, "suite.xml", '<testsuite><testcase classname="tests.a" name="one"/></testsuite>')
    saved.log(1, "2 passed in 1.00s\n")
    saved.log(2, "1 passed in 1.00s\n")
    saved.files = ["tests/a.py"]
    assert saved.problems() == [("test file", "tests/live.py")]
    # A pass in the suite that leaves the file out, or a skip in the other one, does not count.
    saved.put(1, "more.xml", '<testsuite><testcase classname="tests.live" name="two"/></testsuite>')
    saved.put(2, "live.xml", '<testsuite><testcase classname="tests.live" name="two"><skipped/></testcase></testsuite>')
    saved.log(2, "1 passed, 1 skipped in 1.00s\n")
    assert saved.problems() == [("test file", "tests/live.py")]
    saved.put(2, "live.xml", '<testsuite><testcase classname="tests.live.Case" name="two"/></testsuite>')
    saved.log(2, "1 passed in 1.00s\n")
    assert saved.problems() == []
    assert saved.judge()["filesLeftToAnotherSuite"] == [{"file": "tests/live.py", "workflow": "live.yml", "ran": True}]
    saved.put(1, "report.json", {**report, "left": []})
    assert saved.problems() == [("report", "suite.yml / report")]


def test_an_optional_lane_may_be_absent_but_not_failing(saved):
    saved.policy["runs"].append({"title": "Extra", "workflow": "extra.yml", "optional": True, "jobs": [{"name": "extra"}]})
    assert saved.problems() == []
    saved.runs.append(run(5, "extra.yml", "extra", "failure"))
    assert saved.problems() == [("job", "extra.yml / extra")]


def test_a_case_report_comes_from_the_run_chosen_for_that_case(saved):
    entry = {"title": "Cases", "workflow": "case.yml", "jobs": [{"name": "case (a)"}, {"name": "case (b)"}],
             "reports": [{"title": x, "file": r"case\.json", "artifact": "evidence", "job": f"case ({x})", "pass": {"status": ["PASS"]}}
                         for x in "ab"]}
    saved.policy["runs"].append(entry)
    saved.runs += [run(6, "case.yml", "case (a)"), run(7, "case.yml", "case (b)")]
    saved.log(6, "")
    saved.log(7, "")
    saved.put(6, "case.json", {"status": "PASS"})
    saved.put(7, "case.json", {"status": "FAIL"})
    assert saved.problems() == [("report", "case.yml / b")]


def test_unusable_input_is_not_a_verdict(saved, capsys):
    policy = saved.folder / "policy.json"
    policy.write_text(json.dumps(saved.policy), encoding="utf-8")
    arguments = ["judge", "--sha", SHA, "--out", str(saved.folder), "--policy", str(policy)]
    assert verdict.main(arguments) == 2
    saved.judge()
    assert verdict.main(arguments) == 0
    assert verdict.main(["judge", "--sha", "b" * 40, *arguments[3:]]) == 2
    assert verdict.main(["judge", "--sha", "abc", *arguments[3:]]) == 2


# ---- the seven ways a failure once became a pass

@pytest.mark.parametrize("conclusion", ["cancelled", "startup_failure", None])
def test_a_newer_unfinished_execution_replaces_an_older_success(saved, conclusion):
    saved.runs.append(run(3, "suite.yml", "suite", conclusion, created="2026-01-02T00:00:00Z"))
    assert ("job", "suite.yml / suite") in saved.problems()
    # The same when the run ended before it listed any job.
    saved.runs[-1]["jobs"] = []
    assert ("job", "suite.yml / suite") in saved.problems()


def test_a_matrix_that_never_started_replaces_an_older_success(saved):
    saved.policy["runs"].append({"title": "Matrix", "workflow": "matrix.yml", "jobs": [{"name": "case (a)"}]})
    saved.runs.append(run(8, "matrix.yml", "case (a)"))
    saved.log(8, "")
    assert saved.problems() == []
    for name in ("case", "case (${{ matrix.x }})"):
        broken = run(9, "matrix.yml", name, "skipped", created="2026-01-02T00:00:00Z")
        broken["conclusion"] = "failure"
        saved.runs[3:] = [broken]
        assert saved.problems() == [("job", "matrix.yml / case (a)")]


def test_only_a_successful_run_may_leave_a_job_out(saved):
    partial = run(3, "suite.yml", "suite", "skipped", created="2026-01-02T00:00:00Z")
    partial["conclusion"] = "success"
    saved.runs.append(partial)
    assert saved.problems() == []
    partial["conclusion"] = "failure"
    assert ("job", "suite.yml / suite") in saved.problems()


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", None])
def test_a_failed_step_inside_a_green_job_is_a_difference(saved, conclusion):
    saved.runs[0]["jobs"][0]["steps"] = [{"name": "verification", "status": "completed", "conclusion": conclusion}]
    assert saved.problems() == [("step", "suite.yml / suite / verification")]


@pytest.mark.parametrize("line", ["2 passed, 9 skipped in 2.00s", "2 passed in 2.00s", "2 passed, 1 skipped, 1 xfailed in 2.00s",
                                  "2 passed, 1 skipped, 2 subtests skipped, 3 subtests passed in 2.00s"])
def test_skipped_tests_in_the_log_must_be_the_named_ones(saved, line):
    saved.log(1, line)
    assert saved.problems() == [("skips", "suite.yml")]


def test_a_skip_without_any_junit_file_is_a_difference(saved):
    saved.log(2, "1 passed, 1 skipped in 1.00s")
    assert ("skips", "live.yml") in saved.problems()


@pytest.mark.parametrize("report", [{"headSha": "b" * 40}, {"provenance": {"commit_sha": "b" * 40}},
                                    {"cases": [{"revision": "b" * 40}]}, {"sourceSha": "unknown"}])
def test_a_commit_named_anywhere_in_a_report_must_be_this_one(saved, report):
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], **report})
    assert saved.problems() == [("report", "suite.yml / report")]


def test_other_objects_in_a_report_are_not_mistaken_for_its_commit(saved):
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "headSha": SHA, "checkoutTreeSha": "c" * 40,
                                 "targetRef": {"commit": "d" * 40}, "provenance": {"integration_sha": "e" * 40}})
    assert saved.problems() == []


def git_case(**changes):
    """The commits of the disconnect report: this candidate's, and two that the test made in its own repository."""
    made = ["c" * 40, "d" * 40]
    git = {"published": [{"commit": one, "parent": "e" * 40} for one in made],
           "history": {"server": [{"commit": one} for one in made]}, "remoteLog": made}
    return {"verdict": "PASS", "unmeasured": [], "sourceSha": SHA, "baseFinalReleaseSha": SHA,
            "cases": {"70s": {"status": "PASS", "git": git}}, **changes}


def test_commits_that_the_git_case_made_itself_are_not_the_release(saved):
    saved.put(1, "report.json", git_case())
    assert saved.problems() == []


@pytest.mark.parametrize("field", ["sourceSha", "baseFinalReleaseSha"])
def test_the_git_case_of_another_release_is_refused(saved, field):
    saved.put(1, "report.json", git_case(**{field: "b" * 40}))
    assert [(p["kind"], p["detail"]) for p in saved.judge()["problems"]] == [
        ("report", f"the report belongs to another SHA: {field}")]


@pytest.mark.parametrize("path", [
    "published.commit", "git.published.commit", "history.server.commit", "cases.300s.git.published.commit",
    "cases.70s.git.commit", "cases.70s.git.published.sourceCommit", "cases.70s.git.published.commit.sha",
    "cases.70s.git.history.commit", "cases.70s.git.history.client.commit", "cases.70s.git.history.server.headSha",
    "other.cases.70s.git.published.commit", "cases.70sXgit.published.commit", "cases.70s.git.Published.commit"])
def test_a_place_like_those_of_the_git_case_is_still_read_as_the_release(saved, path):
    value = "b" * 40
    for part in reversed(path.split(".")):
        value = {part: value}
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "sourceSha": SHA, **value})
    assert [(p["kind"], p["detail"]) for p in saved.judge()["problems"]] == [
        ("report", f"the report belongs to another SHA: {path}")]


@pytest.mark.parametrize("keys", [
    ["cases.70s.git.published.commit"], ["cases.70s.git.history.server.commit"],
    ["cases", "70s.git", "published", "commit"], ["cases.70s", "git", "published", "commit"],
    ["cases", "70s", "git", "published.commit"], ["cases", "70s", "git.history", "server", "commit"],
    ["cases", "70s", "git", "history.server", "commit"], ["cases", "70s", "git", "history", "server.commit"]])
def test_a_key_that_holds_dots_is_not_a_place_of_the_git_case(saved, keys):
    document = git_case()
    place = document
    for key in keys[:-1]:
        place = place.setdefault(key, {})
    place[keys[-1]] = "b" * 40
    saved.put(1, "report.json", document)
    assert [(p["kind"], p["detail"]) for p in saved.judge()["problems"]] == [
        ("report", f"the report belongs to another SHA: {'.'.join(keys)}")]


def test_files_of_an_earlier_attempt_or_outside_the_record_are_not_read(saved):
    saved.runs[0].update(attempt=2, artifacts=[])
    assert ("report", "suite.yml / report") in saved.problems()
    path = saved.folder / "artifacts/1/evidence/report.json"
    old = {"id": 5, "name": "evidence", "createdAt": "2026-01-01T00:00:00Z", "expired": False,
           "files": {name: digest(path.parent / name) for name in ("report.json", "suite.xml")}}
    saved.runs[0].update(startedAt="2026-01-01T01:00:00Z", artifacts=[old])
    assert ("report", "suite.yml / report") in saved.problems()
    saved.runs[0]["artifacts"] = [{**old, "createdAt": "2026-01-01T01:30:00Z"}]
    assert saved.problems() == []
    path.write_text(json.dumps({"verdict": "PASS", "unmeasured": [], "edited": True}), encoding="utf-8")
    with pytest.raises(verdict.Unreadable):
        saved.judge()


def test_a_changed_log_does_not_count(saved):
    saved.judge()
    record = json.loads((saved.folder / "runs.json").read_text(encoding="utf-8"))
    saved.log(1, "5 passed, 1 skipped in 1.00s")
    (saved.folder / "runs.json").write_text(json.dumps(record), encoding="utf-8")
    problems = verdict.judge(SHA, saved.folder, saved.policy)["problems"]
    assert ("count", "suite.yml / suite") in [(p["kind"], p["subject"]) for p in problems]


def test_a_file_the_other_suite_skips_must_pass_in_its_own_named_workflow(saved):
    report = saved.policy["runs"][0]["reports"][0]
    report["filesRunIn"], report["filesRunElsewhere"] = {"left": "suite.yml"}, {"tests/own.py": "live.yml"}
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "left": ["tests/own.py"]})
    # A pass in the general suite or an unnamed count is not a pass in the named workflow.
    saved.put(1, "more.xml", '<testsuite><testcase classname="tests.own" name="two"/></testsuite>')
    assert ("test file", "tests/own.py") in saved.problems()
    saved.put(2, "own.xml", '<testsuite><testcase classname="tests.own" name="two"/></testsuite>')
    assert ("test file", "tests/own.py") not in saved.problems()
    report["filesRunElsewhere"]["tests/gone.py"] = "live.yml"
    assert ("report", "suite.yml / report") in saved.problems()


def test_passed_names_of_a_report_count_and_must_exist(saved):
    report = saved.policy["runs"][0]["reports"][0]
    report["passedNames"] = "names"
    saved.files = ["tests/hidden.py"]
    body = {"verdict": "PASS", "unmeasured": []}
    for names in (None, [], "tests.hidden::one", [1], ["tests.hidden"]):
        saved.put(1, "report.json", {**body, "names": names})
        assert {("report", "suite.yml / report"), ("test file", "tests/hidden.py")} <= set(saved.problems()), names
    saved.put(1, "report.json", {**body, "names": ["tests.hidden::one"]})
    assert not {("report", "suite.yml / report"), ("test file", "tests/hidden.py")} & set(saved.problems())


def test_a_lane_file_must_have_run_not_only_be_listed(saved):
    lane = "tests/pg_never.py"
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "laneOnlyFiles": [lane]})
    assert saved.problems() == [("lane file", lane)]
    # Neither a command that names the file nor a count of other tests is an execution of it.
    for text in (f"##[group]Run pytest {lane}\n", f"echo PASSED {lane}::test_it\n", f"skipping {lane}::test_it PASSED later\n",
                 "tests/pg_never_again.py::test_it PASSED\n", f"SKIPPED [1] {lane}:3: no database\n"):
        saved.log(2, LIVE + text)
        assert ("lane file", lane) in saved.problems(), text
    for text in (f"PASSED {lane}::test_it\n", f"\x1b[32m{lane}::test_it[x-1] PASSED\x1b[0m [ 50%]\n"):
        saved.log(2, LIVE + text)
        assert saved.problems() == []


def test_each_skip_needs_the_same_test_to_have_passed(saved):
    """A file, or as many passes as there are skips, does not free a skip."""
    saved.put(1, "suite.xml", '<testsuite><testcase classname="tests.a" name="one"/>' + "".join(
        f'<testcase classname="tests.live" name="{name}"><skipped/></testcase>' for name in ("two", "three", "four[a::b]")) + "</testsuite>")
    saved.log(1, "2 passed, 3 skipped in 1.00s")
    saved.log(2, LIVE.replace("1 passed", "9 passed"))
    assert saved.problems() == [("test", "tests.live::four[a::b]"), ("test", "tests.live::three")]
    saved.log(2, LIVE + "PASSED tests/live.py::three\nPASSED tests/live.py::four[a::b]\n")
    assert saved.problems() == []


def test_a_skipped_go_subtest_is_read(saved):
    saved.log(2, LIVE + "--- PASS: TestExample (0.01s)\n    --- SKIP: TestExample/sub_test#01 (0.00s)\n")
    assert saved.problems() == [("test", "go::TestExample/sub_test#01")]


# ---- a suite in several parts

SPLIT = {"part": "body-", "parts": 2, "junit": "core.xml", "collection": "collection.json", "joined": "joined"}
NODES = ["tests/a.py::one", "tests/a.py::Group::two[x::y/z.py]", "tests/b.py::three", "tests/b.py::four\x00[\x1b]"]


def suite(nodes, skipped=()):
    root = ET.Element("testsuite")
    for node in nodes:
        classname, name = verdict.identity(node).split("::", 1)
        case = ET.SubElement(root, "testcase", classname=classname, name=name)
        if node in skipped:
            ET.SubElement(case, "skipped", message="needs a server")
    return ET.tostring(root, encoding="unicode")


@pytest.fixture
def split(tmp_path):
    def judge(change=None):
        content = {("body-0", "collection.json"): json.dumps(NODES), ("body-1", "collection.json"): json.dumps(NODES),
                   ("body-0", "core.xml"): suite(NODES[:2]), ("body-1", "core.xml"): suite(NODES[2:], NODES[3:]),
                   ("joined", "core.xml"): suite(NODES, NODES[3:]), ("before", "early.xml"): suite(["tests/c.py::five"]),
                   ("joined", "early.xml"): suite(["tests/c.py::five"]), ("joined", "own.xml"): suite(["tests/d.py::six"])}
        content.update(change or {})
        files = []
        for (artifact, name), text in content.items():
            if text is not None:
                path = tmp_path / artifact / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(text, encoding="utf-8")
                files.append((artifact, path))
        problems, copies = verdict.split_problems(SPLIT, files)
        return problems, {path.name for path in copies}
    return judge


def test_a_split_suite_is_whole_and_its_joined_files_are_copies(split):
    assert split() == ([], {"core.xml", "early.xml"})


@pytest.mark.parametrize("node", [*NODES, "tests/core/test_x.py::T::test_y[a-\ud55c\uae00]"])
def test_the_name_of_a_collected_test_is_the_one_pytest_writes(node):
    *parts, name = mangle_test_address(node)
    assert verdict.identity(node) == f"{bin_xml_escape('.'.join(parts))}::{bin_xml_escape(name)}"


@pytest.mark.parametrize("change, said", [
    ({("body-1", "core.xml"): None}, "body-1: 1 collections and 0 JUnit"),
    ({("body-1", "collection.json"): None}, "body-1: 0 collections"),
    ({("body-0", "core.xml"): suite(NODES[:1])}, "1 tests ran in no part"),
    ({("body-0", "core.xml"): suite(NODES[:3])}, "1 tests ran more than once"),
    ({("body-0", "core.xml"): suite([*NODES[:2], NODES[0]])}, "1 tests ran more than once"),
    ({("body-0", "core.xml"): suite([*NODES[:2], "tests/z.py::new"])}, "1 tests ran without being collected"),
    ({("body-0", "core.xml"): suite([])}, "body-0: no test ran"),
    ({("body-1", "collection.json"): json.dumps(NODES[:3])}, "the parts collected different tests"),
    ({("body-0", "collection.json"): json.dumps([*NODES, NODES[0]]),
      ("body-1", "collection.json"): json.dumps([*NODES, NODES[0]])}, "1 tests collected more than once"),
    ({("body-2", "core.xml"): suite(NODES[:1])}, "unknown parts: body-2"),
    ({("joined", "core.xml"): None}, "is not the sum of the parts"),
    ({("joined", "core.xml"): suite(NODES[:3])}, "is not the sum of the parts"),
    ({("joined", "core.xml"): suite(NODES)}, "is not the sum of the parts"),  # a skip that became a pass
])
def test_a_part_that_is_missing_or_overlaps_fails(split, change, said):
    assert any(said in problem for problem in split(change)[0])


def test_two_parts_that_changed_places_fail(tmp_path):
    files = []
    for number, nodes in enumerate((NODES[:2], NODES[2:])):
        for name, text in (("collection.json", json.dumps(NODES)), ("core.xml", suite(nodes).replace(
                "<testsuite>", f'<testsuite><properties><property name="part" value="{number}"/></properties>'))):
            path = tmp_path / f"body-{number}" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
            files.append((f"body-{number}", path))
    joined = tmp_path / "joined/core.xml"
    joined.parent.mkdir()
    joined.write_text(suite(NODES), encoding="utf-8")
    files.append(("joined", joined))
    wanted = {**SPLIT, "recorded": "part"}
    assert verdict.split_problems(wanted, files)[0] == []
    first, second = (path for artifact, path in files if path.name == "core.xml" and artifact != "joined")
    one, two = first.read_bytes(), second.read_bytes()
    first.write_bytes(two)
    second.write_bytes(one)
    assert verdict.split_problems(wanted, files)[0] == [f"body-{number}: its JUnit file was written by another part" for number in (0, 1)]


def test_the_verdict_uses_the_parts_and_counts_their_skips_once(saved):
    policy = saved.policy["runs"][0]
    policy["split"] = {**SPLIT, "part": "evidence-", "parts": 1, "junit": "suite.xml"}
    policy["junit"][0]["artifact"] = "joined"
    skipped = suite(["tests/a.py::one", "tests/live.py::two"], ["tests/live.py::two"])
    for folder in ("evidence-0", "joined"):
        path = saved.folder / "artifacts/1" / folder / "suite.xml"
        path.parent.mkdir()
        path.write_text(skipped, encoding="utf-8")
    (saved.folder / "artifacts/1/evidence/suite.xml").unlink()
    listed = saved.folder / "artifacts/1/evidence-0/collection.json"
    listed.write_text(json.dumps(["tests/a.py::one", "tests/live.py::two"]), encoding="utf-8")
    assert saved.problems() == []
    listed.write_text(json.dumps(["tests/a.py::one"]), encoding="utf-8")
    assert saved.problems() == [("split", "suite.yml / evidence-*")]


def test_the_policy_names_the_jobs_and_parts_of_the_core_workflow():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry, = [entry for entry in policy["runs"] if entry["workflow"] == "core.yml"]
    jobs = yaml.safe_load((ROOT / ".github/workflows/core.yml").read_text(encoding="utf-8"))["jobs"]
    numbers = jobs["core-body"]["strategy"]["matrix"]["shard"]
    assert numbers == list(range(entry["split"]["parts"])) and entry["split"]["recorded"] == "part"
    names = [name for job in jobs for name in ([f"{job} ({n})" for n in numbers] if job == "core-body" else [job])]
    assert sorted(names) == sorted(job["name"] for job in entry["jobs"])
    uploads = {job: [step["with"]["name"] for step in body["steps"] if "upload-artifact" in step.get("uses", "")] for job, body in jobs.items()}
    assert uploads["core-body"] == [entry["split"]["part"] + "${{ matrix.shard }}"]
    assert entry["split"]["joined"] in uploads["core-evidence"]


def test_fetch_binds_every_file_to_the_archive_that_github_names(tmp_path, monkeypatch):
    """A second attempt without artifacts must not find the download of the first one."""
    def archive(text):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as made:
            made.writestr("deep/report.json", text)
        return content.getvalue()

    state = {"attempt": 1, "zips": {7: archive("first")}, "downloads": 0}

    def gh(*arguments):
        path = arguments[-1]
        if path.endswith("/zip"):
            state["downloads"] += 1
            return state["zips"][int(path.split("/")[-2])]
        if "/logs" in path:
            return b"1 passed in 1.00s"
        if "/git/trees/" in path:
            return json.dumps({"truncated": False, "tree": [{"path": "tests/test_a.py"}, {"path": "tests/helper.py"}]}).encode()
        started = f"2026-01-0{state['attempt']}T00:00:00Z"
        if "/artifacts?" in path:
            return json.dumps([{"artifacts": [{"id": number, "name": "evidence", "expired": False, "created_at": f"2026-01-0{number - 6}T00:01:00Z",
                                               "digest": "sha256:" + state.get("digest", hashlib.sha256(content).hexdigest())}
                                              for number, content in state["zips"].items()]}]).encode()
        if "/jobs?" in path:
            return json.dumps([{"jobs": [{"id": 10 + state["attempt"], "name": "suite", "status": "completed", "conclusion": "success",
                                          "started_at": started, "run_attempt": state["attempt"], "steps": []}]}]).encode()
        return json.dumps([{"workflow_runs": [{"id": 1, "path": ".github/workflows/suite.yml", "head_sha": SHA, "event": "push",
                                               "run_attempt": state["attempt"], "created_at": "2026-01-01T00:00:00Z", "run_started_at": started,
                                               "status": "completed", "conclusion": "success"}]}]).encode()

    monkeypatch.setattr(verdict, "_gh", gh)

    def files():
        verdict.fetch(SHA, tmp_path, POLICY)
        one = json.loads((tmp_path / "runs.json").read_text(encoding="utf-8"))["runs"][0]
        return [(name, path.read_text(encoding="utf-8")) for name, path in verdict._files(tmp_path, one)]

    assert files() == [("evidence", "first")] == files() and state["downloads"] == 1
    state["attempt"] = 2
    assert files() == [] and (tmp_path / "artifacts/1/evidence/deep/report.json").is_file()
    state["zips"][8] = archive("second")
    assert files() == [("evidence", "second")]
    (tmp_path / "archives/8.zip").write_bytes(b"damaged")
    assert files() == [("evidence", "second")] and state["downloads"] == 3
    state["digest"] = "0" * 64
    with pytest.raises(verdict.Unreadable):
        files()


# ---- two lines

DEVICES, PERSON = "physical devices", "a person"
#: Measured on GitHub too, where a pass means that the tools and the procedure work.
S12_IN_BOTH_LINES = ("pitr-configuration-possible", "database-recovery-drill-passed-with-targets", "verified-backup-in-retention",
                     "operational-inputs-present", "admission-gates-observed-open")
SECOND_LINE = {
    "ac11-accessibility-e2e.yml / 접근성": {
        "payload.observations[metric=manualAcceptanceMissingCount].value": (PERSON, 0), "verdict": (PERSON, "MEASURED_PASS")},
    "ac11-aggregate.yml / AC-11 종합": {
        "axes[axis=accessibility-e2e].verdict": (PERSON, "MEASURED_PASS"),
        **{f"axes[axis={name}].verdict": (DEVICES, "MEASURED_PASS") for name in (
            "actual-pitr-rpo-rto-retention", "physical-five-node-ac05-placement-load", "physical-five-node-failure-recovery", "long-soak")},
        "verdict": (DEVICES, "MEASURED_PASS")},
    "PC3 / S12 인수 증거": {
        **{f"items.{name}.status": (DEVICES, "PASS") for name in (
            *S12_IN_BOTH_LINES, "authenticated-browser-acceptance-on-physical-node", "five-node-full-journey",
            "operational-rpo-rto-measured", "real-pitr-target-time-recovery", "verified-off-site-backup")},
        **{f"items.{name}.status": (PERSON, "PASS") for name in (
            "release-manifest-recorded", "user-acceptance-record-ac12", "known-limitations-recorded")},
        "verdict": (DEVICES, "PASS")},
}


@pytest.fixture
def two_lines(saved, monkeypatch):
    monkeypatch.setattr(verdict, "ACCEPTANCE", {"suite.yml / report": {"rows[name=person].count": (verdict.PERSON, 0)}})
    saved.policy["runs"][0]["reports"][0]["acceptance"] = [
        {"field": "rows[name=person].count", "accepted": [0], "needs": verdict.PERSON, "reason": "somebody must look"}]
    return saved


def test_both_lines_must_pass(two_lines):
    report = {"verdict": "PASS", "unmeasured": [], "rows": [{"name": "person", "count": 1}, {"name": "robot", "count": 0}]}
    two_lines.put(1, "report.json", report)
    result = two_lines.judge()
    assert (result["lines"], result["verdict"]) == ({"code": "PASS", "acceptance": "FAIL"}, "FAIL")
    assert result["problems"] == [] and "somebody must look" in verdict.markdown(result)
    report["rows"][0]["count"] = 0
    two_lines.put(1, "report.json", report)
    assert two_lines.judge()["verdict"] == "PASS"
    two_lines.put(1, "report.json", {**report, "verdict": "FAIL"})
    assert two_lines.judge()["lines"] == {"code": "FAIL", "acceptance": "PASS"}


def test_a_second_line_item_that_junit_repeats_is_counted_once(two_lines, monkeypatch):
    monkeypatch.setattr(verdict, "ACCEPTANCE_TESTS", {("suite.yml", "people::looked"): ("suite.yml / report", "rows[name=person].count")})
    two_lines.put(1, "people.xml", '<testsuite><testcase classname="people" name="looked"><failure message="nobody"/></testcase></testsuite>')
    report = {"verdict": "PASS", "unmeasured": [], "rows": [{"name": "person", "count": 1}]}
    two_lines.put(1, "report.json", report)
    assert two_lines.judge()["lines"] == {"code": "PASS", "acceptance": "FAIL"}
    # A report that calls it done while the test failed, or the same failure elsewhere, stays a difference.
    two_lines.put(1, "report.json", {**report, "rows": [{"name": "person", "count": 0}]})
    assert two_lines.problems() == [("test", "people::looked")]
    two_lines.put(1, "report.json", report)
    two_lines.put(2, "people.xml", '<testsuite><testcase classname="people" name="looked"><failure message="broke"/></testcase></testsuite>')
    assert two_lines.problems() == [("test", "people::looked")]


def test_a_missing_or_foreign_report_meets_neither_line(two_lines):
    row = {"rows": [{"name": "person", "count": 0}]}
    for content in ({"verdict": "PASS", "unmeasured": [], "headSha": "b" * 40, **row}, {"verdict": "PASS", "unmeasured": [], "rows": row["rows"] * 2}):
        two_lines.put(1, "report.json", content)
        assert two_lines.judge()["lines"]["acceptance"] == "FAIL"
    (two_lines.folder / "artifacts/1/evidence/report.json").unlink()
    assert two_lines.judge()["lines"] == {"code": "FAIL", "acceptance": "FAIL"}


def test_the_policy_cannot_move_a_measured_value_to_the_second_line(two_lines):
    rows = two_lines.policy["runs"][0]["reports"][0]["acceptance"]
    for changed in (rows + [{**rows[0], "field": "verdict"}], [], [{**rows[0], "needs": verdict.DEVICES}], rows * 2,
                    [{**rows[0], "accepted": [0, 1]}], [{**rows[0], "accepted": [1]}], [{**rows[0], "accepted": [False]}]):
        two_lines.policy["runs"][0]["reports"][0]["acceptance"] = changed
        with pytest.raises(verdict.Unreadable):
            two_lines.judge()


def test_the_policy_cannot_drop_a_whole_report_of_the_second_line(two_lines):
    two_lines.policy["runs"][0]["reports"] = []
    with pytest.raises(verdict.Unreadable, match="not the reviewed ones"):
        two_lines.judge()


def test_the_second_line_is_the_reviewed_list():
    assert verdict.ACCEPTANCE == SECOND_LINE
    assert verdict.ACCEPTANCE_TESTS == {("ac11-accessibility-e2e.yml", "ac11.accessibility::manualAcceptanceMissingCount"): (
        "ac11-accessibility-e2e.yml / 접근성", "payload.observations[metric=manualAcceptanceMissingCount].value")}
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    assert verdict.second_line(policy) == SECOND_LINE
    written = {f"{entry['workflow']} / {report['title']}": report for entry in policy["runs"] for report in entry.get("reports", [])}
    for report in [*written.values(), policy["onSite"]]:
        assert all(row["reason"].strip() for row in report.get("acceptance", []))
        assert not {row["field"] for row in report.get("acceptance", [])} & set(report.get("pass", {}))
    # GitHub has to measure these too: asking PC3 again does not take them out of the first line.
    first = written["s12-acceptance-evidence.yml / S12 인수 증거"]["pass"]
    assert {f"items.{name}.status": ["PASS"] for name in (*S12_IN_BOTH_LINES, "contributed-folders-checked", "offer-agreement",
                                                          "pitr-rehearsal-dry-run-observed", "web-smoke-journeys")} == first
    # The storage failure report is measured on GitHub, so it stays in the first line.
    assert written["s11-storage-failure-hosted.yml / S11 저장소 장애"]["pass"] == {"verdict": ["MEASURED_PASS"]}


# ---- the bundle written on PC3

@pytest.fixture
def on_site(saved, tmp_path_factory, monkeypatch):
    monkeypatch.setattr(verdict, "ACCEPTANCE", {verdict.ON_SITE: SHIPPED[verdict.ON_SITE]})
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))["onSite"]
    saved.policy["onSite"] = policy
    folder = tmp_path_factory.mktemp("on-site")
    document = s12.bundle(s12.statuses(**{"pitr-configuration-possible": "PASS", "operational-inputs-present": "FAIL"}))
    document["provenance"]["executor"] = "site operator"

    def judge(document=document, name="s12-acceptance-site.json", give=True, again=None):
        (folder / name).write_text(json.dumps(document), encoding="utf-8")
        saved.judge()  # records what is in the folder
        result = verdict.judge(SHA, saved.folder, saved.policy, folder if give else None, again)
        return {row["field"].split(".")[1] if "." in row["field"] else row["field"]: (row["value"], row["met"]) for row in result["acceptance"]}, result
    return judge, document


def test_pc3_items_are_read_from_the_pc3_bundle_only(on_site):
    judge, _document = on_site
    rows, result = judge()
    assert rows["pitr-configuration-possible"] == ("PASS", True) and rows["operational-inputs-present"] == ("FAIL", False)
    assert result["lines"]["acceptance"] == "FAIL"
    assert not any(met for _value, met in judge(give=False)[0].values())


@pytest.mark.parametrize("change", [
    lambda d: d["provenance"].update(executor="github-actions"),
    lambda d: d.update(codeSha="b" * 40),
    lambda d: d["provenance"].update(commit_sha="b" * 40),
    lambda d: d["provenance"].update(working_tree_clean_status=False),
    lambda d: d["provenance"].update(collectorSha256="0" * 64),
    lambda d: d["items"].pop("five-node-full-journey"),
    lambda d: d.update(verdict="PASS"),
])
def test_a_bundle_that_is_not_from_pc3_for_this_sha_meets_nothing(on_site, change):
    judge, document = on_site
    assert any(met for _value, met in judge()[0].values())
    change(document)
    rows, result = judge()
    assert not any(met for _value, met in rows.values()) and result["lines"]["acceptance"] == "FAIL"


SITE_ITEM = "five-node-full-journey"


def test_an_on_site_pass_counts_only_when_its_raw_files_give_the_same_answer_again(on_site):
    judge, _document = on_site
    document = s12.bundle(s12.statuses(**{SITE_ITEM: "PASS", "pitr-configuration-possible": "PASS"}))
    row = document["items"][SITE_ITEM]
    held = (verdict.NOT_REPEATED, False)
    assert judge(document)[0][SITE_ITEM] == held  # nobody gave the raw files
    assert judge(document, again={})[0][SITE_ITEM] == held
    assert judge(document, again={SITE_ITEM: {"status": "FAIL", "reason": "x"}})[0][SITE_ITEM] == held
    assert judge(document, again={SITE_ITEM: {**row, "rawSha256": "0" * 64}})[0][SITE_ITEM] == held
    rows = judge(document, again={SITE_ITEM: dict(row)})[0]
    assert rows[SITE_ITEM] == ("PASS", True) and rows["pitr-configuration-possible"] == ("PASS", True)


def test_the_bundles_own_verdict_is_held_with_its_on_site_items(on_site):
    judge, _document = on_site
    document = s12.bundle(dict.fromkeys(s12.statuses(), "PASS"), "PASS")
    again = {name: document["items"][name] for name in s12.shape.ON_SITE}
    assert judge(document, again=again)[0]["verdict"] == ("PASS", True)
    again.pop(SITE_ITEM)
    rows = judge(document, again=again)[0]
    assert rows["verdict"] == (verdict.NOT_REPEATED, False)


def test_a_refused_bundle_repeats_nothing_it_says(on_site):
    judge, document = on_site
    private = "account@192.0.2.7"
    for change in (lambda d: d["items"][SITE_ITEM].update(source=private), lambda d: d["items"]["offer-agreement"].update(source=private),
                   lambda d: d["provenance"].update(commit_sha=private), lambda d: d["items"].update({private: {}}), lambda d: d.update(verdict=private)):
        changed = json.loads(json.dumps(document))
        change(changed)
        rows, result = judge(changed)
        assert not any(met for _value, met in rows.values())
        assert private not in json.dumps(result, ensure_ascii=False) + verdict.markdown(result)


def test_the_command_judges_the_raw_files_itself(on_site, saved, monkeypatch, tmp_path):
    judge, _document = on_site
    document = s12.bundle(s12.statuses(**{SITE_ITEM: "PASS"}))
    judge(document)
    folder, asked = tmp_path / "bundle", []
    folder.mkdir()
    (folder / "s12-acceptance-site.json").write_text(json.dumps(document), encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps(saved.policy), encoding="utf-8")
    import collect_s12_acceptance_evidence as collector

    def once_more(args, sha):
        asked.append((args.on_site_evidence, args.release_manifest, args.tenant, args.readiness_dsn_env, sha))
        return {SITE_ITEM: dict(document["items"][SITE_ITEM])}
    monkeypatch.setattr(collector, "judge_on_site", once_more)
    common = ["judge", "--sha", SHA, "--out", str(saved.folder), "--policy", str(policy), "--on-site", str(folder)]

    def value():
        rows = json.loads((saved.folder / "verdict.json").read_text(encoding="utf-8"))["acceptance"]
        return next(row["value"] for row in rows if row["field"] == f"items.{SITE_ITEM}.status")
    verdict.main(common)
    assert value() == verdict.NOT_REPEATED and not asked
    verdict.main([*common, "--on-site-evidence", str(tmp_path), "--release-manifest", str(policy), "--tenant", "t-private"])
    assert value() == "PASS" and asked == [(tmp_path, policy, "t-private", "INV_READINESS_DSN", SHA)]
    assert "t-private" not in (saved.folder / "verdict.json").read_text(encoding="utf-8")


def test_two_pc3_bundles_are_not_chosen_between(on_site):
    judge, document = on_site
    judge()
    assert not any(met for _value, met in judge(name="s12-acceptance-second.json")[0].values())


# ---- how the workflows start

WORKFLOW = {"on": {"push": {"branches": ["release"]}}, "jobs": {"job": {"steps": []}}}


def begin(document, start=None, registered=None, **entry):
    policy = {"branch": "release", "runs": [{"workflow": "a.yml", "start": start or [{"event": "push"}], **entry}]}
    return verdict.starts(policy, {"a.yml": document} if document else {}, registered)[1]


def test_what_keeps_a_workflow_from_starting():
    dispatch = [{"event": "workflow_dispatch"}]
    assert begin(WORKFLOW) == []
    assert begin(None) and begin({**WORKFLOW, "on": {"push": {"branches": ["other"]}}})
    assert begin({**WORKFLOW, "on": {"push": {"branches": ["rel*"], "paths": ["a"]}}})
    assert begin(WORKFLOW, dispatch)
    manual = {**WORKFLOW, "on": {"workflow_dispatch": {"inputs": {"sha": {"required": True}}}}}
    assert begin(manual, dispatch) and begin(manual, [{**dispatch[0], "inputs": {"sha": "x", "more": "y"}}])
    given = [{**dispatch[0], "inputs": {"sha": "x"}}]
    assert begin(manual, given) == [] == begin(manual, given, {"a.yml": "active"})
    assert begin(manual, given, {}) and begin(manual, given, {"a.yml": "disabled_manually"})


def test_a_condition_or_a_shared_group_that_drops_the_release_branch():
    named = "contains(fromJSON('[\"refs/heads/other\"]'), github.ref)"
    assert begin({**WORKFLOW, "jobs": {"job": {"if": named, "steps": []}}})
    assert begin({**WORKFLOW, "jobs": {"job": {"if": named.replace("other", "release"), "steps": []}}}) == []
    assert begin({**WORKFLOW, "jobs": {"job": {"steps": [{"name": "s", "if": "github.ref_name == 'other'"}]}}})
    group = {**WORKFLOW, "concurrency": {"group": "same-${{ github.ref }}"}}
    policy = {"branch": "release", "runs": [{"workflow": name, "start": [{"event": "push"}]} for name in ("a.yml", "b.yml")]}
    assert verdict.starts(policy, {"a.yml": group, "b.yml": group})[1]
    own = {**WORKFLOW, "concurrency": {"group": "${{ github.workflow }}-${{ github.ref }}"}}
    assert verdict.starts(policy, {"a.yml": {**own, "name": "A"}, "b.yml": {**own, "name": "B"}})[1] == []


def test_every_workflow_of_this_tree_starts_on_the_release_branch():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    here = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in (ROOT / ".github/workflows").glob("*.yml")}
    policy["runs"] = [entry for entry in policy["runs"] if entry["workflow"] in here]
    rows, problems = verdict.starts(policy, here)
    assert problems == [] and "gh workflow run core.yml" in verdict.starts_markdown(rows, problems, policy["branch"])
    assert all(entry["start"] or entry.get("optional") for entry in policy["runs"])


def test_the_policy_lists_every_workflow_and_gives_every_exception_a_reason():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    listed = {entry["workflow"] for entry in policy["runs"]}
    assert {path.name for path in (ROOT / ".github/workflows").glob("*.yml")} <= listed
    assert all(item["reason"].strip() for item in policy["exceptions"] + policy["requiredTests"])
    assert {"ac11-aggregate.yml", "s12-acceptance-evidence.yml", "s08-buildkit-reference.yml"} <= listed


def _s05_evidence(saved, bounded=True):
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry = next(row for row in policy["runs"] if row["workflow"] == "s05-legacy-staircase.yml")
    summary = next(row for row in entry["reports"] if row["file"] == r"s05-legacy-staircase-summary\.json")
    assert summary["job"] == "s05-legacy-staircase"
    saved.policy["runs"][0]["reports"].append(dict(summary, job="suite"))
    evaluation = {} if bounded is None else {"fiftyRepeatedAndBounded": bounded}
    saved.put(1, "s05-legacy-staircase-summary.json", {"measurementComplete": True, "evaluation": evaluation})
    for ordinal in (1, 2, 3):
        saved.put(1, f"legacy-c50-{ordinal}.json", {
            "codeSHA": SHA, "concurrency": 50, "requestCount": 50, "roundsRequested": 2,
            "benchmarkComplete": True, "deterministicExplainAndSnapshot": True,
            "snapshotIdStableOnIdempotentReplay": True, "uniqueFencingTokens": True, "noOverbooking": True,
            "rounds": [{"name": f"round-{i}", "successCount": 50, "failureCount": 0, "p95AllMs": 2000,
                        "samples": [{"requestIndex": j, "status": "success", "latencyMs": 2000 if j < 48 else 2100}
                                    for j in range(50)]} for i in (1, 2)],
        })


@pytest.mark.parametrize("bounded,expected", [(True, "PASS"), (False, "FAIL"), (None, "FAIL")])
def test_s05_measurement_alone_does_not_prove_repeated_placement(saved, bounded, expected):
    _s05_evidence(saved, bounded)
    assert saved.judge()["verdict"] == expected


@pytest.mark.parametrize("ordinal", [1, 2, 3])
@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("reported,observed", [(2000.0001, 2000.0001), (2000, 2000.0001), (2000.0001, 2000)])
def test_s05_green_summary_cannot_cover_an_overrun(saved, ordinal, index, reported, observed):
    _s05_evidence(saved)
    path = saved.folder / f"artifacts/1/evidence/legacy-c50-{ordinal}.json"
    doc = json.loads(path.read_text())
    doc["rounds"][index]["p95AllMs"] = reported
    doc["rounds"][index]["samples"][0]["latencyMs"] = observed
    saved.put(1, path.name, doc)
    assert saved.judge()["verdict"] == "FAIL"


def test_s05_rejects_missing_wave(saved):
    _s05_evidence(saved)
    (saved.folder / "artifacts/1/evidence/legacy-c50-3.json").unlink()
    assert saved.judge()["verdict"] == "FAIL"


def test_supplement_requires_every_scenario_and_its_own_artifacts():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    workflow = "supplement-screen.yml"
    entry = next(row for row in policy["runs"] if row["workflow"] == workflow)
    spec = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    cases = spec["jobs"]["screen-proof"]["strategy"]["matrix"]["scenario"]
    assert set(cases) == {"timeout", "repair", "control", "quarantine", "revoked", "upload"}
    assert any(row["test"] == r"tests\.integration\.test_supplement_screen::test_supplement_screen"
               for row in policy["requiredTests"])
    for case in cases:
        artifact = "supplement-screen-" + case
        assert {"name": f"Supplement screen ({case})", "minimumPassed": 1} in entry["jobs"]
        assert {"job": f"Supplement screen ({case})", "artifact": artifact, "file": r"journey\.xml", "minimumPassed": 1,
                "tests": {"tests.integration.test_supplement_screen": ["test_supplement_screen"]},
                "properties": {"scenario": case}} in entry["junit"]
        report = next(row for row in entry["reports"] if row["artifact"] == artifact)
        assert report["job"] == f"Supplement screen ({case})"
        assert report["pass"] == {"scenario": [case], f"checks.{case}.status": ["PASS"], "status": ["PASS"]}


def _journey():
    """The journey workflow as written: its screen cases, its disconnect cases and its policy entry."""
    workflow = "next-core-resume-journey.yml"
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    jobs = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
    return (policy, next(row for row in policy["runs"] if row["workflow"] == workflow),
            *(jobs[name]["strategy"]["matrix"]["include"] for name in ("screen-journeys", "disconnect-matrix")))


def _screen_tests():
    return [test for case in _journey()[2] for test in case["tests"].split()]


def test_every_screen_case_has_its_job_junit_and_required_tests():
    policy, entry, screens, cuts = _journey()
    wanted = [(case["name"], case["artifact"], r"journey\.xml", len(case["tests"].split())) for case in screens]
    wanted += [(f"Node Disconnect Resume ({case['label']})", "release-disconnect-" + case["label"],
                rf"disconnect\-{case['duration']}s\.xml", 1) for case in cuts]
    assert entry["jobs"] == [{"name": name, "minimumPassed": count} for name, _, _, count in wanted]
    assert list(map(rule, entry["junit"])) == [{"file": file, "minimumPassed": count, "artifact": artifact, "job": name}
                                               for name, artifact, file, count in wanted]
    # Each file holds exactly the tests that the workflow gives to that case, or the cut that it asks for.
    for case, row in zip(screens, entry["junit"]):
        named = [f"{where.replace('.', '/')}.py::{test}" for where, tests in row["tests"].items() for test in tests]
        assert sorted(named) == sorted(case["tests"].split()) and "properties" not in row
    for case, row in zip(cuts, entry["junit"][len(screens):], strict=True):
        assert row["tests"] == {"tests.integration.test_resume_disconnect_matrix": ["test_resume_disconnect_durations_matrix"]}
        assert row["properties"] == {"case": case["label"]}
    for test in _screen_tests():
        name = test.replace("/", ".").replace(".py::", "::")
        assert sum(bool(re.fullmatch(row["test"], name)) for row in policy["requiredTests"]) == 1, name
    for case in cuts:
        report = next(row for row in entry["reports"] if row["artifact"] == "release-disconnect-" + case["label"])
        assert report["job"] == f"Node Disconnect Resume ({case['label']})"
        assert report["pass"]["status"] == report["pass"][f"cases.{case['duration']}s.status"] == ["PASS"]
        assert report["pass"].get("scenario", [""]) == [case["scenario"]]


def test_no_screen_test_file_holds_a_test_that_no_case_runs():
    run_here = {test.split("::")[0]: set() for test in _screen_tests()}
    for test in _screen_tests():
        path, name = test.split("::")
        run_here[path].add(name.split("[")[0])
    for path, names in run_here.items():
        tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
        assert {node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name.startswith("test_")} == names, path
    # Core skips these files, so the collection report must leave each of them to this workflow.
    # It collects only test_*.py. A file with another name is never in its report and would be stale there.
    left = [row["filesRunElsewhere"] for run in _journey()[0]["runs"] for row in run.get("reports", [])
            if "filesRunElsewhere" in row]
    assert len(left) == 1
    assert {path for path, where in left[0].items() if where == "next-core-resume-journey.yml"} == {
        *(path for path in run_here if Path(path).name.startswith("test_")), "tests/integration/test_resume_disconnect_matrix.py"}


@pytest.mark.parametrize("state,expected", [("passed", "PASS"), ("skipped", "FAIL"), ("absent", "FAIL")])
def test_each_new_screen_test_must_pass(saved, state, expected):
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    names = [test.replace("/", ".").replace(".py::", "::") for test in _screen_tests()]
    names += ["tests.integration." + name for name in (
        "test_screen_actions::test_cancel_overlap_and_capacity", "test_fabric_screen_proof::test_fabric_and_run_record_screen",
        "test_resume_disconnect_matrix::test_resume_disconnect_durations_matrix")]
    for name in names:
        saved.policy["requiredTests"] = [row for row in policy["requiredTests"] if re.fullmatch(row["test"], name)]
        assert len(saved.policy["requiredTests"]) == 1, name
        module, case = name.split("::")
        inner = {"passed": "", "skipped": '<skipped message="Explicit browser test opt-in required"/>'}.get(state)
        saved.put(2, "screen.xml", "<testsuite>" + (
            f'<testcase classname="{module}" name="{case}">{inner}</testcase>' if inner is not None else "") + "</testsuite>")
        saved.log(2, LIVE if state != "skipped" else LIVE.replace("1 passed", "1 passed, 1 skipped"))
        assert saved.judge()["verdict"] == expected, name


@pytest.mark.parametrize("current,expected", [("PASS", "PASS"), ("FAIL", "FAIL"), (None, "FAIL")])
def test_supplement_needs_overall_pass_from_selected_job_run(saved, current, expected):
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry = next(row for row in policy["runs"] if row["workflow"] == "supplement-screen.yml")
    report = next(row for row in entry["reports"] if row["title"] == "upload")
    # The first run still supplies another job, so its old upload evidence is visible to the workflow.
    saved.policy["runs"][0]["jobs"].append({"name": report["job"]})
    saved.policy["runs"][0]["reports"].append(report)
    saved.runs.append(run(3, "suite.yml", report["job"]))
    saved.log(3, LIVE)
    for number, status in [(1, "PASS"), (3, current)]:
        if status is None:
            continue
        path = saved.folder / f"artifacts/{number}/supplement-screen-upload/journey-report.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"status": status, "scenario": "upload", "checks": {"upload": {"status": "PASS"}}}))
    assert saved.judge()["verdict"] == expected


@pytest.mark.parametrize("current", [True, False])
def test_supplement_junit_must_also_come_from_selected_job_run(saved, current):
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry = next(row for row in policy["runs"] if row["workflow"] == "supplement-screen.yml")
    junit = next(row for row in entry["junit"] if row["artifact"] == "supplement-screen-upload")
    saved.policy["runs"][0]["jobs"].append({"name": junit["job"]})
    saved.policy["runs"][0]["junit"].append(junit)
    saved.runs.append(run(3, "suite.yml", junit["job"]))
    saved.log(3, LIVE)
    for number in ([1, 3] if current else [1]):
        path = saved.folder / f"artifacts/{number}/supplement-screen-upload/journey.xml"
        path.parent.mkdir(parents=True)
        path.write_text(written(junit))
    assert saved.judge()["verdict"] == ("PASS" if current else "FAIL")


def test_lan_observe_requires_the_silent_node_case_even_when_other_node_tests_pass(saved):
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    name = r"tests\.integration\.test_node_control::test_lan_silent_node_ac07"
    required = next(row for row in policy["requiredTests"] if row["test"] == name)
    saved.policy["requiredTests"] = [required]
    for case, expected in [("test_lan_silent_node_ac07_other", "FAIL"), ("test_lan_silent_node_ac07", "PASS")]:
        saved.put(2, "node.xml", f'<testsuite><testcase classname="tests.integration.test_node_control" name="{case}"/></testsuite>')
        assert saved.judge()["verdict"] == expected

def test_pc3_start_order_requires_its_own_job_artifact_and_test_name():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry = next(row for row in policy["runs"] if row["workflow"] == "release-only-rehearsal.yml")
    assert {"name": "start-order"} in entry["jobs"]
    assert {
        "job": "start-order",
        "artifact": "pc3-start-order-junit",
        "file": r"pc3\-start\-order\.xml",
        "minimumPassed": 1,
    } in map(rule, entry["junit"])
    assert r"tests\.integration\.pc3_release_rehearsal::test_pc3_start_order" in {
        row["test"] for row in policy["requiredTests"]
    }


def test_each_rollback_path_requires_its_own_job_and_junit():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    entry = next(row for row in policy["runs"] if row["workflow"] == "release-only-rehearsal.yml")
    for job in ("failed-upgrade", "failed-upgrade-retry"):
        assert {"name": job} in entry["jobs"]
        assert {"job": job, "artifact": "pc3-" + job, "file": r"failed\-upgrade\.xml",
                "minimumPassed": 1} in map(rule, entry["junit"])
    assert r"tests\.integration\.pc3_release_rehearsal::test_failed_upgrade" in {
        row["test"] for row in policy["requiredTests"]
    }


# ---- what each JUnit file holds

def written(row):
    """A JUnit file that holds exactly what this entry of the policy names."""
    root = ET.Element("testsuite")
    for name, value in row.get("properties", {}).items():
        ET.SubElement(ET.SubElement(root, "properties"), "property", name=name, value=value)
    for where, tests in row["tests"].items():
        for test in tests:
            ET.SubElement(root, "testcase", classname=where, name=test)
    return ET.tostring(root, encoding="unicode")


def _shipped_junit():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    return policy, [(entry, row) for entry in policy["runs"] for row in entry.get("junit", [])]


@pytest.fixture
def journeys(saved):
    """The shipped entries of some workflows, each with the files that its jobs write."""
    saved.exact = True
    saved.put(1, "suite.xml", '<testsuite><testcase classname="tests.a" name="one"/></testsuite>')
    saved.policy["runs"][0]["junit"][0]["tests"] = {"tests.a": ["one"]}
    saved.log(1, "2026-01-01T00:00:00.0Z 2 passed in 1.00s\n")

    def use(workflow):
        entry = copy.deepcopy(next(row for row in _shipped_junit()[0]["runs"] if row["workflow"] == workflow))
        rows = [row for row in entry["junit"] if "job" in row]
        saved.policy["runs"].append({"title": workflow, "workflow": workflow, "junit": rows,
                                     "jobs": [{"name": job} for job in dict.fromkeys(row["job"] for row in rows)]})
        one = run(3, workflow, "-")
        one["jobs"] = [dict(one["jobs"][0], id=300 + number, name=job["name"])
                       for number, job in enumerate(saved.policy["runs"][-1]["jobs"])]
        saved.runs.append(one)
        paths = []
        for job in one["jobs"]:
            (saved.folder / "logs" / f"{job['id']}.log").write_text("1 passed in 1.00s\n", encoding="utf-8")
        for row in rows:
            path = saved.folder / "artifacts/3" / row["artifact"] / row.get("folder", ".") / row["file"].replace("\\", "")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(written(row), encoding="utf-8")
            paths.append(path)
        return paths
    return use


def test_two_results_that_changed_places_fail(saved, journeys):
    """Names, counts and hashes are right, and every test passed somewhere; only the places are wrong."""
    paths = {path.parent.name: path for path in journeys("next-core-resume-journey.yml")}
    assert saved.problems() == []
    fresh, cut = paths["fresh-journey"], paths["node-cut-short"]
    first, second = fresh.read_bytes(), cut.read_bytes()
    fresh.write_bytes(second)
    cut.write_bytes(first)
    workflow = "next-core-resume-journey.yml / "
    assert set(saved.problems()) == {("content", workflow + "fresh-journey / journey.xml"), ("content", workflow + "node-cut-short / journey.xml")}


@pytest.mark.parametrize("workflow", ["next-core-resume-journey.yml", "supplement-screen.yml", "fabric-screen-proof.yml",
                                      "release-only-rehearsal.yml", "post-overlap-attempts.yml", "node-restore-rebind.yml"])
def test_any_two_cases_of_a_workflow_that_changed_places_fail(saved, journeys, workflow):
    paths = journeys(workflow)
    assert saved.problems() == []
    content = [path.read_bytes() for path in paths]
    for first in range(len(paths)):
        second = (first + 1) % len(paths)
        paths[first].write_bytes(content[second])
        paths[second].write_bytes(content[first])
        assert len([kind for kind, _ in saved.problems() if kind == "content"]) >= 2, (paths[first], paths[second])
        paths[first].write_bytes(content[first])
        paths[second].write_bytes(content[second])


@pytest.mark.parametrize("change", ["missing", "added", "repeated", "renamed", "parameter", "module", "case", "no case"])
def test_a_junit_file_holds_exactly_its_own_tests(saved, change):
    saved.exact = True
    row = saved.policy["runs"][0]["junit"][0]
    row.update(tests={"tests.a": ["one[x-1]", "other"]}, properties={"scenario": "upload"})
    saved.log(1, "2026-01-01T00:00:00.0Z 2 passed in 1.00s\n")
    saved.put(1, "suite.xml", written(row))
    assert saved.problems() == []
    text = written(row)
    extra = '<testcase classname="tests.a" name="{}"/></testsuite>'
    saved.put(1, "suite.xml", {
        "missing": written(dict(row, tests={"tests.a": ["one[x-1]"]})), "added": text.replace("</testsuite>", extra.format("new")),
        "repeated": text.replace("</testsuite>", extra.format("other")), "renamed": text.replace('"other"', '"another"'),
        "parameter": text.replace("x-1", "x-2"), "module": text.replace("tests.a", "tests.live"),
        "case": text.replace("upload", "timeout"), "no case": written(dict(row, properties={}))}[change])
    found = [problem for problem in saved.problems() if problem[0] != "test file"]  # a file nobody ran is one more
    assert found == [("content", "suite.yml / evidence / suite.xml")] * (2 if change in ("renamed", "parameter", "module") else 1)


@pytest.mark.parametrize("name", ["journey.xml", "journey-report.json"])
def test_a_second_copy_or_another_place_of_a_result_fails(saved, journeys, name):
    """An exact copy has the right tests and the right case, and still nobody knows which job wrote it."""
    workflow = "supplement-screen.yml"
    paths = journeys(workflow)
    entry = next(row for row in _shipped_junit()[0]["runs"] if row["workflow"] == workflow)
    saved.policy["runs"][-1]["reports"] = entry["reports"]
    for path in paths:
        case = path.parent.name.rpartition("-")[2]
        (path.parent / "journey-report.json").write_text(json.dumps(
            {"scenario": case, "status": "PASS", "checks": {case: {"status": "PASS"}}}), encoding="utf-8")
    assert saved.problems() == []
    original = paths[0].parent / name
    extra = original.parent / "extra" / name
    extra.parent.mkdir()
    shutil.copy(original, extra)
    found = saved.judge()["problems"]
    kind = "count" if name.endswith(".xml") else "report"
    assert {problem["kind"] for problem in found} == {kind}
    assert any("holds 2 of them, exactly 1 allowed" in problem["detail"] for problem in found)
    original.unlink()
    found = saved.judge()["problems"]
    assert [problem["kind"] for problem in found] == [kind] and "is not where its job writes it" in found[0]["detail"]


def test_core_copies_and_entries_of_several_files_are_told_from_an_extra_copy(saved):
    saved.exact = True
    core = saved.policy["runs"][0]
    core["split"] = {**SPLIT, "part": "part-", "parts": 1, "junit": "suite.xml"}
    early = {"file": r"early\.xml", "minimumPassed": 1, "folder": "own", "tests": {"tests.live": ["two"]}}
    core["junit"] = [dict(early, artifact="joined"), dict(early, artifact="before"),
                     {"file": r"wave-\d\.xml", "artifact": "before", "count": 2, "minimumPassed": 1, "tests": {"tests.a": ["one"]}}]
    root = saved.folder / "artifacts/1"
    (root / "evidence/suite.xml").unlink()

    def put(name, text):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    nodes = ["tests/a.py::one", "tests/live.py::two"]
    for name in ("part-0/suite.xml", "joined/suite.xml"):
        put(name, suite(nodes))
    put("part-0/collection.json", json.dumps(nodes))
    for name in ("before/own/early.xml", "joined/own/early.xml"):
        put(name, suite(nodes[1:]))
    for name in ("before/wave-1.xml", "before/wave-2.xml"):
        put(name, suite(nodes[:1]))
    saved.log(1, "2026-01-01T00:00:00.0Z 9 passed in 1.00s\n")
    assert saved.problems() == []
    for name, text in (("joined/extra/early.xml", suite(nodes[1:])), ("joined/extra/suite.xml", suite(nodes)),
                       ("part-0/extra/suite.xml", suite(nodes)), ("before/wave-3.xml", suite(nodes[:1]))):
        put(name, text)
        assert saved.problems(), name
        (root / name).unlink()
    assert saved.problems() == []


def test_a_junit_file_that_the_policy_does_not_describe_fails(saved):
    saved.exact = True
    assert saved.problems() == []
    saved.put(2, "more.xml", '<testsuite><testcase classname="tests.a" name="one"/></testsuite>')
    assert saved.problems() == [("unlisted", "live.yml / evidence / more.xml")]
    saved.policy["runs"][1]["junit"] = [{"file": r".*\.xml", "minimumPassed": 1, "tests": {"tests.a": ["one"]}}] * 2
    assert saved.problems() == [("unlisted", "live.yml / evidence / more.xml")]


def test_a_whole_suite_is_compared_with_what_the_other_suite_collected(saved):
    saved.exact = True
    saved.files += ["tests/b.py", "tests/left.py", "tests/own.py"]
    core = saved.policy["runs"][0]
    core["split"] = {**SPLIT, "part": "part-", "parts": 1, "junit": "suite.xml"}
    core["junit"] = [{"file": r"own\.xml", "minimumPassed": 1, "tests": {"tests.own": ["alone"]}}]
    core["reports"][0]["filesRunIn"] = {"leftToCore": "suite.yml"}
    saved.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "leftToCore": ["tests/left.py"]})
    saved.put(1, "own.xml", suite(["tests/own.py::alone"]))
    (saved.folder / "artifacts/1/evidence/suite.xml").unlink()
    nodes = ["tests/a.py::one", "tests/b.py::Group::case[1]", "tests/left.py::node", "tests/live.py::two"]
    for name, text in (("part-0/suite.xml", suite(nodes)), ("joined/suite.xml", suite(nodes)), ("part-0/collection.json", json.dumps(nodes))):
        path = saved.folder / "artifacts/1" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    saved.log(1, "2026-01-01T00:00:00.0Z 9 passed in 1.00s\n")
    saved.policy["runs"][1]["junit"] = [{"file": r"whole\.xml", "minimumPassed": 1,
                                         "collectedBy": {"workflow": "suite.yml", "without": ["tests/live.py"]}}]
    whole = ["tests/a.py::one", "tests/b.py::Group::case[1]", "tests/own.py::alone"]
    saved.put(2, "whole.xml", suite(whole))
    assert saved.problems() == []
    for wrong in (whole[:2], [*whole, nodes[2]], [*whole, whole[0]], ["tests/a.py::one", "tests/b.py::Group::case[2]", whole[2]]):
        saved.put(2, "whole.xml", suite(wrong))
        assert {kind for kind, _ in saved.problems()} == {"content"}, wrong
    saved.put(2, "whole.xml", suite(whole))
    saved.files.append("tests/unknown.py")
    assert ("content", "live.yml / evidence / whole.xml") in saved.problems()


#: Test files of which a job runs only the tests that its command names.
PARTLY_RUN = {"tests/integration/" + name for name in (
    "test_account_only.py", "test_business_journeys.py", "test_business_start_real_pg.py", "test_dispatch_node.py", "test_workspace_start.py",
)} | {"tests/" + name for name in (
    "test_check_kernel_docker_hygiene.py", "test_cli_adapters.py", "test_intranet_pki.py", "test_lan_pilot_multinode.py",
    "test_node_writer_evidence.py", "test_single_founding_issuance.py")}


def test_the_policy_says_what_every_junit_file_holds():
    """A test that is added to or removed from a listed file has to be added here too, before a long release run."""
    _, rows = _shipped_junit()
    listed, here = {}, {".github/workflows/" + path.name for path in (ROOT / ".github/workflows").glob("*.yml")}
    for entry, row in rows:
        subject = f"{entry['workflow']} / {row['file']}"
        assert ".github/workflows/" + entry["workflow"] in here, subject
        if "split" in entry and row["file"] == re.escape(entry["split"]["junit"]).replace(r"\-", "-"):
            continue  # the joined copy of the parts
        assert ("tests" in row) != ("collectedBy" in row), subject
        for where, tests in row.get("tests", {}).items():
            assert tests and len(set(tests)) == len(tests), subject
            for at, inner in ((where, ""), (where.rpartition(".")[0], where.rpartition(".")[2])):
                path = at.replace(".", "/") + ".py"
                if at.startswith("tests.") and (ROOT / path).is_file():
                    listed.setdefault(path, set()).update((inner, test.split("[")[0]) for test in tests)
                    break
            else:
                assert not where.startswith("tests."), f"{subject}: {where} is no test file"
        assert row["minimumPassed"] >= sum(map(len, row.get("tests", {}).values())) - (entry["workflow"] == "ac11-accessibility-e2e.yml")
    assert len(listed) > 60
    partly = set()
    for path, names in listed.items():
        body = ast.parse((ROOT / path).read_text(encoding="utf-8-sig")).body
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        there = {("", node.name) for node in body if isinstance(node, functions) and node.name.startswith("test_")}
        there |= {(node.name, inner.name) for node in body if isinstance(node, ast.ClassDef) and node.name.startswith("Test")
                  for inner in node.body if isinstance(inner, functions) and inner.name.startswith("test_")}
        assert names <= there, f"{path} no longer holds {sorted(names - there)}"
        if names != there:
            partly.add(path)
    assert partly == PARTLY_RUN


def test_jobs_that_run_the_same_tests_with_other_settings_are_told_apart():
    """Equal names need something else in the file: the case that the test itself wrote down."""
    _, rows = _shipped_junit()
    same = {}
    for entry, row in rows:
        if "tests" in row and entry["workflow"] != "core.yml":  # Core copies its own early results, unchanged
            key = (entry["workflow"], json.dumps(row["tests"], sort_keys=True))
            same.setdefault(key, []).append(json.dumps(row.get("properties"), sort_keys=True))
    assert all(len(set(cases)) == len(cases) for cases in same.values()), [key for key, cases in same.items() if len(set(cases)) != len(cases)]


def test_json_reports_of_sibling_cases_name_their_case():
    """The same file name in several artifacts, or the same verdict in several files, needs a field that differs."""
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    for workflow in ("supplement-screen.yml", "fabric-screen-proof.yml", "next-core-resume-journey.yml", "node-five-fleet-harness.yml", "frontend.yml"):
        entry = next(row for row in policy["runs"] if row["workflow"] == workflow)
        accepted = [json.dumps(row["pass"], sort_keys=True) for row in entry["reports"]]
        assert len(set(accepted)) == len(accepted), workflow
    # The polling time is what the workflow gives to each of the two screen cases that both end in PASS.
    text = (ROOT / ".github/workflows/frontend.yml").read_text(encoding="utf-8")
    for case, seconds in (("normal", 6), ("transient-error", 12)):
        assert f"--scenario {case} --poll-duration {seconds} --report-path artifacts/five-node-browser-acceptance/{case}-result.json" in text
