"""The release verdict must fail on everything that is not an observed pass."""

import copy
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import collect_release_verdict as verdict  # noqa: E402

SHA = "a" * 40
POLICY = {
    "repository": "example/repo", "artifactsNotRead": [], "limitations": ["synthetic"], "requiredTests": [],
    "runs": [
        {"title": "Suite", "workflow": "suite.yml", "jobs": [{"name": "suite", "minimumPassed": 2}],
         "reports": [{"title": "report", "file": r"report\.json", "pass": {"verdict": ["PASS"], "unmeasured": [[]]}}],
         "junit": [{"file": r"suite\.xml", "minimumPassed": 1}]},
        {"title": "Live", "workflow": "live.yml", "jobs": [{"name": "live"}]},
    ],
    "provenByJob": [{"test": r"tests\.live::.*", "job": "live.yml / live", "minimumPassed": 1}],
    "exceptions": [],
}


def run(number, workflow, job, conclusion="success", steps=(), created="2026-01-01T00:00:00Z"):
    return {"id": number, "workflow": workflow, "sha": SHA, "createdAt": created, "status": "completed", "conclusion": conclusion,
            "jobs": [{"id": number * 10, "name": job, "status": "completed", "conclusion": conclusion,
                      "steps": [{"name": n, "status": "completed", "conclusion": c} for n, c in steps]}]}


@pytest.fixture
def saved(tmp_path):
    class Saved:
        files = ["tests/a.py", "tests/live.py"]
        folder, runs, policy = tmp_path, [run(1, "suite.yml", "suite"), run(2, "live.yml", "live")], copy.deepcopy(POLICY)

        def put(self, number, name, content):
            path = tmp_path / "artifacts" / str(number) / "evidence" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

        def log(self, number, text):
            (tmp_path / "logs").mkdir(exist_ok=True)
            (tmp_path / "logs" / f"{number * 10}.log").write_text(text, encoding="utf-8")

        def judge(self):
            (tmp_path / "runs.json").write_text(json.dumps({"sha": SHA, "runs": self.runs, "testFiles": self.files}), encoding="utf-8")
            result = verdict.judge(SHA, tmp_path, self.policy)
            assert verdict.markdown(result).startswith("# ")
            return result

        def problems(self):
            return [(p["kind"], p["subject"]) for p in self.judge()["problems"]]

    value = Saved()
    value.put(1, "report.json", {"verdict": "PASS", "unmeasured": [], "codeSha": SHA})
    value.put(1, "suite.xml", '<testsuite><testcase classname="tests.a" name="one"/>'
              '<testcase classname="tests.live" name="two"><skipped message="needs a server"/></testcase></testsuite>')
    value.log(1, "2026-01-01T00:00:00.0Z 2 passed, 1 skipped in 1.00s\n")
    value.log(2, "2026-01-01T00:00:00.0Z 1 passed in 1.00s\n")
    return value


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


def test_too_few_tests_fail(saved):
    saved.log(1, "1 passed in 1.00s\n")
    assert saved.problems() == [("count", "suite.yml / suite")]
    saved.log(1, "2 passed in 1.00s\n")
    saved.policy["runs"][0]["junit"][0]["minimumPassed"] = 2
    assert saved.problems() == [("count", r"suite.yml / suite\.xml")]


def test_required_tests_and_go_tests_are_read_from_logs(saved):
    saved.policy["requiredTests"] = [{"test": "go::TestLive", "reason": "r"}]
    assert saved.problems() == [("required test", "go::TestLive")]
    saved.log(2, "1 passed in 1.00s\n--- PASS: TestLive (0.10s)\n")
    assert saved.problems() == []
    saved.log(2, "1 passed in 1.00s\n--- SKIP: TestLive (0.00s)\n")
    assert saved.problems() == [("required test", "go::TestLive"), ("test", "go::TestLive")]


def test_an_exception_is_exact_stays_listed_and_goes_stale(saved):
    saved.policy["provenByJob"] = []
    assert saved.problems() == [("test", "tests.live::two")]
    saved.policy["exceptions"] = [{"kind": "test", "subject": "tests.live::two", "value": "never ran", "reason": "no server"}]
    result = saved.judge()
    assert result["verdict"] == "PASS_WITH_EXCEPTIONS" and "no server" in verdict.markdown(result)
    saved.put(1, "suite.xml", '<testsuite><testcase classname="tests.live" name="two"><failure message="broke"/></testcase>'
              '<testcase classname="tests.a" name="one"/></testsuite>')
    assert saved.problems() == [("test", "tests.live::two"), ("stale exception", "tests.live::two")]


def test_jobs_and_verdict_reports_outside_the_policy_fail(saved):
    saved.runs.append(run(4, "new.yml", "job"))
    saved.put(1, "surprise.json", {"verdict": "PASS"})
    assert saved.problems() == [("unlisted", "new.yml / job"), ("unlisted", "suite.yml / surprise.json")]


def test_a_file_that_no_suite_collected_is_reported(saved):
    saved.files = [*saved.files, "tests/integration/test_silent.py"]
    assert saved.problems() == [("test file", "tests/integration/test_silent.py")]
    saved.policy["provenByJob"].append({"test": r"tests\.integration\.test_silent::.*", "job": "live.yml / live", "minimumPassed": 1})
    assert saved.problems() == []


def test_a_file_left_to_another_suite_must_have_run_there(saved):
    saved.policy["runs"][0]["reports"][0]["filesRunIn"] = {"left": "live.yml"}
    report = {"verdict": "PASS", "unmeasured": [], "left": ["tests/live.py"]}
    saved.put(1, "report.json", report)
    assert saved.problems() == [("test file", "tests/live.py")]
    # A pass in the suite that leaves the file out, or a skip in the other one, does not count.
    saved.put(1, "more.xml", '<testsuite><testcase classname="tests.live" name="two"/></testsuite>')
    saved.put(2, "live.xml", '<testsuite><testcase classname="tests.live" name="two"><skipped/></testcase></testsuite>')
    assert saved.problems() == [("test file", "tests/live.py")]
    saved.put(2, "live.xml", '<testsuite><testcase classname="tests.live.Case" name="two"/></testsuite>')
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


def test_the_policy_lists_every_workflow_and_gives_every_exception_a_reason():
    policy = json.loads(verdict.POLICY.read_text(encoding="utf-8"))
    listed = {entry["workflow"] for entry in policy["runs"]}
    assert {path.name for path in (ROOT / ".github/workflows").glob("*.yml")} <= listed
    assert all(item["reason"].strip() for item in policy["exceptions"] + policy["requiredTests"])
    assert {"ac11-aggregate.yml", "s12-acceptance-evidence.yml", "s08-buildkit-reference.yml"} <= listed
    jobs = {f"{entry['workflow']} / {job['name']}" for entry in policy["runs"] for job in entry["jobs"]}
    assert {item["job"] for item in policy["provenByJob"]} <= jobs
