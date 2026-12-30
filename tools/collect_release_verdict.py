"""Collect one verdict for a release candidate from everything that ran on its exact SHA.

A green workflow is not a verdict: several workflows upload a failing report and still succeed.
This tool reads the reports, the JUnit files and the job logs, and compares them with
``tools/release-verdict-policy.json``:

    python tools/collect_release_verdict.py fetch --sha <40 hex> --out <new folder>
    python tools/collect_release_verdict.py judge --sha <40 hex> --out <the same folder>

``fetch`` only reads GitHub (through ``gh``). ``judge`` uses nothing but the saved files, so
anybody can repeat it. It writes ``verdict.json`` and ``verdict.md`` into the folder.

* Every job in the policy must have run on this SHA. Its newest execution counts; earlier
  failures stay visible. A job that is missing, skipped, cancelled or running is not a pass.
* Every report in the policy must state one of its passing values. UNMEASURED, NOT_OBSERVED and
  every other value is not a pass. A report that names a verdict and is not in the policy fails.
* Every test file of this SHA must appear in a JUnit file or belong to a lane that proves it.
* Every test file that Backend leaves to Core must have a passed test in Core's JUnit files.
* Every test that was skipped somewhere must have passed somewhere else on this SHA, and every
  test in ``requiredTests`` must have passed. A lane marked ``optional`` may be absent; when it
  ran it is judged like the others.
* An exception never turns into a pass. It is listed with its reason, and one that no longer
  matches what was observed fails, so the list cannot grow stale.

Exit 0: everything passed except listed exceptions. Exit 1: something differs. Exit 2: the
input could not be read.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "tools/release-verdict-policy.json"
SHA_FIELDS = ("sourceHeadSha", "codeSha", "sourceSHA", "releaseSha", "sourceCommitSha", "sourceSha",
              "productSha", "productRevision")
COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b")
PYTEST = re.compile(r"(?:^|\s)=*\s*((?:\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)(?:, )?)+)"
                    r" in [\d.]+s")
VITEST = re.compile(r"^\s*Tests\s+(.*\d+ passed.*)$")
NODE_TEST = re.compile(r"^(?:#|\u2139) (pass|fail|skipped) (\d+)\s*$")
GO_TEST = re.compile(r"^--- (PASS|FAIL|SKIP): (\w+) ")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class Unreadable(RuntimeError):
    """The input is missing or malformed; nothing was judged."""


# ---------------------------------------------------------------- fetch

def _gh(*arguments: str) -> bytes:
    done = subprocess.run(["gh", *arguments], check=False, capture_output=True, timeout=600)
    if done.returncode:
        raise Unreadable(f"gh {arguments[0]} failed: {done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def _pages(repository: str, path: str, key: str) -> list[dict]:
    raw = _gh("api", "--paginate", "--slurp", f"repos/{repository}/{path}")
    return [row for page in json.loads(raw) for row in page[key]]


def fetch(sha: str, out: Path, policy: dict) -> None:
    repository = policy["repository"]
    runs = []
    for run in _pages(repository, f"actions/runs?head_sha={sha}&per_page=100", "workflow_runs"):
        runs.append({"id": run["id"], "workflow": Path(run["path"]).name, "sha": run["head_sha"],
                     "event": run["event"], "attempt": run["run_attempt"], "createdAt": run["created_at"],
                     "status": run["status"], "conclusion": run["conclusion"]})

    def details(run: dict) -> None:
        run["jobs"] = [{key: job[key] for key in ("id", "name", "status", "conclusion", "started_at")}
                       | {"steps": [{key: step[key] for key in ("name", "status", "conclusion")} for step in job["steps"]]}
                       for job in _pages(repository, f"actions/runs/{run['id']}/jobs?per_page=100", "jobs")]
        run["artifacts"] = [{"name": a["name"], "bytes": a["size_in_bytes"], "expired": a["expired"]}
                            for a in _pages(repository, f"actions/runs/{run['id']}/artifacts?per_page=100", "artifacts")]

    def artifact(run: dict, name: str) -> None:
        target = out / "artifacts" / str(run["id"]) / name
        if not target.exists():
            _gh("run", "download", str(run["id"]), "-R", repository, "-n", name, "-D", str(target))

    def log(job: dict) -> None:
        target = out / "logs" / f"{job['id']}.log"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_gh("api", "--allow-escape-sequences", f"repos/{repository}/actions/jobs/{job['id']}/logs"))

    out.mkdir(parents=True, exist_ok=True)
    skipped = re.compile("|".join(policy["artifactsNotRead"]) or "$^")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(details, runs))
        work = [pool.submit(artifact, run, a["name"]) for run in runs for a in run["artifacts"]
                if not a["expired"] and not skipped.search(a["name"])]
        work += [pool.submit(log, job) for run in runs for job in run["jobs"]
                 if job["status"] == "completed" and job["conclusion"] in ("success", "failure")]
        for item in work:
            item.result()
    tree = json.loads(_gh("api", f"repos/{repository}/git/trees/{sha}?recursive=1"))
    if tree["truncated"]:
        raise Unreadable("the file list of this SHA is incomplete")
    files = sorted(row["path"] for row in tree["tree"] if re.fullmatch(r"tests/(.*/)?test_[^/]*\.py", row["path"]))
    (out / "runs.json").write_text(json.dumps({"sha": sha, "testFiles": files, "runs": runs}, indent=1) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- read

def log_counts(text: str) -> tuple[dict[str, int], dict[str, set[str]]]:
    """Totals of all test summaries in one job log, and the Go tests it names."""
    totals: dict[str, int] = defaultdict(int)
    go: dict[str, set[str]] = defaultdict(set)
    for line in text.splitlines():
        line = ANSI.sub("", re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ", "", line)).rstrip()
        found = PYTEST.search(line) or VITEST.match(line)
        if found:
            for number, word in COUNT.findall(found[1].replace(" | ", ", ")):
                totals["error" if word.startswith("error") else word] += int(number)
        elif node := NODE_TEST.match(line):
            totals[{"pass": "passed", "fail": "failed"}.get(node[1], node[1])] += int(node[2])
        elif case := GO_TEST.match(line):
            go[case[1]].add(case[2])
    return dict(totals), dict(go)


def junit(path: Path) -> dict[str, dict[str, str]]:
    """outcome -> {test identity: message}"""
    result: dict[str, dict[str, str]] = {"passed": {}, "failed": {}, "skipped": {}}
    try:
        cases = list(ET.parse(path).iter("testcase"))
    except ET.ParseError:
        raise Unreadable(f"{path.name} is not a JUnit file") from None
    for case in cases:
        name = f"{case.get('classname') or path.stem}::{case.get('name')}"
        bad = case.find("failure") if case.find("failure") is not None else case.find("error")
        skip = case.find("skipped")
        if bad is not None:
            result["failed"][name] = (bad.get("message") or "")[:200]
        elif skip is not None:
            result["skipped"][name] = (skip.get("message") or "").strip()
        else:
            result["passed"][name] = ""
    return result


def field(document, path: str):
    for part in path.split("."):
        if isinstance(document, list) and part.isdigit() and int(part) < len(document):
            document = document[int(part)]
        elif isinstance(document, dict) and part in document:
            document = document[part]
        else:
            return None
    return document


# ---------------------------------------------------------------- judge

def _newest(runs: list[dict], workflow: str, pattern: str) -> tuple[list[tuple[dict, dict]], int]:
    """All executions of a job on this SHA, newest first; and how many of them were only skipped."""
    found, passed_over = [], 0
    for run in sorted(runs, key=lambda r: (r["createdAt"], r["id"]), reverse=True):
        if run["workflow"] != workflow:
            continue
        for job in run["jobs"]:
            if re.fullmatch(pattern, job["name"]):
                if job["conclusion"] in ("skipped", "cancelled"):
                    passed_over += 1
                else:
                    found.append((run, job))
    return found, passed_over


def judge(sha: str, folder: Path, policy: dict) -> dict:
    try:
        saved = json.loads((folder / "runs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Unreadable("runs.json is missing or malformed; run fetch first") from None
    if saved["sha"] != sha or any(run["sha"] != sha for run in saved["runs"]):
        raise Unreadable("the saved runs belong to another SHA")
    runs = saved["runs"]
    problems: list[dict] = []
    exceptions = [dict(item, seen=False) for item in policy["exceptions"]]
    rows, chosen, by_job = [], {}, {}

    def differs(kind: str, subject: str, detail: str, value: str | None = None) -> None:
        """Record a difference, unless an exception names exactly this one."""
        for item in exceptions:
            if (item["kind"], item["subject"]) == (kind, subject) and item.get("value") in (None, value):
                item["seen"] = True
                item["observed"] = detail
                return
        problems.append({"kind": kind, "subject": subject, "detail": detail})

    listed = [(entry, job) for entry in policy["runs"] for job in entry["jobs"]]
    for entry, wanted in listed:
        name = f"{entry['workflow']} / {wanted['name']}"
        found, passed_over = _newest(runs, entry["workflow"], wanted.get("pattern") or re.escape(wanted["name"]))
        row = {"title": entry["title"], "job": name, "run": None, "state": "not run", "tests": {}, "stepsNotRun": [],
               "earlierFailures": [run["id"] for run, job in found[1:] if job["conclusion"] == "failure"]}
        rows.append(row)
        if not found:
            if entry.get("optional"):
                rows.pop()
                continue
            differs("job", name, "never ran on this SHA" + (" (only skipped or cancelled)" if passed_over else ""), "not run")
            continue
        run, job = found[0]
        chosen[job["id"]] = (run, job)
        by_job[name] = run["id"]
        row.update(run=run["id"], state=job["conclusion"] or job["status"])
        if job["conclusion"] != "success":
            failed = [step["name"] for step in job["steps"] if step["conclusion"] == "failure"]
            row["stepsNotRun"] = [step["name"].splitlines()[0] for step in job["steps"] if step["conclusion"] == "skipped"
                                  and not step["name"].startswith("Post ")]
            differs("job", name, f"{row['state']}" + (f" at: {'; '.join(failed)}" if failed else ""), row["state"])
        steps = {step["name"]: step["conclusion"] for step in job["steps"]}
        for step in wanted.get("steps", []):
            if steps.get(step) != "success":
                differs("step", f"{name} / {step}", f"{steps.get(step) or 'absent'}", steps.get(step) or "absent")
        log = folder / "logs" / f"{job['id']}.log"
        if log.is_file():
            totals, _go = log_counts(log.read_text(encoding="utf-8", errors="replace"))
            row["tests"] = totals
            if job["conclusion"] == "success" and (totals.get("failed") or totals.get("error")) and not wanted.get("failuresExpected"):
                differs("count", name, f"the log reports {totals}", "failed")
            if totals.get("passed", 0) < wanted.get("minimumPassed", 0):
                differs("count", name, f"{totals.get('passed', 0)} passed, at least {wanted['minimumPassed']} required", "too few")
        elif job["conclusion"] == "success":
            differs("count", name, "the log was not saved", "no log")

    patterns = [(entry["workflow"], wanted.get("pattern") or re.escape(wanted["name"])) for entry, wanted in listed]
    for run in runs:
        for job in run["jobs"]:
            if job["conclusion"] not in ("skipped", "cancelled") and not any(
                    run["workflow"] == workflow and re.fullmatch(pattern, job["name"]) for workflow, pattern in patterns):
                differs("unlisted", f"{run['workflow']} / {job['name']}", f"ran in {run['id']} and is not in the policy")

    # ---- reports and tests of the chosen runs only
    chosen_runs = {run["id"]: run for run, _job in chosen.values()}
    outcomes: dict[str, dict[str, list]] = {key: defaultdict(list) for key in ("passed", "failed", "skipped")}
    reports, junit_rows, handed_over = [], [], []
    for entry in policy["runs"]:
        mine = {run["id"] for run, job in chosen.values() if run["workflow"] == entry["workflow"]}
        if entry.get("optional") and not mine:
            continue
        for wanted in entry.get("reports", []):
            # A report of one matrix case comes from the run chosen for that case, not from an older one.
            sources = mine if "job" not in wanted else {by_job.get(f"{entry['workflow']} / {wanted['job']}")} - {None}
            matches = [path for run in sorted(sources) for path in (folder / "artifacts" / str(run)).rglob("*")
                       if path.is_file() and re.fullmatch(wanted["file"], path.name)
                       and re.fullmatch(wanted.get("artifact", ".*"), path.relative_to(folder / "artifacts" / str(run)).parts[0])]
            subject = f"{entry['workflow']} / {wanted['title']}"
            if len(matches) < wanted.get("count", 1):
                differs("report", subject, f"{len(matches)} of {wanted.get('count', 1)} reports", "missing")
            for path in matches:
                try:
                    document = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError:
                    differs("report", subject, "not JSON", "unreadable")
                    continue
                shas = {document[key] for key in SHA_FIELDS if isinstance(document, dict) and isinstance(document.get(key), str)}
                if shas - {sha}:
                    differs("report", subject, "the report belongs to another SHA", "other SHA")
                for where, workflow in wanted.get("filesRunIn", {}).items():
                    names = field(document, where)
                    if not isinstance(names, list) or not names:
                        differs("report", subject, f"{where} names no file", "no file")
                        names = []
                    handed_over += [(path, workflow) for path in names]
                for where, accepted in wanted["pass"].items():
                    value = field(document, where)
                    reports.append({"report": subject, "field": where, "value": value})
                    if not any(type(value) is type(one) and value == one for one in accepted):
                        differs("report", subject, f"{where}={json.dumps(value, ensure_ascii=False)}", str(value))
        for wanted in entry.get("junit", []):
            subject = f"{entry['workflow']} / {wanted['file']}"
            files = [path for run in sorted(mine) for path in sorted((folder / "artifacts" / str(run)).rglob("*.xml"))
                     if re.fullmatch(wanted["file"], path.name)]
            if len(files) < wanted.get("count", 1):
                differs("count", subject, f"{len(files)} of {wanted.get('count', 1)} JUnit files", "missing")
            for path in files:
                ran = len(junit(path)["passed"])
                if ran < wanted["minimumPassed"]:
                    differs("count", subject, f"{ran} passed, at least {wanted['minimumPassed']} required", "too few")
        known = [re.compile(w["file"]) for w in entry.get("reports", [])] + [re.compile(p) for p in entry.get("supporting", [])]
        for run in sorted(mine):
            for path in sorted((folder / "artifacts" / str(run)).rglob("*.json")):
                if any(pattern.fullmatch(path.name) for pattern in known):
                    continue
                try:
                    document = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError:
                    continue
                if isinstance(document, dict) and "verdict" in document:
                    differs("unlisted", f"{entry['workflow']} / {path.name}", f"states {document['verdict']} and is not in the policy")
    for run in chosen_runs.values():
        base = folder / "artifacts" / str(run["id"])
        for path in sorted(base.rglob("*.xml")):
            found = junit(path)
            relative = path.relative_to(base).as_posix().replace(sha, "SHA")
            if not any(found.values()):
                continue
            junit_rows.append({"workflow": run["workflow"], "run": run["id"], "file": relative,
                               **{key: len(value) for key, value in found.items()}})
            for key, tests in found.items():
                for test, message in tests.items():
                    outcomes[key][test].append((run["workflow"], message))
        for path in sorted(base.rglob("*.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                event = json.loads(line) if line.startswith("{") else {}
                if event.get("Test") and event.get("Action") in ("pass", "fail", "skip"):
                    key = {"pass": "passed", "fail": "failed", "skip": "skipped"}[event["Action"]]
                    outcomes[key][f"go::{event['Test']}"].append((run["workflow"], ""))
        for path in sorted(base.rglob("*.log")):
            for state, tests in log_counts(path.read_text(encoding="utf-8", errors="replace"))[1].items():
                for test in tests:
                    outcomes[{"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}[state]][f"go::{test}"].append((run["workflow"], ""))

    for run, job in chosen.values():
        log = folder / "logs" / f"{job['id']}.log"
        if log.is_file():
            for state, tests in log_counts(log.read_text(encoding="utf-8", errors="replace"))[1].items():
                for test in tests:
                    outcomes[{"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}[state]][f"go::{test}"].append((run["workflow"], ""))

    for item in policy["requiredTests"]:
        if not any(re.fullmatch(item["test"], test) for test in outcomes["passed"]):
            differs("required test", item["test"], f"did not pass on this SHA; {item['reason']}", "not passed")
    for test, where in sorted(outcomes["failed"].items()):
        differs("test", test, f"failed in {', '.join(sorted({w for w, _ in where}))}: {where[0][1]}", "failed")
    # Lanes that write no JUnit file prove a skipped test by the summary of their own job.
    succeeded = {row["job"]: row for row in rows if row["state"] == "success"}
    elsewhere = {}
    for item in policy["provenByJob"]:
        row = succeeded.get(item["job"])
        if row and row["tests"].get("passed", 0) >= item["minimumPassed"] and not row["tests"].get("skipped"):
            elsewhere[item["test"]] = item["job"]
    never = []
    for test, where in sorted(outcomes["skipped"].items()):
        if test in outcomes["passed"] or any(re.fullmatch(pattern, test) for pattern in elsewhere):
            continue
        never.append({"test": test, "reasons": sorted({message for _, message in where})})
        differs("test", test, f"ran nowhere: {'; '.join(never[-1]['reasons'])}", "never ran")

    # Files that one suite leaves to another must have run there, by name.
    passed_in = {(workflow, test.split("::")[0]) for test, where in outcomes["passed"].items() for workflow, _ in where}
    left = []
    for path, workflow in handed_over:
        module = path.removesuffix(".py").replace("/", ".")
        ran = any(where == workflow and (name == module or name.startswith(module + ".")) for where, name in passed_in)
        left.append({"file": path, "workflow": workflow, "ran": ran})
        if not ran:
            differs("test file", path, f"left to {workflow}, where none of its tests passed", "not run there")

    observed = {row["report"] for row in reports}
    # A file that every suite ignored leaves no skipped case behind, only silence.
    recorded = {test.split("::")[0] for tests in outcomes.values() for test in tests}
    silent = []
    for path in saved["testFiles"]:
        module = path.removesuffix(".py").replace("/", ".")
        if not any(name == module or name.startswith(module + ".") for name in recorded) and not any(
                re.fullmatch(pattern, module + "::") for pattern in elsewhere):
            silent.append(path)
            differs("test file", path, "no test of this file was recorded as run or skipped", "silent")

    for item in exceptions:
        # A report that never appeared is already a difference of its own.
        if not item["seen"] and (item["kind"] != "report" or item["subject"] in observed):
            problems.append({"kind": "stale exception", "subject": item["subject"], "detail": "nothing matched it any more"})
    return {"schemaVersion": "1.0.0", "sha": sha, "verdict": "PASS_WITH_EXCEPTIONS" if exceptions and not problems
            else "FAIL" if problems else "PASS", "problems": problems, "exceptions": exceptions, "jobs": rows,
            "reports": reports, "junit": junit_rows, "neverRan": never, "silentFiles": silent, "filesLeftToAnotherSuite": left, "limitations": policy["limitations"],
            "totals": {"distinctPassed": len(outcomes["passed"]), "distinctSkippedSomewhere": len(outcomes["skipped"])}}


def markdown(result: dict) -> str:
    def cell(value) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    lines = [f"# 후보 `{result['sha']}` 판정: **{result['verdict']}**", "",
             "초록 표시가 아니라 보고서와 기록에 적힌 값으로 판정했습니다.", "", f"## 어긋난 것 {len(result['problems'])}건", ""]
    nowhere = {test["test"] for test in result["neverRan"]}
    listed_below = [p for p in result["problems"] if p["kind"] == "test" and p["subject"] in nowhere]
    lines += [f"- [{p['kind']}] {cell(p['subject'])}: {cell(p['detail'])}" for p in result["problems"] if p not in listed_below]
    lines += [f"- [test] 어디서도 돌지 않은 시험 {len(listed_below)}건 (아래 목록, 예외 제외)"] if listed_below else []
    lines += [] if result["problems"] else ["- 없음"]
    lines += ["", f"## 예외 {len(result['exceptions'])}건 (통과로 세지 않음)", ""]
    lines += [f"- [{e['kind']}] {cell(e['subject'])}: {cell(e['reason'])}" + (f" (관측: {cell(e['observed'])})" if e["seen"] else " (이번 실행에는 없음)")
              for e in result["exceptions"]] or ["- 없음"]
    lines += ["", "## 작업", "", "| 작업 | 실행 | 상태 | 통과 | 건너뜀 | 이전 실패 |", "|---|---|---|---|---|---|"]
    for row in result["jobs"]:
        lines.append(f"| {cell(row['job'])} | {row['run'] or '-'} | {row['state']} | {row['tests'].get('passed', '-')} | "
                     f"{row['tests'].get('skipped', 0)} | {', '.join(map(str, row['earlierFailures'])) or '-'} |")
    for row in result["jobs"]:
        if row["stepsNotRun"]:
            lines += ["", f"### {row['job']}에서 실패 뒤에 돌지 않은 단계", "", *(f"- {cell(step)}" for step in row["stepsNotRun"])]
    lines += ["", "## 보고서", "", "| 보고서 | 항목 | 값 |", "|---|---|---|"]
    lines += [f"| {cell(r['report'])} | {r['field']} | {cell(json.dumps(r['value'], ensure_ascii=False))} |" for r in result["reports"]]
    lines += ["", "## JUnit", "", "| 파일 | 실행 | 통과 | 실패 | 건너뜀 |", "|---|---|---|---|---|"]
    lines += [f"| {r['workflow']} / {cell(r['file'])} | {r['run']} | {r['passed']} | {r['failed']} | {r['skipped']} |" for r in result["junit"]]
    lines += ["", f"## 어디서도 돌지 않은 시험 {len(result['neverRan'])}건", ""]
    lines += [f"- `{n['test']}`: {cell('; '.join(n['reasons']))}" for n in result["neverRan"]] or ["- 없음"]
    lines += ["", "## 이 판정이 말하지 않는 것", "", *(f"- {cell(item)}" for item in result["limitations"]), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("fetch", "judge"))
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--policy", type=Path, default=POLICY)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
            raise Unreadable("--sha needs the full commit SHA")
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        if args.command == "fetch":
            fetch(args.sha, args.out, policy)
            return 0
        result = judge(args.sha, args.out, policy)
    except (Unreadable, OSError, ValueError, KeyError) as error:
        print(f"release verdict could not be read: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    (args.out / "verdict.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (args.out / "verdict.md").write_text(markdown(result), encoding="utf-8")
    print(f"{result['verdict']}: {len(result['problems'])} differences, {len(result['exceptions'])} exceptions, "
          f"{len(result['neverRan'])} tests ran nowhere")
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
