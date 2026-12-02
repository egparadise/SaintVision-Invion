"""`tools/post_landing_verify.py` against a fake `gh`, so nothing is ever dispatched.

The runner is the seam. `FakeRunner` answers `git` and `gh` from a scripted world and
**records every command**, which is what lets these cases assert the two things that matter
most and that no amount of output inspection would show:

* that `gh workflow run` was **not** called when a run already exists at the landed SHA, and
* that it was not called at all when the ref has moved.

A test that only checked the verdict would pass for a tool that dispatched six runners and
then reported correctly. The command log is the assertion.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.post_landing_verify import (  # noqa: E402
    AXIS_EVIDENCE_LANES,
    CRITERIA,
    DEFAULT_REF,
    DISPATCH_EVENT,
    LANES,
    PRE_FLIGHT,
    REQUIRED,
    VerifyRefused,
    REF_EVENTS,
    build_evidence,
    dispatch_named,
    candidates_at_sha,
    commit_sha,
    judge_lane,
    main,
    expected_rows,
    new_correlation_id,
    parser,
    remote_tip,
    render_markdown,
    run,
    validate_evidence,
)

LANDED = "6fc0428b" + "1" * 32
PREVIOUS = "d9c53e1a" + "2" * 32
OTHER = "486dab3e" + "3" * 32
REF = "integration/all-agents-unified"


def jobs_of(lane, conclusion="success", gated="skipped"):
    """The job list GitHub would report for a lane, matrix legs included.

    Required jobs appear under the name GitHub reports (a job's `name:` when it sets one).
    A gated job appears too, as GitHub lists a skipped job: `gated` is its conclusion, and
    a lane-wide `skipped` skips it as well.
    """
    names = [name for job_id in lane["jobs"] for name in expected_rows(lane, job_id)]
    rows = [{"name": name, "conclusion": conclusion} for name in names]
    rows += [
        {"name": job_id, "conclusion": "skipped" if conclusion == "skipped" else gated}
        for job_id in lane.get("gatedJobs", {})
    ]
    return rows


class FakeRunner:
    """A scripted `git` and `gh`.

    `runs` maps a workflow file to the rows `gh run list` would print; `views` maps a run id
    to what `gh run view` would print. A dispatch appends a new row, so the "it appears
    after the dispatch" path is exercised rather than assumed.
    """

    def __init__(self, *, tip=LANDED, ancestor=True, known=(LANDED, PREVIOUS),
                 runs=None, views=None, dispatch_fails=(), ls_remote_fails=False,
                 dispatch_delay=0, rival_dispatch=(), rival_first=()):
        self.tip = tip
        self.ancestor = ancestor
        self.known = set(known)
        self.runs = {workflow: list(rows) for workflow, rows in (runs or {}).items()}
        self.views = dict(views or {})
        self.dispatch_fails = set(dispatch_fails)
        self.ls_remote_fails = ls_remote_fails
        #: When true the fake ignores `--branch`, so the tool's own check filters.
        self.unfiltered = False
        self.dispatch_delay = dispatch_delay
        #: Workflows where somebody else's dispatch lands at the same SHA alongside ours.
        self.rival_dispatch = set(rival_dispatch)
        #: Workflows where somebody else's dispatch run becomes visible *before* ours. This
        #: is the shape that defeats any rule based on watching the list.
        self.rival_first = set(rival_first)
        #: correlation ids this fake was dispatched with, per workflow.
        self.correlation_ids: dict[str, list[str]] = {}
        self._pending: dict[str, list] = {}
        self.commands: list[list[str]] = []
        self._next_id = 9_000

    # -- helpers for the cases -----------------------------------------------------
    def dispatches(self):
        return [c[3] for c in self.commands if c[:3] == ["gh", "workflow", "run"]]

    def ran(self, *prefix):
        return [c for c in self.commands if c[: len(prefix)] == list(prefix)]

    # -- the runner ---------------------------------------------------------------
    def __call__(self, args, timeout=None):
        args = list(args)
        self.commands.append(args)
        if args[0] == "git":
            return self._git(args)
        if args[0] == "gh":
            return self._gh(args)
        raise AssertionError(f"unexpected command: {args}")

    def _git(self, args):
        if args[1] == "cat-file":
            return (0, "") if args[3].split("^")[0] in self.known else (1, "")
        if args[1] == "merge-base":
            return (0, "") if self.ancestor else (1, "")
        if args[1] == "ls-remote":
            if self.ls_remote_fails:
                return 1, ""
            return 0, f"{self.tip}\trefs/heads/{args[3].removeprefix('refs/heads/')}\n"
        raise AssertionError(f"unexpected git: {args}")

    def _gh(self, args):
        if args[1:3] == ["workflow", "run"]:
            workflow = args[3]
            if workflow in self.dispatch_fails:
                return 1, ""
            given = [a for a in args if a.startswith("correlation_id=")]
            assert len(given) == 1, f"no correlation id was passed: {args}"
            correlation_id = given[0].split("=", 1)[1]
            assert correlation_id, "the correlation id was empty"
            self.correlation_ids.setdefault(workflow, []).append(correlation_id)
            if workflow in self.rival_first:
                # Somebody else's dispatch is registered first and is visible immediately;
                # ours follows a poll later. Any rule that binds "the candidate in this
                # poll" takes theirs.
                self._next_id += 1
                theirs = {
                    "databaseId": self._next_id, "headSha": self.tip, "headBranch": REF,
                    "displayTitle": "someone-elses-dispatch", "status": "completed",
                    "conclusion": "failure", "event": "workflow_dispatch",
                    "createdAt": "2026-10-01T01:59:00Z",
                }
                self.runs.setdefault(workflow, []).insert(0, theirs)
                self.views[theirs["databaseId"]] = {
                    "status": "completed", "conclusion": "failure", "headSha": self.tip,
                    "headBranch": REF, "event": "workflow_dispatch",
                    "displayTitle": "someone-elses-dispatch",
                    "jobs": jobs_of(next(i for i in LANES if i["workflow"] == workflow),
                                    "failure"),
                }
            self._next_id += 1
            row = {
                "databaseId": self._next_id, "headSha": self.tip,
                "headBranch": REF, "displayTitle": correlation_id,
                "status": "completed", "conclusion": "success",
                "event": "workflow_dispatch", "createdAt": "2026-10-01T02:00:00Z",
            }
            if workflow in self.rival_dispatch:
                # A second run carrying *our own* id -- only possible if an id were reused.
                self._next_id += 1
                rival = dict(row, databaseId=self._next_id)
                self.runs.setdefault(workflow, []).insert(0, rival)
                self.views[rival["databaseId"]] = {
                    "status": "completed", "conclusion": "failure", "headSha": self.tip,
                    "headBranch": REF, "event": "workflow_dispatch",
                    "jobs": jobs_of(next(i for i in LANES if i["workflow"] == workflow),
                                    "failure"),
                }
            if self.dispatch_delay:
                # GitHub creates the run a moment later, so the first listing does
                # not show it.
                self._pending[workflow] = [self.dispatch_delay, row]
            else:
                self.runs.setdefault(workflow, []).insert(0, row)
            lane = next(item for item in LANES if item["workflow"] == workflow)
            self.views[row["databaseId"]] = {
                "status": "completed", "conclusion": "success", "headSha": self.tip,
                "headBranch": REF, "event": "workflow_dispatch",
                "displayTitle": correlation_id, "jobs": jobs_of(lane),
            }
            return 0, ""
        if args[1:3] == ["run", "list"]:
            workflow = args[args.index("--workflow") + 1]
            waiting = self._pending.get(workflow)
            if waiting:
                waiting[0] -= 1
                if waiting[0] <= 0:
                    self.runs.setdefault(workflow, []).insert(0, waiting[1])
                    self._pending.pop(workflow)
            # `gh run list --branch` filters server side. The tool checks `headBranch`
            # again anyway, and `test_the_branch_is_checked_in_code_too` relies on this
            # fake NOT filtering when asked for one branch while rows name another.
            branch = args[args.index("--branch") + 1] if "--branch" in args else None
            rows = self.runs.get(workflow, [])
            if branch is not None and not self.unfiltered:
                rows = [r for r in rows if r.get("headBranch") == branch]
            return 0, json.dumps(rows)
        if args[1:3] == ["run", "view"]:
            return 0, json.dumps(self.views.get(int(args[3]), {}))
        raise AssertionError(f"unexpected gh: {args}")


def push_world(sha=LANDED, conclusion="success", *, skip=None, omit=None,
               branch=REF, event="push"):
    """Every lane with a completed run at `sha`, as a landing leaves things.

    `skip` names a lane whose jobs are reported `skipped`; `omit` names one whose required
    job is missing from the run altogether. `branch` and `event` are what make a run a run
    *of the ref*, so the cases below vary them.
    """
    runs, views, identifier = {}, {}, 1_000
    for lane in LANES:
        identifier += 1
        runs[lane["workflow"]] = [{
            "databaseId": identifier, "headSha": sha, "headBranch": branch,
            "displayTitle": "Merge PR into merge train",
            "status": "completed", "conclusion": "success", "event": event,
            "createdAt": "2026-10-01T01:00:00Z",
        }]
        listed = jobs_of(lane, "skipped" if skip == lane["key"] else conclusion)
        if omit == lane["key"]:
            listed = listed[1:] or [{"name": "unrelated", "conclusion": "success"}]
        views[identifier] = {
            "status": "completed", "conclusion": "success", "headSha": sha,
            "headBranch": branch, "event": event, "jobs": listed,
        }
    return runs, views


def options(**overrides):
    values = {
        "landed": LANDED, "previous": PREVIOUS, "ref": REF,
        "poll_seconds": 0, "deadline_seconds": 10, "always_dispatch": False,
    }
    values.update(overrides)
    return type("Options", (), values)()


def go(runner, **overrides):
    """A clock that advances one second per read.

    A frozen clock cannot reach a deadline, so `wait_for` would spin forever on a lane whose
    run never appears -- which is how this harness first hung.
    """
    ticks = iter(range(10_000))

    return run(
        options(**overrides), runner,
        sleep=lambda _s: None, now=lambda: float(next(ticks)),
    )


# --- the pass, and the dispatch that does not happen ------------------------------


def test_adopted_push_runs_pass_and_only_the_unpushed_lane_is_dispatched():
    """The landing's own runs are the evidence; only AC-11 needs starting.

    Five lanes trigger on push to integration, and those workflows set
    `cancel-in-progress: false` for that ref -- so dispatching them again would queue a
    second runner behind the first to learn the same thing.
    """
    runs, views = push_world()
    # AC-11 has no push trigger, so the landing left it with no run at this SHA.
    runs["ac11-security-scan.yml"] = []
    runner = FakeRunner(runs=runs, views=views)

    observations, facts = go(runner)

    assert {name: item["status"] for name, item in observations.items()} == {
        name: "MEASURED_PASS" for name in REQUIRED
    }
    assert runner.dispatches() == ["ac11-security-scan.yml"], (
        "a lane with a run at the landed SHA was dispatched again"
    )
    assert facts["adoptedWorkflows"] == sorted(
        lane["workflow"] for lane in LANES if lane["workflow"] != "ac11-security-scan.yml"
    )
    assert facts["dispatchedWorkflows"] == ["ac11-security-scan.yml"]


def test_always_dispatch_starts_every_lane():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    observations, facts = go(runner, always_dispatch=True)
    assert sorted(runner.dispatches()) == sorted(lane["workflow"] for lane in LANES)
    assert facts["adoptedWorkflows"] == []
    assert all(observations[lane["key"]]["status"] == "MEASURED_PASS" for lane in LANES)


# --- a skipped job is not a pass --------------------------------------------------


def test_a_skipped_required_job_fails_the_lane_although_the_run_is_green():
    """The run concluded `success`. The axis was not observed.

    This is the shape that let a "rollback verified" step pass without a rollback, so it is
    judged at the job level, not the run level.
    """
    runs, views = push_world(skip="core")
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    core = observations["core"]
    assert core["status"] == "MEASURED_FAIL"
    assert core["skippedJobs"] == ["core", "s01-storage-roundtrip"], (
        "the skipped jobs were not named, so the record would not say what went unobserved"
    )
    assert core["runId"], "the run that failed to observe the axis is not named"
    assert observations["backend"]["status"] == "MEASURED_PASS", "one lane took down another"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "None"])
def test_any_job_conclusion_other_than_success_fails_the_lane(conclusion):
    runs, views = push_world(conclusion=conclusion)
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    assert all(observations[lane["key"]]["status"] == "MEASURED_FAIL" for lane in LANES)


def test_a_missing_required_job_fails_the_lane():
    """A renamed or deleted job is not a green lane: the axis simply is not there."""
    runs, views = push_world(omit="securityCriticalHigh")
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    item = observations["securityCriticalHigh"]
    assert item["status"] == "MEASURED_FAIL"
    assert "security-critical-high" in item["missingJobs"]


def test_a_matrix_lane_needs_both_of_its_legs():
    """`backend` is two Python versions, and one of them passing is not the lane passing."""
    runs, views = push_world()
    identifier = next(iter(runs["backend.yml"]))["databaseId"]
    views[identifier]["jobs"] = [
        {"name": "backend (3.12)", "conclusion": "success"},
        {"name": "mlflow-live", "conclusion": "success"},
    ]
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    assert observations["backend"]["status"] == "MEASURED_FAIL"
    assert observations["backend"]["missingJobs"] == {
        "backend": {"expected": 2, "found": 1, "missing": ["backend (3.14)"]}
    }


# --- the pre-flight: nothing is dispatched when the question is wrong -------------


def test_a_moved_ref_dispatches_nothing():
    """The dispatch would describe another tree, so no CI time is spent at all."""
    runs, views = push_world(sha=LANDED)
    runner = FakeRunner(tip=OTHER, runs=runs, views=views)
    observations, facts = go(runner)
    assert observations["refIsAtLandedSha"]["status"] == "MEASURED_FAIL"
    assert observations["refIsAtLandedSha"]["refTipSha"] == OTHER
    assert runner.dispatches() == [], "a dispatch was sent for a ref that had moved"
    assert runner.ran("gh", "run", "list") == [], "runs were collected for the wrong tree"
    assert all(observations[lane["key"]]["status"] == "NOT_OBSERVED" for lane in LANES)
    assert facts["dispatchedWorkflows"] == []


def test_a_landing_that_is_not_a_fast_forward_dispatches_nothing():
    runner = FakeRunner(ancestor=False)
    observations, _ = go(runner)
    assert observations["landingWasFastForward"]["status"] == "MEASURED_FAIL"
    assert runner.dispatches() == []


def test_the_same_sha_twice_is_not_a_landing():
    runner = FakeRunner()
    observations, _ = go(runner, previous=LANDED)
    assert observations["landingWasFastForward"]["status"] == "MEASURED_FAIL"
    assert "nothing landed" in observations["landingWasFastForward"]["reason"]
    assert runner.dispatches() == []


def test_unjudgeable_ancestry_is_not_observed_rather_than_failed():
    """A shallow clone cannot answer, and "cannot tell" is not "no".

    The lanes are still observed: they are about the landed SHA either way. The verdict
    becomes NOT_OBSERVED, which is the honest outcome.
    """
    runs, views = push_world()
    runner = FakeRunner(known=(LANDED,), runs=runs, views=views)
    observations, _ = go(runner)
    first = observations["landingWasFastForward"]
    assert first["status"] == "NOT_OBSERVED"
    assert first["missingSha"] == PREVIOUS
    assert all(observations[lane["key"]]["status"] == "MEASURED_PASS" for lane in LANES)


def test_an_unreadable_ref_blocks_because_the_tree_cannot_be_confirmed():
    runner = FakeRunner(ls_remote_fails=True)
    observations, _ = go(runner)
    assert observations["refIsAtLandedSha"]["status"] == "NOT_OBSERVED"
    assert runner.dispatches() == []


def test_the_remote_tip_is_read_from_ls_remote_not_a_local_ref():
    """A local `origin/...` ref answers from the last fetch and can be hours stale."""
    runner = FakeRunner()
    assert remote_tip(runner, REF) == LANDED
    assert runner.commands[-1] == ["git", "ls-remote", "origin", f"refs/heads/{REF}"]
    assert not any("rev-parse" in " ".join(c) for c in runner.commands)


# --- a run at the wrong SHA is somebody else's evidence ---------------------------


def test_a_run_at_another_sha_is_not_adopted():
    """`gh run list` is not filtered by SHA, so the filter has to be ours."""
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    # Nothing at the landed SHA existed, so every lane was dispatched instead of adopting
    # the stale runs.
    assert sorted(runner.dispatches()) == sorted(lane["workflow"] for lane in LANES)
    assert all(observations[lane["key"]]["status"] == "MEASURED_PASS" for lane in LANES)


def test_a_dispatched_run_at_a_moved_sha_is_refused():
    """The ref can move between the dispatch and the run being created."""
    lane = LANES[0]
    item = judge_lane(
        lane, 123,
        {"status": "completed", "conclusion": "success", "headSha": OTHER,
         "jobs": jobs_of(lane)},
        LANDED, REF, event="workflow_dispatch",
    )
    assert item["status"] == "MEASURED_FAIL"
    assert item["headSha"] == OTHER


def test_a_dispatched_run_must_have_an_id_above_the_ones_already_there():
    """Run ids increase, which identifies our run exactly without guessing at timestamps."""
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    for lane in LANES:
        chosen = observations[lane["key"]]["runId"]
        assert chosen > 9_000, "a pre-existing run was mistaken for the dispatched one"


def test_a_stale_completed_run_at_the_same_sha_is_not_the_dispatched_one():
    """The case the id floor exists for, and the only one that shows it.

    With `--always-dispatch` there is already a completed run at the landed SHA -- an
    earlier attempt, say, whose jobs failed. GitHub creates the new run a moment
    after the dispatch returns, so the first listing still shows only the old one. A
    tool that took "the newest run at this SHA" would report the old failure as the
    result of the run it just started.
    """
    runs, views = push_world(conclusion="failure")
    runner = FakeRunner(runs=runs, views=views, dispatch_delay=2)
    observations, facts = go(runner, always_dispatch=True)
    for lane in LANES:
        item = observations[lane["key"]]
        assert item["status"] == "MEASURED_PASS", (
            f"{lane['key']} reported the stale run: {item.get('reason')}"
        )
        assert item["runId"] > 9_000, "the stale run was adopted as ours"
    assert facts["adoptedWorkflows"] == []


def test_a_dispatch_that_fails_is_a_failed_lane_not_a_silent_pass():
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views, dispatch_fails={"docs.yml"})
    observations, _ = go(runner)
    assert observations["docs"]["status"] == "MEASURED_FAIL"
    assert observations["docs"]["reason"].startswith("the workflow could not be dispatched")


def test_a_run_that_never_completes_is_not_observed():
    runs, views = push_world()
    for view in views.values():
        view["status"] = "in_progress"
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner, deadline_seconds=-1)
    assert all(observations[lane["key"]]["status"] == "NOT_OBSERVED" for lane in LANES)
    assert all(
        "deadline" in observations[lane["key"]]["reason"] for lane in LANES
    )


def test_a_run_reporting_no_jobs_is_not_observed():
    lane = LANES[0]
    item = judge_lane(
        lane,
        7,
        {"status": "completed", "headSha": LANDED, "headBranch": REF,
         "event": "push", "jobs": []},
        LANDED,
        REF,
        event="push",
    )
    assert item["status"] == "NOT_OBSERVED"


# --- the record -------------------------------------------------------------------


def provenance(**overrides):
    values = {
        "commit_sha": "a" * 40, "branch": "agent/claude/c164",
        "working_tree_clean_status": False, "content_clean_diff": True,
        "executor": "claude",
    }
    values.update(overrides)
    return values


def evidence_for(runner=None, **overrides):
    import datetime as dt

    runs, views = push_world()
    runner = runner or FakeRunner(runs=runs, views=views)
    observations, facts = go(runner)
    moment = dt.datetime(2026, 10, 1, 2, 0, tzinfo=dt.timezone.utc)
    document = build_evidence(observations, facts, provenance(**overrides), moment, moment)
    return document


def test_the_evidence_validates_and_promotes_nothing():
    document = evidence_for()
    validate_evidence(document)
    assert document["verdict"] == "PASS"
    assert document["promotesScore"] is False
    assert set(document["observations"]) == set(REQUIRED)
    assert set(document["criteria"]) == set(REQUIRED)


def test_untracked_output_does_not_block_the_next_run():
    """This tool writes evidence into the repo, so its own output must not be a blocker.

    A *tracked* modification still is: that would mean the collector's own source differs
    from the commit the record names.
    """
    validate_evidence(evidence_for(working_tree_clean_status=False, content_clean_diff=True))
    with pytest.raises(ValueError, match="uncommitted tracked changes"):
        validate_evidence(evidence_for(content_clean_diff=False))


def test_a_verdict_that_was_not_recomputed_is_refused():
    document = evidence_for()
    document["verdict"] = "PASS"
    document["observations"]["docs"] = {"status": "MEASURED_FAIL", "reason": "x"}
    with pytest.raises(ValueError, match="verdict was not recomputed"):
        validate_evidence(document)


def test_a_lane_cannot_pass_without_naming_its_run():
    document = evidence_for()
    document["observations"]["docs"].pop("runId")
    with pytest.raises(ValueError, match="passed without naming a run"):
        validate_evidence(document)


def test_a_record_that_claims_to_promote_a_score_is_refused():
    document = evidence_for()
    document["promotesScore"] = True
    with pytest.raises(ValueError, match="never promotes a score"):
        validate_evidence(document)


def test_the_criteria_are_bound_to_the_lanes_as_configured():
    document = evidence_for()
    document["criteria"] = dict(document["criteria"], docs="something else")
    with pytest.raises(ValueError, match="criteria binding mismatch"):
        validate_evidence(document)


def test_the_markdown_names_the_runs_and_says_it_promotes_nothing():
    document = evidence_for()
    text = render_markdown(document)
    assert "promotes no score" in text
    for lane in LANES:
        assert str(document["observations"][lane["key"]]["runId"]) in text
    assert document["source"]["landedSha"] in text
    for name in PRE_FLIGHT:
        assert name in text


# --- the lane table itself --------------------------------------------------------


def test_the_ac11_lane_is_named_by_its_file_not_its_check():
    """The check is `security-critical-high`; the file is `ac11-security-scan.yml`.

    Guessing the file from the check name would silently fail to dispatch the one lane this
    tool exists for, and the failure would look like "no run appeared".
    """
    lane = next(item for item in LANES if item["key"] == "securityCriticalHigh")
    assert lane["workflow"] == "ac11-security-scan.yml"
    assert lane["jobs"] == {"security-critical-high": 1}


def test_every_configured_workflow_file_exists():
    """A renamed workflow must break here, not three hours into a landing."""
    for lane in LANES:
        assert (ROOT / ".github/workflows" / lane["workflow"]).is_file(), lane["workflow"]


def test_every_configured_job_id_exists_in_its_workflow():
    for lane in LANES:
        text = (ROOT / ".github/workflows" / lane["workflow"]).read_text(encoding="utf-8")
        for job_id in lane["jobs"]:
            assert f"\n  {job_id}:" in text, f"{job_id} is not a job of {lane['workflow']}"


def test_every_lane_is_dispatchable():
    """`gh workflow run` needs the trigger to be declared in the file."""
    for lane in LANES:
        text = (ROOT / ".github/workflows" / lane["workflow"]).read_text(encoding="utf-8")
        assert "workflow_dispatch:" in text, lane["workflow"]


@pytest.mark.parametrize("key,job_id,expected", [
    ("backend", "backend", ["backend (3.12)", "backend (3.14)"]),
    ("backend", "mlflow-live", ["mlflow-live"]),
    ("core", "core", ["core"]),
    ("frontend", "portal-runtime-smoke", ["Portal Container Build & Hardened Runtime Smoke"]),
])
def test_each_required_job_is_expected_under_its_exact_row_names(key, job_id, expected):
    lane = next(lane for lane in LANES if lane["key"] == key)
    assert expected_rows(lane, job_id) == expected


# --- the command line -------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", "6fc0428b", "z" * 40, LANDED + "0", " "])
def test_a_short_or_non_hex_sha_is_refused(bad):
    with pytest.raises(VerifyRefused):
        commit_sha(bad, "landed")


def test_a_sha_is_accepted_case_insensitively_and_normalised():
    assert commit_sha("  " + LANDED.upper() + "  ", "landed") == LANDED


def test_dry_run_dispatches_nothing_and_prints_the_plan(capsys):
    runner = FakeRunner()
    code = main(["--landed", LANDED, "--previous", PREVIOUS, "--dry-run"], runner=runner)
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["dispatched"] is False
    assert set(printed["lanes"].values()) == {lane["workflow"] for lane in LANES}
    assert runner.commands == [], "--dry-run ran a command"


def test_the_defaults_are_the_integration_ref_and_a_long_interval():
    args = parser().parse_args(["--landed", LANDED, "--previous", PREVIOUS])
    assert args.ref == REF
    assert args.poll_seconds >= 60, "a short interval spends API quota for nothing"
    assert args.always_dispatch is False


# --- a run has to be a run *of the ref* -------------------------------------------


def test_a_pull_request_run_at_the_landed_sha_is_not_adopted():
    """A fast-forward landing leaves pull-request runs carrying the landed SHA.

    For a pull request GitHub reports the PR head as `headSha`. When the branch that landed
    was the PR's own branch, its PR runs name this very commit while describing a merge of
    somebody's branch -- not the integration ref. Adopting one would report a different
    question's answer.
    """
    runs, views = push_world(branch="agent/someone/feature", event="pull_request")
    runner = FakeRunner(runs=runs, views=views)
    observations, facts = go(runner)
    assert sorted(runner.dispatches()) == sorted(lane["workflow"] for lane in LANES), (
        "a pull-request run was adopted instead of dispatching"
    )
    assert facts["adoptedWorkflows"] == []
    for lane in LANES:
        assert observations[lane["key"]]["runId"] > 9_000


def test_a_push_run_of_another_branch_at_the_same_sha_is_not_adopted():
    """Two branches can point at one commit; only one of them is the ref we mean."""
    runs, views = push_world(branch="main", event="push")
    runner = FakeRunner(runs=runs, views=views)
    observations, facts = go(runner)
    assert facts["adoptedWorkflows"] == []
    assert sorted(runner.dispatches()) == sorted(lane["workflow"] for lane in LANES)


def test_the_listing_is_narrowed_by_branch():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    go(runner)
    listings = runner.ran("gh", "run", "list")
    assert listings, "no run listing was made"
    for command in listings:
        assert "--branch" in command and command[command.index("--branch") + 1] == REF


def test_the_branch_is_checked_in_code_too():
    """A filter we asked a tool for is not a fact we observed.

    With the fake ignoring `--branch`, the only thing standing between a foreign run and
    adoption is the tool's own `headBranch` comparison.
    """
    runs, views = push_world(branch="main", event="push")
    runner = FakeRunner(runs=runs, views=views)
    runner.unfiltered = True
    _, facts = go(runner)
    assert facts["adoptedWorkflows"] == [], "the server-side filter was the only check"


@pytest.mark.parametrize("branch,event,expected", [
    (REF, "push", True),
    (REF, "workflow_dispatch", True),
    (REF, "pull_request", False),
    ("main", "push", False),
    ("agent/x/y", "workflow_dispatch", False),
])
def test_candidates_require_the_sha_the_branch_and_the_event(branch, event, expected):
    rows = [{
        "databaseId": 5, "headSha": LANDED, "headBranch": branch, "event": event,
        "status": "completed", "conclusion": "success",
    }]
    found = candidates_at_sha(rows, LANDED, REF, events=REF_EVENTS)
    assert bool(found) is expected


def test_candidates_come_back_newest_first():
    rows = [
        {"databaseId": n, "headSha": LANDED, "headBranch": REF, "event": "push"}
        for n in (3, 11, 7)
    ]
    assert [row["databaseId"] for row in candidates_at_sha(rows, LANDED, REF,
                                                           events=REF_EVENTS)] == [11, 7, 3]


# --- two rival dispatches: say so rather than choose -------------------------------


def test_a_rival_dispatch_before_the_baseline_does_not_make_it_ambiguous():
    """The id floor still does its work: an earlier dispatch is not a candidate."""
    runs, views = push_world()
    # An older dispatch of every lane, at the landed SHA, that is not ours.
    for lane in LANES:
        runs[lane["workflow"]].append({
            "databaseId": 900, "headSha": LANDED, "headBranch": REF,
            "displayTitle": "an-earlier-dispatch",
            "event": "workflow_dispatch", "status": "completed", "conclusion": "failure",
            "createdAt": "2026-09-30T23:00:00Z",
        })
    views[900] = {
        "status": "completed", "conclusion": "failure", "headSha": LANDED,
        "headBranch": REF, "event": "workflow_dispatch",
        "jobs": [{"name": "x", "conclusion": "failure"}],
    }
    runner = FakeRunner(runs=runs, views=views, dispatch_delay=2)
    observations, _ = go(runner, always_dispatch=True)
    for lane in LANES:
        item = observations[lane["key"]]
        assert item["status"] == "MEASURED_PASS", item.get("reason")
        assert item["runId"] > 9_000


# --- judge_lane re-reads what the run says about itself ----------------------------


@pytest.mark.parametrize("field,value,fragment", [
    ("headSha", OTHER, "headSha is not the landed SHA"),
    ("headBranch", "main", "not a run of the integration ref"),
    ("event", "pull_request", "event that does not describe the ref"),
])
def test_a_run_that_describes_something_else_is_refused(field, value, fragment):
    lane = LANES[0]
    view = {
        "status": "completed", "conclusion": "success", "headSha": LANDED,
        "headBranch": REF, "event": "push", "jobs": jobs_of(lane),
    }
    view[field] = value
    item = judge_lane(lane, 123, view, LANDED, REF, event="push")
    assert item["status"] == "MEASURED_FAIL"
    assert fragment in item["reason"]


def test_the_run_view_asks_for_the_branch_and_the_event():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    go(runner)
    for command in runner.ran("gh", "run", "view"):
        fields = command[command.index("--json") + 1]
        assert "headBranch" in fields and "event" in fields


def test_a_passing_lane_records_the_branch_and_the_event():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    observations, _ = go(runner)
    for lane in LANES:
        item = observations[lane["key"]]
        assert item["headBranch"] == REF
        assert item["event"] in REF_EVENTS


def test_the_dispatch_event_name_is_the_one_github_uses():
    assert DISPATCH_EVENT == "workflow_dispatch"
    assert DISPATCH_EVENT in REF_EVENTS and "push" in REF_EVENTS
    assert "pull_request" not in REF_EVENTS


# --- the correlation id: the probe that defeated watching the list -----------------


def test_a_rival_dispatch_visible_first_is_not_bound():
    """The regression probe for the finding this mechanism exists for.

    Another operator dispatches the same workflow on the same ref at the same commit a
    moment before us, and *their* run is the only candidate in the first poll; ours appears
    in the next. Every rule built on watching the list binds theirs -- "newest at this SHA"
    does, and so does "exactly one candidate in this poll", because in that poll there is
    exactly one and it is not ours. Only the name decides.
    """
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(
        runs=runs, views=views,
        rival_first={"docs.yml", "ac11-security-scan.yml"},
        dispatch_delay=2,
    )
    observations, _ = go(runner)
    for key, workflow in (("docs", "docs.yml"), ("securityCriticalHigh", "ac11-security-scan.yml")):
        item = observations[key]
        assert item["status"] == "MEASURED_PASS", (
            f"{key} bound somebody else's run: {item.get('reason')}"
        )
        ours = runner.correlation_ids[workflow][0]
        assert item["correlationId"] == ours
        bound = item["runId"]
        theirs = [
            row["databaseId"] for row in runner.runs[workflow]
            if row.get("displayTitle") == "someone-elses-dispatch"
        ]
        assert theirs, "the probe did not create a rival run"
        assert bound not in theirs, "the rival run was bound"


def test_the_correlation_id_is_passed_on_every_dispatch():
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views)
    go(runner)
    sent = [c for c in runner.commands if c[:3] == ["gh", "workflow", "run"]]
    assert len(sent) == len(LANES)
    seen = set()
    for command in sent:
        assert "-f" in command
        value = command[command.index("-f") + 1]
        assert value.startswith("correlation_id=post-landing-verify/")
        seen.add(value)
    assert len(seen) == len(LANES), "two lanes shared one correlation id"


def test_a_correlation_id_is_opaque_and_fresh():
    first, second = new_correlation_id(), new_correlation_id()
    assert first != second
    assert first.startswith("post-landing-verify/") and len(first) > 30
    # Nothing about the host, the user or the repository goes into it.
    assert first.split("/", 1)[1].isalnum()


def test_the_list_is_re_read_until_our_run_appears():
    """Binding happens on a later poll, so the listing cannot be a one-shot read."""
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views, dispatch_delay=3)
    observations, _ = go(runner)
    assert all(observations[lane["key"]]["status"] == "MEASURED_PASS" for lane in LANES)
    for lane in LANES:
        listings = [
            c for c in runner.ran("gh", "run", "list")
            if lane["workflow"] in c
        ]
        assert len(listings) > 1, f"{lane['key']} was listed once and never again"


@pytest.mark.parametrize("field,value", [
    ("displayTitle", "someone-elses-dispatch"),
    ("headSha", OTHER),
    ("headBranch", "main"),
    ("event", "push"),
])
def test_a_named_dispatch_still_has_to_agree_on_everything_else(field, value):
    """A name is a claim; the SHA, branch and event are what make the run ours."""
    row = {
        "databaseId": 10, "headSha": LANDED, "headBranch": REF,
        "displayTitle": "post-landing-verify/abc", "event": "workflow_dispatch",
    }
    assert dispatch_named([row], LANDED, REF, "post-landing-verify/abc")
    assert not dispatch_named([dict(row, **{field: value})], LANDED, REF,
                              "post-landing-verify/abc")


def test_a_run_never_carrying_our_id_is_not_observed():
    """The deadline, and a reason that says what was looked for."""
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views, dispatch_delay=10_000)
    observations, _ = go(runner, deadline_seconds=3)
    for lane in LANES:
        item = observations[lane["key"]]
        assert item["status"] == "NOT_OBSERVED"
        assert "correlation id" in item["reason"]
        assert item["correlationId"]


def test_two_runs_carrying_one_id_are_not_observed():
    """One id cannot name two runs unless something re-used it; say so rather than pick."""
    runs, views = push_world(sha=OTHER)
    runner = FakeRunner(runs=runs, views=views, rival_dispatch={"docs.yml"})
    observations, _ = go(runner)
    item = observations["docs"]
    assert item["status"] == "NOT_OBSERVED"
    assert len(item["candidateRunIds"]) == 2
    assert "correlation id" in item["reason"]


def test_the_run_listing_asks_for_the_display_title():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    go(runner)
    for command in runner.ran("gh", "run", "list"):
        assert "displayTitle" in command[command.index("--json") + 1]


# --- the workflow change touches only the run name ---------------------------------


WORKFLOW_DIR = ROOT / ".github/workflows"
NL = chr(10)
RUN_NAME = "run-name: ${{ inputs.correlation_id || github.workflow }}"


def workflow_text(lane):
    return (WORKFLOW_DIR / lane["workflow"]).read_text(encoding="utf-8")


def test_every_lane_accepts_the_correlation_id_input():
    """`gh workflow run -f correlation_id=...` fails outright if the input is undeclared."""
    for lane in LANES:
        text = workflow_text(lane)
        assert "      correlation_id:" in text, lane["workflow"]
        assert RUN_NAME in text, lane["workflow"]


def test_the_input_is_read_nowhere_but_the_run_name():
    """This is what "no behaviour change outside the dispatch path" means, mechanically.

    A value that appears only in `run-name` cannot reach a job, a step, an `if:` or an env
    var, so no workflow can behave differently because of it. Checking that is stronger than
    asserting the diff was small.
    """
    for lane in LANES:
        lines = [
            line for line in workflow_text(lane).splitlines()
            if "correlation_id" in line and not line.lstrip().startswith("#")
        ]
        assert lines, lane["workflow"]
        for line in lines:
            assert (
                line == RUN_NAME
                or line.strip() == "correlation_id:"
            ), f"{lane['workflow']} reads correlation_id outside run-name: {line!r}"


def test_the_input_is_optional_so_a_manual_run_needs_nothing():
    for lane in LANES:
        text = workflow_text(lane)
        after = text.split("      correlation_id:", 1)[1].splitlines()
        block = NL.join(
            line for line in after
            if line.startswith("        ") or not line.strip()
        )
        assert "required: false" in block, lane["workflow"]
        assert "default: ''" in block, lane["workflow"]


def test_the_run_name_keeps_the_workflow_name_when_no_id_is_given():
    """Every event other than a dispatch-with-id shows the workflow name, not an empty one.

    The fallback is written out rather than relying on an empty `run-name` expression
    reverting to GitHub's default, which cannot be verified without a real dispatch.
    """
    for lane in LANES:
        assert "|| github.workflow }}" in workflow_text(lane), lane["workflow"]
#: Lanes whose workflow does not run on the landing push and is therefore always
#: dispatched by the tool. Adding one here is a deliberate statement that the landing
#: push produces no run for it.
DISPATCH_ONLY_WORKFLOWS = {"ac11-security-scan.yml", "ac11-accessibility-e2e.yml"}


class UnsupportedTrigger(AssertionError):
    """A trigger shape this check cannot decide. Raised rather than guessed.

    Silence is the dangerous answer here: a shape we do not understand must not be read
    as "no push trigger", because that is exactly how a workflow leaves the landing proof
    unnoticed. So the check refuses and a human decides.
    """


#: GitHub branch-filter metacharacters. `*`, `**` and `?` are translated below; the rest
#: are refused rather than approximated.
_TRANSLATED = "*?"
_REFUSED = "[]+!"


def branch_filter_matches(pattern: str, ref: str) -> bool:
    """Does a `push.branches` entry select `ref`?

    GitHub's documented semantics for the subset we use: `**` matches any characters
    including `/`, `*` matches any characters except `/`, `?` matches one character except
    `/`. Character classes, `+` and leading `!` are refused -- approximating a negation
    would make the ratchet lie in the unsafe direction.
    """
    import re

    if any(ch in pattern for ch in _REFUSED):
        raise UnsupportedTrigger(
            f"branch filter {pattern!r} uses one of {_REFUSED!r}, which this check does "
            f"not implement; decide the lane by hand or extend branch_filter_matches"
        )
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            if pattern[i + 1:i + 2] == "*":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
        i += 1
    return re.fullmatch("".join(out), ref) is not None


def _event_name(path, text: str) -> str:
    """`BaseLoader` keeps every scalar a string, so `on: 7` arrives as `'7'`.

    An `on:` scalar that is not an event name is a shape this check cannot read, and
    reading it as "no push trigger" is the unsafe direction.
    """
    import re

    if not re.fullmatch(r"[a-z][a-z_]*", text):
        raise UnsupportedTrigger(
            f"{path.name} names {text!r} in its `on:`, which is not a workflow event name"
        )
    return text


def push_triggered_workflows(ref: str, directory: Path | None = None) -> set[str]:
    """Every workflow file that can produce a run when `ref` is pushed.

    Fail-closed in every ambiguous case. The shapes GitHub allows are not one shape:

    * `on: push` (a string) and `on: [push, ...]` (a list) declare the event with no
      filter at all, so every branch triggers it -- including this one.
    * `push:` with a null value, or a mapping with no `branches`, is likewise every
      branch. The previous version of this check read both as "no push trigger" because
      `dict.get` returns `None` for an absent key and for a null value alike, which is the
      defect Codex found: the two mean opposite things. (`BaseLoader` renders that null as
      the empty string, so the empty string is what the value test looks for.)
    * `branches` entries may be patterns, so a literal `in` test is not enough.
    * `.yaml` is as valid an extension as `.yml`.

    Anything outside that -- `branches-ignore`, a non-list `branches`, a document that is
    not a mapping, an `on` that is neither string, list nor mapping -- raises
    `UnsupportedTrigger`. A path filter (`paths`/`paths-ignore`) does not change the
    answer: the workflow can still run on this ref, so it still needs a lane.

    `yaml.BaseLoader` is deliberate: under YAML 1.1 a plain loader turns the key `on`
    into the boolean `True`, so the trigger block would be unreachable by name.
    """
    import yaml

    root = WORKFLOW_DIR if directory is None else directory
    found = set()
    paths = sorted(list(root.glob("*.yml")) + list(root.glob("*.yaml")))
    for path in paths:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        if not isinstance(document, dict):
            raise UnsupportedTrigger(f"{path.name} is not a mapping at the top level")
        if "on" not in document:
            raise UnsupportedTrigger(f"{path.name} declares no `on:` block")
        triggers = document["on"]
        if isinstance(triggers, str):
            events = {_event_name(path, triggers): None}
        elif isinstance(triggers, list):
            events = {_event_name(path, str(event)): None for event in triggers}
        elif isinstance(triggers, dict):
            events = triggers
        else:
            raise UnsupportedTrigger(
                f"{path.name} has an `on:` that is neither a string, a list nor a mapping"
            )
        if "push" not in events:
            continue
        push = events["push"]
        if push is None or push == "":
            found.add(path.name)        # `push:` with no filter -- every branch
            continue
        if not isinstance(push, dict):
            raise UnsupportedTrigger(
                f"{path.name} has a `push:` value that is neither null nor a mapping"
            )
        if "branches-ignore" in push:
            raise UnsupportedTrigger(
                f"{path.name} filters push with `branches-ignore`, which this check does "
                f"not implement; it is an allow-everything-except list and reading it "
                f"wrongly would drop a lane silently"
            )
        if "branches" not in push:
            found.add(path.name)        # a mapping without `branches` -- every branch
            continue
        branches = push["branches"]
        if not isinstance(branches, list):
            raise UnsupportedTrigger(f"{path.name} has a `branches` that is not a list")
        if any(branch_filter_matches(str(entry), ref) for entry in branches):
            found.add(path.name)
    return found


def test_every_push_triggered_workflow_has_a_lane():
    """A workflow added to the repository must not quietly leave the landing proof.

    The landing push creates one run per workflow that triggers on `DEFAULT_REF`. If the
    lane list misses one, the evidence reports every lane green while that run was never
    read -- a red lane lands silently. The tool itself cannot notice: it only walks
    `LANES` and never looks at `.github/workflows`. So the comparison lives here.

    This is the test that was missing when `portal-login-harness.yml` arrived with
    `#259`: nothing in 77 cases could fail, because every one of them iterated `LANES`.
    """
    expected = push_triggered_workflows(DEFAULT_REF)
    covered = {lane["workflow"] for lane in LANES} - DISPATCH_ONLY_WORKFLOWS
    missing = expected - covered
    assert not missing, (
        f"these workflows run on the landing push to {DEFAULT_REF} but have no lane: "
        f"{sorted(missing)}"
    )
    stale = covered - expected
    assert not stale, (
        f"these lanes name a workflow that no longer runs on the landing push: "
        f"{sorted(stale)} -- either restore the push trigger or move the workflow into "
        f"DISPATCH_ONLY_WORKFLOWS"
    )


def test_the_dispatch_only_lane_really_does_not_run_on_the_landing_push():
    """The exception list is not a place to park a workflow that does trigger on push."""
    on_push = push_triggered_workflows(DEFAULT_REF)
    for workflow in DISPATCH_ONLY_WORKFLOWS:
        assert workflow not in on_push, (
            f"{workflow} triggers on the landing push, so it does not belong in "
            f"DISPATCH_ONLY_WORKFLOWS"
        )
        assert workflow in {lane["workflow"] for lane in LANES}, workflow


def test_the_portal_login_harness_lane_names_the_job_the_workflow_defines():
    """The lane added for `#259`'s workflow, pinned to that file rather than to prose."""
    import yaml

    document = yaml.load(
        (WORKFLOW_DIR / "portal-login-harness.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    lane = next(item for item in LANES if item["workflow"] == "portal-login-harness.yml")
    assert set(lane["jobs"]) <= set(document["jobs"]), lane["jobs"]
    assert lane["jobs"] == {"portal-login-harness": 1}
    assert document["on"]["push"]["branches"] == [
        "main",
        "integration/all-agents-unified",
        "agent/**",
    ]


def test_the_accessibility_lane_names_the_job_the_workflow_defines():
    """The lane added for `#266`'s workflow, pinned to that file rather than to prose."""
    import yaml

    document = yaml.load(
        (WORKFLOW_DIR / "ac11-accessibility-e2e.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    lane = next(item for item in LANES if item["workflow"] == "ac11-accessibility-e2e.yml")
    assert lane["jobs"] == {"accessibility-e2e": 1}
    assert set(lane["jobs"]) <= set(document["jobs"])
    # It is dispatched, never adopted: no push trigger at all.
    assert "push" not in document["on"]


def test_an_axis_lane_criterion_separates_job_success_from_the_axis_verdict():
    """A reader of the record must not take a lane pass for an AC-11 axis pass.

    The accessibility collector writes `manualAcceptanceMissingCount` as a constant
    failure until a same-SHA user-device importer exists, so its envelope reads
    `MEASURED_FAIL` on every run while the job concludes `success`. Three observed runs
    (`36816759719`, `36824614975`, `36825340732`) did exactly that. The two statements
    answer different questions, and the criterion text has to say so -- `CRITERIA` is
    compared for exact equality by `validate_evidence`, so this sentence is in every
    record the tool writes.
    """
    assert AXIS_EVIDENCE_LANES == ("securityCriticalHigh", "accessibilityE2e")
    for key in AXIS_EVIDENCE_LANES:
        lane = next(item for item in LANES if item["key"] == key)
        text = CRITERIA[key]
        assert lane["axisEvidence"] in text, key
        assert "job conclusions only" in text, key
        assert "MEASURED_FAIL there is not a failure of this lane" in text, key
        assert "a pass here is not a pass of that axis" in text, key


def test_a_lane_without_its_own_axis_evidence_makes_no_such_claim():
    """The clause is not boilerplate on every lane -- only where an artifact carries a verdict."""
    for lane in LANES:
        if lane.get("axisEvidence"):
            continue
        assert "axis verdict" not in CRITERIA[lane["key"]], lane["key"]
        assert "MEASURED_FAIL" not in CRITERIA[lane["key"]], lane["key"]
def write_workflow(directory, name: str, body: str) -> None:
    (directory / name).write_text(body, encoding="utf-8", newline=NL)


def test_the_ratchet_counts_a_bare_push_event_in_every_shape(tmp_path):
    """`on: push`, `on: [push]`, `push:` null and a `push:` mapping with no `branches`.

    All four trigger on every branch, so all four need a lane. The version of this check
    that shipped in card 178 read the last two as "no push trigger", because `dict.get`
    cannot tell an absent key from a null value -- Codex's probe found it.
    """
    write_workflow(tmp_path, "a.yml", "name: A" + NL + "on: push" + NL + "jobs: {}" + NL)
    write_workflow(tmp_path, "b.yml", "name: B" + NL + "on: [push, pull_request]" + NL + "jobs: {}" + NL)
    write_workflow(tmp_path, "c.yml", "name: C" + NL + "on:" + NL + "  push:" + NL + "jobs: {}" + NL)
    write_workflow(
        tmp_path, "d.yml",
        "name: D" + NL + "on:" + NL + "  push:" + NL + "    paths:" + NL
        + "      - src/**" + NL + "jobs: {}" + NL,
    )
    assert push_triggered_workflows(DEFAULT_REF, tmp_path) == {"a.yml", "b.yml", "c.yml", "d.yml"}


def test_the_ratchet_reads_the_yaml_extension_too(tmp_path):
    write_workflow(tmp_path, "e.yaml", "name: E" + NL + "on: push" + NL + "jobs: {}" + NL)
    assert push_triggered_workflows(DEFAULT_REF, tmp_path) == {"e.yaml"}


def test_the_ratchet_ignores_a_push_trigger_for_other_branches_only(tmp_path):
    write_workflow(
        tmp_path, "f.yml",
        "name: F" + NL + "on:" + NL + "  push:" + NL + "    branches:" + NL
        + "      - main" + NL + "      - 'agent/**'" + NL + "jobs: {}" + NL,
    )
    assert push_triggered_workflows(DEFAULT_REF, tmp_path) == set()


def test_the_ratchet_matches_a_branch_pattern_that_does_cover_the_ref(tmp_path):
    write_workflow(
        tmp_path, "g.yml",
        "name: G" + NL + "on:" + NL + "  push:" + NL + "    branches:" + NL
        + "      - 'integration/**'" + NL + "jobs: {}" + NL,
    )
    assert push_triggered_workflows(DEFAULT_REF, tmp_path) == {"g.yml"}


def test_branch_filter_semantics_follow_the_documented_subset():
    ref = DEFAULT_REF  # integration/all-agents-unified
    assert branch_filter_matches(ref, ref)
    assert branch_filter_matches("integration/**", ref)
    assert branch_filter_matches("integration/*", ref)
    assert branch_filter_matches("**", ref)
    assert not branch_filter_matches("agent/**", ref)
    assert not branch_filter_matches("main", ref)
    # `*` stops at a slash; `**` does not.
    assert not branch_filter_matches("integration*", ref)
    assert branch_filter_matches("integration**", ref)
    assert branch_filter_matches("integration/all-agents-unifie?", ref)
    assert not branch_filter_matches("integration/all-agents-unifie?x", ref)


@pytest.mark.parametrize("body", [
    "name: X" + NL + "on:" + NL + "  push:" + NL + "    branches-ignore:" + NL + "      - gh-pages" + NL,
    "name: X" + NL + "on:" + NL + "  push:" + NL + "    branches: main" + NL,
    "name: X" + NL + "on: 7" + NL,
    "name: X" + NL + "jobs: {}" + NL,
    "[]" + NL,
])
def test_the_ratchet_refuses_a_shape_it_cannot_decide(tmp_path, body):
    """Refusing is the fail-closed answer: silence would read as "no push trigger"."""
    write_workflow(tmp_path, "x.yml", body)
    with pytest.raises(UnsupportedTrigger):
        push_triggered_workflows(DEFAULT_REF, tmp_path)


@pytest.mark.parametrize("pattern", ["integration/[ab]*", "integration/+", "!main"])
def test_an_unsupported_branch_pattern_is_refused_not_approximated(pattern):
    with pytest.raises(UnsupportedTrigger):
        branch_filter_matches(pattern, DEFAULT_REF)


def test_the_real_workflow_directory_has_no_shape_this_check_refuses():
    """The repository's own files must all be decidable, or the ratchet is not running."""
    found = push_triggered_workflows(DEFAULT_REF)
    assert found, "the ratchet found no push-triggered workflow at all, which cannot be right"


# --- frontend: positive evidence per job, and release signing judged by known intent ---
# (c89cbdce added `attest-portal-release`, gated on a `release_id` dispatch input.)

from tools.post_landing_verify import (  # noqa: E402
    CORRELATION_ONLY_INTENT,
    PUSH_INTENT,
    SIGNING_INTENT,
    UNKNOWN_INTENT,
    signing_intent,
)

FRONTEND = next(lane for lane in LANES if lane["key"] == "frontend")
ATTEST = "attest-portal-release"
SMOKE = "Portal Container Build & Hardened Runtime Smoke"


def frontend_view(event="push", **conclusions):
    """A completed frontend run; `conclusions` overrides or (with None) drops rows."""
    rows = {row["name"]: row["conclusion"] for row in jobs_of(FRONTEND)}
    rows.update(conclusions)
    return {
        "status": "completed", "conclusion": "success", "headSha": LANDED,
        "headBranch": REF, "event": event,
        "jobs": [{"name": n, "conclusion": c} for n, c in rows.items() if c is not None],
    }


def judge_frontend(view, intent=None):
    return judge_lane(FRONTEND, 4242, view, LANDED, REF, event=view["event"], intent=intent)


# ordinary controls: the landing push and this tool's own correlation-only dispatch


def test_an_ordinary_landing_push_passes_with_signing_skipped():
    runs, views = push_world()
    observations, facts = go(FakeRunner(runs=runs, views=views))
    frontend = observations["frontend"]
    assert frontend["status"] == "MEASURED_PASS", frontend
    assert frontend["intent"] == PUSH_INTENT
    assert frontend["skippedByDesign"] == [ATTEST]
    assert frontend["jobConclusions"][SMOKE] == "success"
    assert "frontend.yml" in facts["adoptedWorkflows"]


def test_the_tools_own_correlation_only_dispatch_passes_with_signing_skipped():
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    observations, facts = go(runner, always_dispatch=True)
    frontend = observations["frontend"]
    assert frontend["status"] == "MEASURED_PASS", frontend
    assert frontend["intent"] == CORRELATION_ONLY_INTENT
    assert frontend["correlationId"] == runner.correlation_ids["frontend.yml"][0]
    assert "frontend.yml" in facts["dispatchedWorkflows"]


def test_signing_that_ran_and_succeeded_is_positive_evidence_on_any_known_run():
    for intent in (None, CORRELATION_ONLY_INTENT):
        assert judge_frontend(frontend_view(**{ATTEST: "success"}), intent)["status"] == "MEASURED_PASS"


# missing records: an omitted row is never a pass


@pytest.mark.parametrize(
    "dropped",
    [(SMOKE,), (ATTEST,), (SMOKE, ATTEST)],
    ids=["smoke-missing", "signer-missing", "both-missing"],
)
@pytest.mark.parametrize("event,intent", [("push", None), ("workflow_dispatch", CORRELATION_ONLY_INTENT)])
def test_a_frontend_run_missing_the_smoke_or_signer_row_fails(dropped, event, intent):
    """Codex at 76665674: a run reporting only `frontend` passed. It must not."""
    item = judge_frontend(frontend_view(event, **{name: None for name in dropped}), intent)
    assert item["status"] == "MEASURED_FAIL"
    expected = {"portal-runtime-smoke" if name == SMOKE else name for name in dropped}
    assert set(item["missingJobs"]) == expected


def test_two_signer_rows_are_not_one_record():
    view = frontend_view()
    view["jobs"].append({"name": ATTEST, "conclusion": "success"})
    item = judge_frontend(view)
    assert item["status"] == "MEASURED_FAIL"
    assert item["duplicateJobs"] == [ATTEST]


@pytest.mark.parametrize("conclusion", ["skipped", "failure", "cancelled", "None"])
def test_the_smoke_must_succeed_even_when_signing_is_excused(conclusion):
    item = judge_frontend(frontend_view(**{SMOKE: conclusion}))
    assert item["status"] == "MEASURED_FAIL"
    assert item["jobsNotPassed"] == {SMOKE: conclusion}


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "None"])
def test_signing_that_ran_and_did_not_succeed_fails_even_on_a_push(conclusion):
    item = judge_frontend(frontend_view(**{ATTEST: conclusion}))
    assert item["status"] == "MEASURED_FAIL"
    assert item["jobsNotPassed"] == {ATTEST: conclusion}


# explicit signing and unknown intent: a skipped signer fails closed


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_a_skipped_signer_fails_when_signing_was_requested(event):
    item = judge_frontend(frontend_view(event), SIGNING_INTENT)
    assert item["status"] == "MEASURED_FAIL"
    assert item["intent"] == SIGNING_INTENT
    assert item["jobsNotPassed"] == {ATTEST: "skipped"}
    assert "intent is not known to exclude it" in item["reason"]


@pytest.mark.parametrize("claimed", [None, UNKNOWN_INTENT, "anything-else"])
def test_a_skipped_signer_fails_on_a_dispatch_whose_inputs_are_unknown(claimed):
    """An adopted dispatch -- run 46857141565 passed `release_id` -- has unreadable inputs."""
    item = judge_frontend(frontend_view("workflow_dispatch"), claimed)
    assert item["status"] == "MEASURED_FAIL"
    assert item["intent"] == UNKNOWN_INTENT


def test_the_intent_rule_only_tightens():
    assert signing_intent("push", None) == PUSH_INTENT
    assert signing_intent("push", CORRELATION_ONLY_INTENT) == PUSH_INTENT
    assert signing_intent("push", SIGNING_INTENT) == SIGNING_INTENT
    assert signing_intent("workflow_dispatch", CORRELATION_ONLY_INTENT) == CORRELATION_ONLY_INTENT
    assert signing_intent("workflow_dispatch", SIGNING_INTENT) == SIGNING_INTENT
    assert signing_intent("workflow_dispatch", None) == UNKNOWN_INTENT
    assert signing_intent("pull_request", CORRELATION_ONLY_INTENT) == UNKNOWN_INTENT


def test_somebody_elses_dispatch_is_never_adopted_for_the_frontend_lane():
    """Codex at 76665674: the explicit release run's identity was adopted and passed.

    Run 46857141565 was a dispatch titled `task_9d38e45c8a94` with `release_id` set. With
    no push run at the SHA, the frontend lane now dispatches its own run rather than adopt
    one whose inputs it cannot read; other lanes still adopt dispatches as before.
    """
    runs, views = push_world()
    release_run = 46857141565
    runs["frontend.yml"] = [{
        "databaseId": release_run, "headSha": LANDED, "headBranch": REF,
        "displayTitle": "task_9d38e45c8a94", "status": "completed", "conclusion": "success",
        "event": "workflow_dispatch", "createdAt": "2026-10-01T01:00:00Z",
    }]
    views[release_run] = frontend_view("workflow_dispatch")
    runs["core.yml"][0]["event"] = "workflow_dispatch"
    views[runs["core.yml"][0]["databaseId"]]["event"] = "workflow_dispatch"
    runner = FakeRunner(runs=runs, views=views)
    observations, facts = go(runner)
    assert "frontend.yml" in facts["dispatchedWorkflows"]
    assert observations["frontend"]["runId"] != release_run
    assert observations["frontend"]["intent"] == CORRELATION_ONLY_INTENT
    assert "core.yml" in facts["adoptedWorkflows"], "a lane without a gated job changed"


def test_an_adopted_run_is_never_vouched_for_as_correlation_only():
    """Only a run the tool dispatched gets the correlation-only claim; adoption gets none."""
    runs, views = push_world()
    calls = []
    import tools.post_landing_verify as module

    original = module.judge_lane

    def spy(*args, **kwargs):
        calls.append((args[0]["key"], kwargs.get("intent")))
        return original(*args, **kwargs)

    module.judge_lane = spy
    try:
        go(FakeRunner(runs=runs, views=views))
        adopted = dict(calls)
        calls.clear()
        go(FakeRunner(runs=runs, views=views), always_dispatch=True)
        dispatched = dict(calls)
    finally:
        module.judge_lane = original
    assert adopted["frontend"] is None
    assert dispatched["frontend"] == CORRELATION_ONLY_INTENT


# scope of the exception


def test_a_required_job_can_never_be_excused_as_gated():
    lane = {"key": "x", "workflow": "x.yml", "jobs": {"frontend": 1},
            "gatedJobs": {"frontend": "release_id"}}
    view = {"headSha": LANDED, "headBranch": REF, "event": "push",
            "jobs": [{"name": "frontend", "conclusion": "skipped"}]}
    assert judge_lane(lane, 1, view, LANDED, REF, event="push")["status"] == "MEASURED_FAIL"


def test_a_signer_row_is_excused_only_in_its_own_lane():
    runs, views = push_world()
    views[runs["core.yml"][0]["databaseId"]]["jobs"].append({"name": ATTEST, "conclusion": "skipped"})
    observations, _ = go(FakeRunner(runs=runs, views=views))
    assert observations["core"]["status"] == "MEASURED_FAIL"
    assert observations["core"]["skippedJobs"] == [ATTEST]


# the configuration is held to the workflow files


def _workflow_jobs(lane):
    import yaml

    return yaml.load(workflow_text(lane), Loader=yaml.BaseLoader)["jobs"]


def test_gated_jobs_are_exactly_the_input_gated_ones():
    """Both directions: an unlisted input-gated job would fail every landing, and a listed
    job that no longer reads its input would be an exception nobody needs."""
    import re

    for lane in LANES:
        jobs = _workflow_jobs(lane)
        gated = {job_id for job_id, job in jobs.items() if "inputs." in str(job.get("if", ""))}
        listed = lane.get("gatedJobs", {})
        assert set(listed) == gated, (lane["workflow"], sorted(listed), sorted(gated))
        for job_id, gate_input in listed.items():
            condition = str(jobs[job_id]["if"])
            assert re.search(rf"inputs\.{gate_input}\s*!=\s*''", condition), condition
            assert "github.event_name == 'workflow_dispatch'" in condition, condition
            assert gate_input != "correlation_id"
            assert job_id not in lane["jobs"], "a required job cannot be gated"


def test_reported_job_names_match_the_workflow():
    for lane in LANES:
        jobs = _workflow_jobs(lane)
        for job_id, name in lane.get("jobNames", {}).items():
            assert job_id in lane["jobs"]
            assert jobs[job_id].get("name") == name, (lane["workflow"], job_id)
        for job_id in lane["jobs"]:
            if job_id not in lane.get("jobNames", {}):
                assert jobs[job_id].get("name", job_id) == job_id, (
                    f"{job_id} sets a name GitHub will report; add it to jobNames"
                )


def test_the_tool_dispatches_with_correlation_id_and_nothing_else():
    """If it ever passed a gate input, its own dispatch would no longer be non-signing."""
    runs, views = push_world()
    runner = FakeRunner(runs=runs, views=views)
    go(runner, always_dispatch=True)
    passed_inputs = {
        arg.split("=", 1)[0]
        for call in runner.ran("gh", "workflow", "run")
        for flag, arg in zip(call, call[1:]) if flag == "-f"
    }
    assert passed_inputs == {"correlation_id"}


def test_the_frontend_criterion_names_the_gate():
    assert f"{ATTEST} must be present" in CRITERIA["frontend"]
    assert "portal-runtime-smoke" in CRITERIA["frontend"]
    assert "must be present" not in CRITERIA["core"]


# --- raw rows before collapsing, and matrix legs by identity (Codex at cda62008) ------

BACKEND = next(lane for lane in LANES if lane["key"] == "backend")


def lane_view(rows, event="push"):
    return {"status": "completed", "conclusion": "success", "headSha": LANDED,
            "headBranch": REF, "event": event,
            "jobs": [{"name": n, "conclusion": c} for n, c in rows]}


def judge_rows(lane, rows, event="push", intent=None):
    return judge_lane(lane, 777, lane_view(rows, event), LANDED, REF, event=event, intent=intent)


@pytest.mark.parametrize("first", ["failure", "skipped", "cancelled", "success"])
def test_two_rows_of_one_backend_leg_without_the_other_fail(first):
    """Codex: two `backend (3.12)` rows plus mlflow-live, 3.14 absent, passed even when the
    first 3.12 row failed -- the raw count met two and the dict kept the later success."""
    item = judge_rows(BACKEND, [("backend (3.12)", first), ("backend (3.12)", "success"),
                                ("mlflow-live", "success")])
    assert item["status"] == "MEASURED_FAIL"
    assert item["duplicateJobs"] == ["backend (3.12)"]
    assert ["backend (3.12)", first] in item["jobRows"], "the masked row is recorded"


def test_a_wrong_leg_does_not_stand_in_for_a_missing_one():
    item = judge_rows(BACKEND, [("backend (3.12)", "success"), ("backend (3.13)", "success"),
                                ("mlflow-live", "success")])
    assert item["status"] == "MEASURED_FAIL"
    assert item["missingJobs"] == {
        "backend": {"expected": 2, "found": 1, "missing": ["backend (3.14)"]}
    }


@pytest.mark.parametrize("order", ["failed-first", "failed-last"])
@pytest.mark.parametrize("name", ["frontend", SMOKE])
def test_a_duplicated_frontend_or_smoke_row_fails_in_either_order(name, order):
    pair = [(name, "failure"), (name, "success")]
    rows = [(n, c) for n, c in (row for row in jobs_of_rows(FRONTEND)) if n != name]
    rows += pair if order == "failed-first" else pair[::-1]
    item = judge_rows(FRONTEND, rows)
    assert item["status"] == "MEASURED_FAIL"
    assert item["duplicateJobs"] == [name]


@pytest.mark.parametrize("order", ["success-first", "success-last"])
def test_two_successful_rows_of_one_name_are_still_refused(order):
    """Even agreeing duplicates: the tool cannot know which run they describe."""
    rows = jobs_of_rows(FRONTEND) + [(SMOKE, "success")]
    item = judge_rows(FRONTEND, rows if order == "success-last" else rows[::-1])
    assert item["status"] == "MEASURED_FAIL"
    assert item["duplicateJobs"] == [SMOKE]


def jobs_of_rows(lane, **kwargs):
    return [(row["name"], row["conclusion"]) for row in jobs_of(lane, **kwargs)]


# valid complete controls, under the names hosted runs actually report


def test_the_hosted_backend_names_pass():
    """Run 46839561074 reported `backend (3.12)`, `backend (3.14)` (and mlflow-live)."""
    item = judge_rows(BACKEND, [("backend (3.12)", "success"), ("backend (3.14)", "success"),
                                ("mlflow-live", "success")])
    assert item["status"] == "MEASURED_PASS", item


@pytest.mark.parametrize("event,intent", [("push", None),
                                          ("workflow_dispatch", CORRELATION_ONLY_INTENT)])
def test_the_hosted_frontend_names_pass_with_signing_skipped(event, intent):
    """Run 46857141565 reported `frontend`, the smoke under its `name:`, and the signer."""
    item = judge_rows(FRONTEND, [("frontend", "success"), (SMOKE, "success"),
                                 (ATTEST, "skipped")], event, intent)
    assert item["status"] == "MEASURED_PASS", item


def test_the_hosted_frontend_names_pass_when_signing_ran():
    item = judge_rows(FRONTEND, [("frontend", "success"), (SMOKE, "success"),
                                 (ATTEST, "success")], "workflow_dispatch")
    assert item["status"] == "MEASURED_PASS", item


def test_every_hosted_single_job_lane_passes_under_its_reported_name():
    for lane in LANES:
        if lane["key"] in {"backend", "frontend"}:
            continue
        rows = [(name, "success") for job_id in lane["jobs"] for name in expected_rows(lane, job_id)]
        assert judge_rows(lane, rows)["status"] == "MEASURED_PASS", lane["key"]


def test_matrix_legs_are_the_workflow_matrix():
    """Legs are held to the file, and a counted job without legs is a single row."""
    for lane in LANES:
        jobs = _workflow_jobs(lane)
        for job_id, count in lane["jobs"].items():
            matrix = (jobs[job_id].get("strategy") or {}).get("matrix") or {}
            legs = lane.get("matrixLegs", {}).get(job_id)
            if count == 1:
                assert legs is None and not matrix, (lane["workflow"], job_id)
                continue
            assert len(matrix) == 1, "only a one-axis matrix is named by its values"
            (values,) = matrix.values()
            assert list(legs) == list(values) and len(legs) == count, (lane["workflow"], job_id)
