"""Collect one verdict for a release candidate from everything that ran on its exact SHA.

A green workflow is not a verdict: several workflows upload a failing report and still succeed.
This tool reads the reports, the JUnit files and the job logs, and compares them with
``tools/release-verdict-policy.json``:

    python tools/collect_release_verdict.py fetch --sha <40 hex> --out <new folder>
    python tools/collect_release_verdict.py judge --sha <40 hex> --out <the same folder> [--on-site <folder>]
    python tools/collect_release_verdict.py starts [--out <folder>]

``fetch`` only reads GitHub (through ``gh``). ``judge`` uses nothing but the saved files, so
anybody can repeat it. It writes ``verdict.json`` and ``verdict.md`` into the folder.
``starts`` shows how each workflow begins on the release branch and fails when one cannot.

There are two lines. ``code`` is what the code and the automatic tests show. ``acceptance`` is
what only physical devices or a person can confirm; ``ACCEPTANCE`` below fixes which report
fields those are and which value each needs, and the policy must repeat it exactly. The release
is complete when both pass.

S12 appears in both lines. On GitHub its items say that the tools and the procedure work: one
disposable host prepared, backed up and recovered. They say nothing about PC3. The same items are
asked again there, in the second line, from a bundle that the same collector wrote on PC3 for this
SHA (``--on-site``). Without that bundle they are open.

* Every job in the policy must have run on this SHA. Its newest execution counts, also when it
  was cancelled; earlier failures stay visible. A job that is missing, skipped, cancelled or
  running is not a pass. Only a job that a successful run left out on purpose is passed over.
* A failed step inside a green job is a difference.
* Only artifacts of the newest attempt count, and only files whose hash ``fetch`` recorded from
  the archive GitHub names. After "re-run failed jobs" the other jobs' artifacts are therefore
  missing: re-run all jobs instead.
* The skipped tests in the logs of a run must be the ones its JUnit files name.
* A run holds exactly the number of report and JUnit files that an entry names, each in the folder where its
  job writes it. What Core copies into its joined evidence has entries of its own.
* Every JUnit file must have one entry in the policy and hold exactly the tests, with their parameters, that
  the entry names for that artifact (``tests``). Where a job gets its case from its settings, the test writes
  the case down and the entry names it (``properties``). A whole suite is compared with what another suite
  collected (``collectedBy``). Two results that changed places are therefore two differences.
* Every report in the policy must state one of its passing values. UNMEASURED, NOT_OBSERVED and
  every other value is not a pass. A report that names a verdict and is not in the policy fails.
* Every test file of this SHA must appear in a JUnit file or belong to a lane that proves it.
* Every test file that Backend leaves to Core must have a passed test in Core's JUnit files.
* Every file that only a special lane runs must have a passed test, by name.
* A passed test is one that a JUnit file, a Go log, or pytest's own ``PASSED`` line names. A
  file name in a command, or a number in a summary, is not one.
* Every test that was skipped somewhere must itself have passed elsewhere on this SHA, and every
  test in ``requiredTests`` must have passed. A lane marked ``optional`` may be absent; when it
  ran it is judged like the others.
* A suite that is split over several jobs (``split``) counts only as a whole: every part must name
  the same collection, every collected test must be in exactly one part, and the joined JUnit file
  must hold the same tests with the same outcomes.
* An exception never turns into a pass. It is listed with its reason, and one that no longer
  matches what was observed fails, so the list cannot grow stale.

Exit 0: both lines passed, except listed exceptions. Exit 1: something differs. Exit 2: the
input could not be read.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "tools/release-verdict-policy.json"
SHA_FIELDS = ("sourceHeadSha", "codeSha", "sourceSHA", "releaseSha", "sourceCommitSha", "sourceSha",
              "productSha", "productRevision")
# These name another object on purpose: the tree, the reviewed design document, or the integration
# commit that the evidence was started from.
OTHER_OBJECTS = re.compile(r"tree|blob|(^|\.)targetRef\.|(^|\.)provenance\.integration_?sha$", re.I)
# Commits that the Git case of the disconnect test makes in its own test repository. The keys one by one:
# a single key that holds dots is another place.
TEST_REPOSITORY_COMMITS = (("cases", "70s", "git", "published", "commit"), ("cases", "70s", "git", "history", "server", "commit"))
NAMES_A_COMMIT = re.compile(r"(sha|commit|revision)$", re.I)
COUNT = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)\b")
SUBTESTS = re.compile(r"(\d+) subtests (failed|skipped)\b")
PYTEST = re.compile(r"(?:^|\s)((?:\d+ [a-z]+(?: [a-z]+)?(?:, )?)+) in [\d.]+s")
VITEST = re.compile(r"^\s*Tests\s+(.*\d+ passed.*)$")
NODE_TEST = re.compile(r"^(?:#|\u2139) (pass|fail|skipped) (\d+)\s*$")
# Written by pytest -v, and by -rp or -rA. Both start the line, so an echoed command never matches.
PYTEST_NAME = re.compile(r"^(?:PASSED )?([\w./-]+\.py)::(.+?)(?: PASSED(?: +\[ *\d+%\])?)?$")
GO_TEST = re.compile(r"^\s*--- (PASS|FAIL|SKIP): (\S+)")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


DEVICES, PERSON = "physical devices", "a person"
ON_SITE = "PC3 / S12 인수 증거"
NOT_REPEATED = "묶음은 PASS이지만 원자료로 다시 확인하지 못함"
# The whole second line: what each field needs, and the only value that meets it. A value that a
# test on GitHub can measure does not belong here, except once more for PC3; adding one needs a
# change of this table, of the test that repeats it, and a new review.
ACCEPTANCE = {
    "ac11-accessibility-e2e.yml / 접근성": {
        "payload.observations[metric=manualAcceptanceMissingCount].value": (PERSON, 0),
        "verdict": (PERSON, "MEASURED_PASS")},
    "ac11-aggregate.yml / AC-11 종합": {
        "axes[axis=accessibility-e2e].verdict": (PERSON, "MEASURED_PASS"),
        "axes[axis=actual-pitr-rpo-rto-retention].verdict": (DEVICES, "MEASURED_PASS"),
        "axes[axis=physical-five-node-ac05-placement-load].verdict": (DEVICES, "MEASURED_PASS"),
        "axes[axis=physical-five-node-failure-recovery].verdict": (DEVICES, "MEASURED_PASS"),
        "axes[axis=long-soak].verdict": (DEVICES, "MEASURED_PASS"),
        "verdict": (DEVICES, "MEASURED_PASS")},
    ON_SITE: {
        # Measured on GitHub as well, where they mean that the tools and the procedure work.
        "items.pitr-configuration-possible.status": (DEVICES, "PASS"),
        "items.database-recovery-drill-passed-with-targets.status": (DEVICES, "PASS"),
        "items.verified-backup-in-retention.status": (DEVICES, "PASS"),
        "items.operational-inputs-present.status": (DEVICES, "PASS"),
        "items.admission-gates-observed-open.status": (DEVICES, "PASS"),
        # Only there.
        "items.authenticated-browser-acceptance-on-physical-node.status": (DEVICES, "PASS"),
        "items.five-node-full-journey.status": (DEVICES, "PASS"),
        "items.operational-rpo-rto-measured.status": (DEVICES, "PASS"),
        "items.real-pitr-target-time-recovery.status": (DEVICES, "PASS"),
        "items.verified-off-site-backup.status": (DEVICES, "PASS"),
        "items.release-manifest-recorded.status": (PERSON, "PASS"),
        "items.user-acceptance-record-ac12.status": (PERSON, "PASS"),
        "items.known-limitations-recorded.status": (PERSON, "PASS"),
        "verdict": (DEVICES, "PASS")},
}
# The same item written a second time as a JUnit case: (workflow, test) -> (report, field).
ACCEPTANCE_TESTS = {
    ("ac11-accessibility-e2e.yml", "ac11.accessibility::manualAcceptanceMissingCount"):
        ("ac11-accessibility-e2e.yml / 접근성", "payload.observations[metric=manualAcceptanceMissingCount].value"),
}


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


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _current(run: dict) -> list[dict]:
    """The artifacts of the newest attempt, one for each name."""
    newest: dict[str, dict] = {}
    for item in sorted(run["artifacts"], key=lambda a: a["id"]):
        if not item["expired"] and (run["attempt"] == 1 or item["createdAt"] >= run["startedAt"]):
            newest[item["name"]] = item
    return list(newest.values())


def fetch(sha: str, out: Path, policy: dict) -> None:
    repository = policy["repository"]
    runs = []
    for run in _pages(repository, f"actions/runs?head_sha={sha}&per_page=100", "workflow_runs"):
        runs.append({"id": run["id"], "workflow": Path(run["path"].split("@")[0]).name, "sha": run["head_sha"],
                     "repository": repository, "path": run["path"],
                     "event": run["event"], "attempt": run["run_attempt"], "createdAt": run["created_at"],
                     "startedAt": run["run_started_at"], "status": run["status"], "conclusion": run["conclusion"]})

    def details(run: dict) -> None:
        run["jobs"] = [{key: job[key] for key in ("id", "name", "status", "conclusion", "started_at", "run_attempt")}
                       | {"steps": [{key: step[key] for key in ("name", "status", "conclusion")} for step in job["steps"]]}
                       for job in _pages(repository, f"actions/runs/{run['id']}/jobs?per_page=100", "jobs")]
        run["artifacts"] = [{"id": a["id"], "name": a["name"], "digest": a["digest"], "createdAt": a["created_at"],
                             "expired": a["expired"], "expiresAt": a.get("expires_at")}
                            for a in _pages(repository, f"actions/runs/{run['id']}/artifacts?per_page=100", "artifacts")]

    def artifact(run: dict, item: dict) -> None:
        """Take the archive GitHub names now; one saved earlier counts only with the same hash."""
        saved = out / "archives" / f"{item['id']}.zip"
        wanted = (item["digest"] or "").removeprefix("sha256:")
        content = saved.read_bytes() if saved.is_file() else b""
        if not wanted or hashlib.sha256(content).hexdigest() != wanted:
            content = _gh("api", f"repos/{repository}/actions/artifacts/{item['id']}/zip")
            if hashlib.sha256(content).hexdigest() != wanted:
                raise Unreadable(f"artifact {item['id']} does not have the hash GitHub states")
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(content)
        target = out / "artifacts" / str(run["id"]) / item["name"]
        item["files"] = {}
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            for member in archive.infolist():
                if not member.is_dir():
                    path = Path(archive.extract(member, target))
                    item["files"][path.relative_to(target.resolve() if path.is_absolute() and not target.is_absolute() else target).as_posix()] = _hash(path)

    def log(job: dict) -> None:
        # GitHub gives every attempt of a job its own number, so a saved log cannot be an older one.
        target = out / "logs" / f"{job['id']}.log"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_gh("api", "--allow-escape-sequences", f"repos/{repository}/actions/jobs/{job['id']}/logs"))
        job["logSha256"] = _hash(target)

    out.mkdir(parents=True, exist_ok=True)
    skipped = re.compile("|".join(policy["artifactsNotRead"]) or "$^")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(details, runs))
        work = [pool.submit(artifact, run, item) for run in runs for item in _current(run) if not skipped.search(item["name"])]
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
    """Totals of all test summaries in one job log, and the tests it names: outcome -> identities."""
    totals: dict[str, int] = defaultdict(int)
    named: dict[str, set[str]] = defaultdict(set)
    for line in text.splitlines():
        line = ANSI.sub("", re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ", "", line)).rstrip()
        found = PYTEST.search(line) or VITEST.match(line)
        if found:
            for number, word in COUNT.findall(found[1].replace(" | ", ", ")):
                totals["error" if word.startswith("error") else word] += int(number)
            for number, word in SUBTESTS.findall(found[1]):
                totals[word] += int(number)
        elif node := NODE_TEST.match(line):
            totals[{"pass": "passed", "fail": "failed"}.get(node[1], node[1])] += int(node[2])
        elif case := GO_TEST.match(line):
            named[{"PASS": "passed", "FAIL": "failed", "SKIP": "skipped"}[case[1]]].add(f"go::{case[2]}")
        elif (line.startswith("PASSED ") or re.search(r" PASSED(?: +\[ *\d+%\])?$", line)) and (case := PYTEST_NAME.match(line)):
            *classes, test = case[2].split("::") if "[" not in case[2] else case[2].split("[")[0].split("::")
            test += case[2][case[2].index("["):] if "[" in case[2] else ""
            named["passed"].add(".".join([case[1].removesuffix(".py").replace("/", "."), *classes]) + "::" + test)
    return dict(totals), dict(named)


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


def cases(path: Path) -> list[tuple[str, str]]:
    """Every (test identity, outcome) of a JUnit file, repeated ones included."""
    try:
        found = list(ET.parse(path).iter("testcase"))
    except ET.ParseError:
        raise Unreadable(f"{path.name} is not a JUnit file") from None
    return [(f"{case.get('classname')}::{case.get('name')}",
             next((tag for tag in ("error", "failure", "skipped") if case.find(tag) is not None), "passed")) for case in found]


def properties(path: Path) -> dict[str, set[str]]:
    """What the tests wrote down about the case they ran: name -> values."""
    found: dict[str, set[str]] = defaultdict(set)
    for item in ET.parse(path).iter("property"):
        found[item.get("name", "")].add(item.get("value", ""))
    return dict(found)


def dotted(path: str) -> str:
    return path.removesuffix(".py").replace("/", ".")


def owner(name: str, modules: set[str]) -> str:
    """The test file, as a module, that holds this test; its classes are cut off."""
    at = name.split("::")[0]
    while at and at not in modules:
        at = at.rpartition(".")[0]
    return at


def content_problems(path: Path, wanted: dict, expected: Counter) -> list[str]:
    """How this JUnit file differs from the one that exactly this job has to write."""
    found = Counter(name for name, _ in cases(path))
    problems = [f"{len(names)} tests {text}: {', '.join(sorted(names)[:3])}" for text, names in (
        ("of this job are not in it", list(expected - found)),
        ("in it are not this job's, or repeated", list(found - expected))) if names]
    recorded = properties(path)
    return problems + [f"it records {name}={sorted(recorded.get(name, []))}, not {value}"
                       for name, value in wanted.get("properties", {}).items() if recorded.get(name) != {value}]


def identity(node: str) -> str:
    """The name pytest writes into JUnit for a collected test."""
    address, bracket, parameters = node.partition("[")
    module, *names = address.split("::")
    name = f"{'.'.join([module.replace('/', '.').removesuffix('.py'), *names[:-1]])}::{names[-1]}{bracket}{parameters}"
    return re.sub("[^\t\n\r -~\x80-\ud7ff\ue000-\ufffd]",
                  lambda found: f"#x{ord(found[0]):0{2 if ord(found[0]) <= 0xFF else 4}X}", name)


def split_problems(wanted: dict, files: list[tuple[str, Path]]) -> tuple[list[str], set[Path]]:
    """What is wrong with a suite that ran in parts, and the joined copies that repeat its tests."""
    parts = [f"{wanted['part']}{number}" for number in range(wanted["parts"])]
    problems = []
    if unexpected := {name for name, _ in files if name.startswith(wanted["part"])} - set(parts):
        problems.append(f"unknown parts: {', '.join(sorted(unexpected))}")
    collections, ran = [], []
    for part in parts:
        listed = [path for name, path in files if name == part and path.name == wanted["collection"]]
        results = [path for name, path in files if name == part and path.name == wanted["junit"]]
        if len(listed) != 1 or len(results) != 1:
            problems.append(f"{part}: {len(listed)} collections and {len(results)} JUnit files, one of each required")
            continue
        collections.append(json.loads(listed[0].read_text(encoding="utf-8")))
        found = cases(results[0])
        if not found:
            problems.append(f"{part}: no test ran")
        if wanted.get("recorded") and properties(results[0]).get(wanted["recorded"]) != {part.removeprefix(wanted["part"])}:
            problems.append(f"{part}: its JUnit file was written by another part")
        ran += found
    if any(other != collections[0] for other in collections):
        problems.append("the parts collected different tests")
    counted, collected = Counter(name for name, _ in ran), Counter(identity(node) for node in (collections[0] if collections else []))
    for text, names in (("collected more than once", [name for name, count in collected.items() if count > 1]),
                        ("ran in no part", list(collected - counted)),
                        ("ran more than once", [name for name, count in counted.items() if count > 1]),
                        ("ran without being collected", [name for name in counted if name not in collected])):
        if names:
            problems.append(f"{len(names)} tests {text}: {', '.join(sorted(names)[:3])}")
    joined = [path for name, path in files if name == wanted["joined"] and path.name == wanted["junit"]]
    if len(joined) != 1 or Counter(cases(joined[0])) != Counter(ran):
        problems.append(f"{wanted['joined']} / {wanted['junit']} is not the sum of the parts")
    sources = {_hash(path) for name, path in files if name != wanted["joined"]}
    copies = {path for name, path in files if name == wanted["joined"] and (path in joined or _hash(path) in sources)}
    return problems, copies


def ac05_within_limit(summary: Path, recorded: set[Path], sha: str) -> bool:
    """Recompute nearest-rank P95 from the 50 observations in each of six rounds."""
    for ordinal in (1, 2, 3):
        path = summary.with_name(f"legacy-c50-{ordinal}.json")
        if path not in recorded:
            return False
        try:
            wave = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        if (not isinstance(wave, dict) or wave.get("codeSHA") != sha
                or wave.get("concurrency") != 50 or wave.get("requestCount") != 50
                or wave.get("roundsRequested") != 2
                or any(wave.get(key) is not True for key in (
                    "benchmarkComplete", "deterministicExplainAndSnapshot",
                    "snapshotIdStableOnIdempotentReplay", "uniqueFencingTokens", "noOverbooking"))):
            return False
        rounds = wave.get("rounds")
        if not isinstance(rounds, list) or len(rounds) != 2:
            return False
        for index, item in enumerate(rounds, 1):
            if (not isinstance(item, dict) or item.get("name") != f"round-{index}"
                    or item.get("successCount") != 50 or item.get("failureCount") != 0):
                return False
            samples = item.get("samples")
            if not isinstance(samples, list) or len(samples) != 50:
                return False
            latencies = {}
            for sample in samples:
                if not isinstance(sample, dict) or sample.get("status") != "success":
                    return False
                request, ms = sample.get("requestIndex"), sample.get("latencyMs")
                if (type(request) is not int or not 0 <= request < 50
                        or type(ms) not in (int, float) or not 0 <= ms < float("inf")):
                    return False
                latencies[request] = ms
            p95 = item.get("p95AllMs")
            if (len(latencies) != 50 or type(p95) not in (int, float)
                    or not 0 <= p95 <= 2000 or sorted(latencies.values())[47] != p95):
                return False
    return True


def ac07_within_limit(document) -> bool:
    """Recompute from all lane samples, including older reports with a looser pass bit."""
    if not isinstance(document, dict):
        return False
    rows = document.get("rounds")
    if (document.get("livenessTimeoutSeconds") != 45 or document.get("nodesPerRound") != 5
            or document.get("acceptanceShapeRequested") is not True
            or type(document.get("repetitions")) is not int
            or not isinstance(rows, list) or len(rows) < 3 or len(rows) != document["repetitions"]):
        return False
    limit = document.get("maxDetectionSeconds")
    if type(limit) not in (int, float) or not 0 < limit <= 60:
        return False
    delays = []
    for row in rows:
        if not isinstance(row, dict) or row.get("detected") is not True:
            return False
        delay = row.get("detectionDelaySeconds")
        if type(delay) not in (int, float) or not 0 <= delay <= limit:
            return False
        delays.append(delay)
    peak = field(document, "detectionDelaySeconds.max")
    return type(peak) in (int, float) and peak == max(delays)


def ac07_journey_within_limit(document, label: str) -> bool:
    timing = field(document, f"cases.{label}.ac07")
    if not isinstance(timing, dict) or timing.get("limitSeconds") != 60:
        return False
    age = timing.get("heartbeatAgeAtKillSeconds")
    if type(age) not in (int, float) or not 0 <= age <= 60:
        return False
    for surface in ("db", "api"):
        elapsed = field(timing, f"firstOfflineSeconds.{surface}")
        total = field(timing, f"fromHeartbeatSeconds.{surface}")
        if (type(elapsed) not in (int, float) or type(total) not in (int, float)
                or not 0 <= elapsed <= total <= 60 or total != age + elapsed):
            return False
    return True


def field(document, path: str):
    """``a.b.0`` and ``rows[name=x].value``; None when nothing, or more than one row, is there."""
    for part, key, wanted in re.findall(r"([^.\[\]]+)|\[([^=\]]+)=([^\]]+)\]", path):
        if key:
            rows = [row for row in document if isinstance(row, dict) and row.get(key) == wanted] if isinstance(document, list) else []
            if len(rows) != 1:
                return None
            document = rows[0]
        elif isinstance(document, list) and part.isdigit() and int(part) < len(document):
            document = document[int(part)]
        elif isinstance(document, dict) and part in document:
            document = document[part]
        else:
            return None
    return document


def other_commits(document, sha: str, keys: tuple[str, ...] = ()) -> set[str]:
    """Where a report names a commit that is not this one. Positions in lists are left out."""
    if isinstance(document, dict):
        return {found for key, value in document.items() for found in other_commits(value, sha, (*keys, key))}
    if isinstance(document, list):
        return {found for value in document for found in other_commits(value, sha, keys)}
    path = ".".join(keys)
    named = isinstance(document, str) and NAMES_A_COMMIT.search(path) and not OTHER_OBJECTS.search(path) and keys not in TEST_REPOSITORY_COMMITS
    # A field of the known list must hold this SHA, whatever else it holds.
    return {path} if named and document != sha and (path in SHA_FIELDS or re.fullmatch(r"[0-9a-f]{40}", document)) else set()


# ---------------------------------------------------------------- judge

def second_line(policy: dict) -> dict[str, dict[str, tuple]]:
    """What the policy asks of devices and people, in the form of ``ACCEPTANCE``."""
    written: dict[str, dict[str, tuple]] = {}
    named = [(f"{entry['workflow']} / {wanted['title']}", wanted) for entry in policy["runs"] for wanted in entry.get("reports", [])]
    for subject, wanted in named + ([(ON_SITE, policy["onSite"])] if "onSite" in policy else []):
        for row in wanted.get("acceptance", []):
            if len(row["accepted"]) != 1 or row["field"] in written.get(subject, {}):
                raise Unreadable(f"{subject}: {row['field']} needs one row with one accepted value")
            written.setdefault(subject, {})[row["field"]] = (row["needs"], row["accepted"][0])
    return written


def same(value, wanted) -> bool:
    """Equal and of one type: False is not 0."""
    return type(value) is type(wanted) and value == wanted


def on_site_bundle(folder: Path | None, wanted: dict, sha: str) -> tuple[dict | None, str]:
    """The S12 bundle written on PC3 for this SHA, or why there is none to read."""
    if folder is None:
        return None, "PC3에서 만든 묶음을 주지 않음"
    found = [path for path in sorted(folder.glob("*.json")) if re.fullmatch(wanted["file"], path.name)]
    if len(found) != 1:
        return None, f"폴더의 묶음이 {len(found)}개라 하나로 정할 수 없음"
    from check_s12_acceptance_shape import ShapeRefused, check
    try:
        raw = found[0].read_text(encoding="utf-8")
        document = json.loads(raw)
        # The gate GitHub uses: complete items, their own sources, the collector of this tree, a clean checkout of this SHA.
        check(document, raw, expected_head=sha)
    except (ShapeRefused, OSError, ValueError, AttributeError, KeyError, TypeError):
        # Its text can repeat what the file says. tools/check_s12_acceptance_shape.py shows it to whoever holds the file.
        return None, "묶음의 형식, 커밋 또는 출처가 맞지 않음"
    if document["provenance"]["executor"].strip().lower() == "github-actions":
        return None, "GitHub에서 만든 묶음은 PC3를 재지 않음"
    return document, ""


def unconfirmed(document: dict, again: dict | None) -> set[str]:
    """Fields that say PASS for the operating site and were not repeated from its raw files.

    A bundle is text that anybody can write. Its four on-site items count only when
    ``tools/on_site_evidence.py`` reads the raw files and the operating database now and answers the same."""
    from collect_s12_acceptance_evidence import on_site_evidence as site
    held = {f"items.{name}.status" for name in site.ITEMS if document["items"][name]["status"] == "PASS"
            and not site.confirmed(name, document["items"][name], again or {})}
    return held | ({"verdict"} if held else set())


def _newest(runs: list[dict], workflow: str, name: str) -> list[tuple[dict, dict]]:
    """Every execution of a job on this SHA, newest first, whatever its outcome."""
    base = name.split(" (")[0]
    found = []
    for run in sorted(runs, key=lambda r: (r.get("startedAt") or r["createdAt"], r["id"]), reverse=True):
        if run["workflow"] != workflow:
            continue
        # A matrix that never started is listed once, under its bare or unexpanded name.
        jobs = [job for job in run["jobs"] if job["name"] == name] or [
            job for job in run["jobs"] if job["name"] == base or job["name"].startswith(base + " (${{")]
        jobs.sort(key=lambda job: job["conclusion"] == "success")
        if jobs and not (jobs[0]["conclusion"] == "skipped" and run["conclusion"] == "success"):
            found.append((run, jobs[0]))
        elif not jobs and run["conclusion"] not in ("success", "failure"):
            found.append((run, {"id": None, "name": name, "status": run["status"], "conclusion": run["conclusion"], "steps": []}))
    return found


def _files(folder: Path, run: dict) -> list[tuple[str, Path]]:
    """(artifact name, file) for the files that ``fetch`` recorded; anything else in the folder is ignored."""
    result = []
    for item in _current(run):
        for name, digest in sorted(item.get("files", {}).items()):
            path = folder / "artifacts" / str(run["id"]) / item["name"] / name
            if not path.is_file() or _hash(path) != digest:
                raise Unreadable(f"{item['name']}/{name} is not the file that was fetched")
            result.append((item["name"], path))
    return result


def _log(folder: Path, job: dict) -> str | None:
    path = folder / "logs" / f"{job['id']}.log"
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() and _hash(path) == job.get("logSha256") else None


def judge(sha: str, folder: Path, policy: dict, on_site: Path | None = None, again: dict | None = None,
          ac11_field: Path | None = None) -> dict:
    try:
        saved = json.loads((folder / "runs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Unreadable("runs.json is missing or malformed; run fetch first") from None
    if saved["sha"] != sha or any(run["sha"] != sha for run in saved["runs"]):
        raise Unreadable("the saved runs belong to another SHA")
    runs = saved["runs"]
    written = second_line(policy)
    for subject in {**ACCEPTANCE, **written}:
        have, need = written.get(subject, {}), ACCEPTANCE.get(subject, {})
        if have.keys() != need.keys() or any(have[f][0] != need[f][0] or not same(have[f][1], need[f][1]) for f in need):
            raise Unreadable(f"the acceptance items of {subject} are not the reviewed ones")
    files = {run["id"]: _files(folder, run) for run in runs}
    logs = {job["id"]: _log(folder, job) for run in runs for job in run["jobs"]}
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

    # A later publication of this SHA must not mask a failed trial push.
    # A rerun only retains the latest attempt in this bundle, so it cannot prove the first.
    for run in runs:
        if run["workflow"] == "product-browser.yml" and (
            run["conclusion"] != "success" or run["attempt"] != 1
            or any(job["conclusion"] != "success" for job in run["jobs"])
        ):
            differs("attempt", run["workflow"], f"run {run['id']} was not a clean first attempt")
    listed = [(entry, job) for entry in policy["runs"] for job in entry["jobs"]]
    for entry, wanted in listed:
        name = f"{entry['workflow']} / {wanted['name']}"
        eligible = runs
        if entry["workflow"] == "product-browser.yml":
            eligible = [r for r in runs if r.get("event") == "push"]
            for candidate in eligible:
                if candidate["workflow"] == entry["workflow"] and not any(
                    job["name"] == wanted["name"] for job in candidate["jobs"]
                ):
                    differs("job", name, f"missing in push {candidate['id']}")
        found = _newest(eligible, entry["workflow"], wanted["name"])
        row = {"title": entry["title"], "job": name, "run": None, "state": "not run", "tests": {}, "stepsNotRun": [],
               "earlierFailures": [run["id"] for run, job in found[1:] if job["conclusion"] == "failure"]}
        rows.append(row)
        if not found:
            if entry.get("optional"):
                rows.pop()
                continue
            differs("job", name, "never ran on this SHA", "not run")
            continue
        run, job = found[0]
        if job["id"] is not None:
            chosen[job["id"]] = (run, job)
            by_job[name] = run["id"]
        row.update(run=run["id"], state=job["conclusion"] or job["status"])
        if job["conclusion"] != "success":
            failed = [step["name"] for step in job["steps"] if step["conclusion"] == "failure"]
            row["stepsNotRun"] = [step["name"].splitlines()[0] for step in job["steps"] if step["conclusion"] == "skipped"
                                  and not step["name"].startswith("Post ")]
            differs("job", name, f"{row['state']}" + (f" at: {'; '.join(failed)}" if failed else ""), row["state"])
        else:
            for step in job["steps"]:
                if step["conclusion"] not in ("success", "skipped"):
                    differs("step", f"{name} / {step['name']}", f"{step['conclusion'] or step['status']} inside a green job", str(step["conclusion"]))
        steps = {step["name"]: step["conclusion"] for step in job["steps"]}
        for step in wanted.get("steps", []):
            if steps.get(step) != "success":
                differs("step", f"{name} / {step}", f"{steps.get(step) or 'absent'}", steps.get(step) or "absent")
        if logs.get(job["id"]) is not None:
            totals, _named = log_counts(logs[job["id"]])
            row["tests"] = totals
            if job["conclusion"] == "success" and (totals.get("failed") or totals.get("error")) and not wanted.get("failuresExpected"):
                differs("count", name, f"the log reports {totals}", "failed")
            if totals.get("passed", 0) < wanted.get("minimumPassed", 0):
                differs("count", name, f"{totals.get('passed', 0)} passed, at least {wanted['minimumPassed']} required", "too few")
        elif job["conclusion"] == "success":
            differs("count", name, "the log was not saved", "no log")

    known_jobs = {(entry["workflow"], wanted["name"]) for entry, wanted in listed}
    for run in runs:
        for job in run["jobs"]:
            if job["conclusion"] not in ("skipped", "cancelled") and (run["workflow"], job["name"]) not in known_jobs:
                differs("unlisted", f"{run['workflow']} / {job['name']}", f"ran in {run['id']} and is not in the policy")

    # ---- reports and tests of the chosen runs only
    chosen_runs = {run["id"]: run for run, _job in chosen.values()}
    replacements = {}
    if ac11_field is not None:
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from tools.ac11_field_input import Pending, evaluate
            try:
                replacements = evaluate(ac11_field, folder, sha, list(chosen_runs.values()), files)
            except Pending as exc:
                raise Unreadable(str(exc)) from None
        except Unreadable:
            raise
        except Exception:
            raise Unreadable("AC-11 field verification refused") from None

    def matching(wanted: dict, sources: set, kind: str, subject: str) -> list[tuple[int, str, Path]]:
        """(run, artifact, file) of one entry. Each run holds exactly ``count`` of them, each at its own place."""
        found = [(run, artifact, path) for run in sorted(sources) for artifact, path in files[run]
                 if re.fullmatch(wanted["file"], path.name) and re.fullmatch(wanted.get("artifact", ".*"), artifact)]
        for run, number in sorted(Counter(run for run, _, _ in found).items()):
            if number != wanted.get("count", 1):
                differs(kind, subject, f"run {run} holds {number} of them, exactly {wanted.get('count', 1)} allowed", "wrong number")
        for run, artifact, path in found:
            place = path.relative_to(folder / "artifacts" / str(run) / artifact).parent.as_posix()
            if place != wanted.get("folder", "."):
                differs(kind, subject, f"{artifact}/{place}/{path.name} is not where its job writes it", "wrong place")
        return found

    outcomes: dict[str, dict[str, list]] = {key: defaultdict(list) for key in ("passed", "failed", "skipped")}
    contents: dict[tuple, list[dict]] = defaultdict(list)  # (run, artifact, file) -> what the policy says it holds
    reports, junit_rows, handed_over, acceptance, lane_only, copies = [], [], [], [], set(), set()
    for entry in policy["runs"]:
        mine = {run["id"] for run, job in chosen.values() if run["workflow"] == entry["workflow"]}
        if entry.get("optional") and not mine:
            continue
        for wanted in entry.get("reports", []):
            # A report of one matrix case comes from the run chosen for that case, not from an older one.
            sources = mine if "job" not in wanted else {by_job.get(f"{entry['workflow']} / {wanted['job']}")} - {None}
            subject = f"{entry['workflow']} / {wanted['title']}"
            matches = [path for _run, _artifact, path in matching(wanted, sources, "report", subject)]
            documents = []
            if len(matches) < wanted.get("count", 1):
                differs("report", subject, f"{len(matches)} of {wanted.get('count', 1)} reports", "missing")
            for path in matches:
                try:
                    document = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError:
                    differs("report", subject, "not JSON", "unreadable")
                    continue
                if path.name == "s05-legacy-staircase-summary.json":
                    recorded = {p for run in sources for _, p in files[run]}
                    if not ac05_within_limit(path, recorded, sha):
                        differs("report", subject, "AC-05 requires six 50-request P95s at or below 2000 ms", "AC-05")
                if "departureCase" in wanted and not ac07_journey_within_limit(document, wanted["departureCase"]):
                    differs("report", subject, "AC-07 requires DB and API offline within 60 seconds", "AC-07")
                if path.name == "s07-recovery.json" and not ac07_within_limit(document):
                    differs("report", subject, "AC-07 requires every detection within 60 seconds", "AC-07")
                if others := other_commits(document, sha):
                    differs("report", subject, f"the report belongs to another SHA: {', '.join(sorted(others))}", "other SHA")
                else:
                    if path in replacements:
                        checksum, combined = replacements[path]
                        if _hash(path) != checksum:
                            raise Unreadable("AC-11 original changed")
                        documents.append(combined)
                    else:
                        documents.append(document)
                if isinstance(document, dict) and isinstance(document.get("laneOnlyFiles"), list):
                    lane_only.update(document["laneOnlyFiles"])
                for where, workflow in wanted.get("filesRunIn", {}).items():
                    names = field(document, where)
                    if not isinstance(names, list) or not names:
                        differs("report", subject, f"{where} names no file", "no file")
                        names = []
                    # A file that this suite only skips has its own workflow, named one by one.
                    elsewhere = wanted.get("filesRunElsewhere", {})
                    for path in sorted(set(elsewhere) - set(names)):
                        differs("report", subject, f"filesRunElsewhere names {path}, which {where} does not hold", "stale file")
                    handed_over += [(path, elsewhere.get(path, workflow)) for path in names]
                if "passedNames" in wanted:
                    names = field(document, wanted["passedNames"])
                    if not isinstance(names, list) or not names or not all(isinstance(name, str) and "::" in name for name in names):
                        differs("report", subject, f"{wanted['passedNames']} names no passed test", "no test")
                        names = []
                    for name in names:
                        outcomes["passed"][name].append((entry["workflow"], ""))
                for where, accepted in wanted["pass"].items():
                    value = field(document, where)
                    reports.append({"report": subject, "field": where, "value": value})
                    if not any(same(value, one) for one in accepted):
                        differs("report", subject, f"{where}={json.dumps(value, ensure_ascii=False)}", str(value))
            for row in wanted.get("acceptance", []):
                values = [field(document, row["field"]) for document in documents]
                acceptance.append({"report": subject, "field": row["field"], "value": values[0] if len(values) == 1 else values or None,
                                   "needs": row["needs"], "reason": row["reason"],
                                   "met": (entry["workflow"] not in ("ac11-accessibility-e2e.yml", "ac11-aggregate.yml")
                                           or bool(replacements)) and len(values) >= wanted.get("count", 1) and all(
                                       same(value, row["accepted"][0]) for value in values)})
        for wanted in entry.get("junit", []):
            subject = f"{entry['workflow']} / {wanted['file']}"
            sources = mine if "job" not in wanted else {by_job.get(f"{entry['workflow']} / {wanted['job']}")} - {None}
            named = matching(wanted, sources, "count", subject)
            matches = [path for _run, _artifact, path in named]
            for one in named:
                contents[one].append(wanted)
            if len(matches) < wanted.get("count", 1):
                differs("count", subject, f"{len(matches)} of {wanted.get('count', 1)} JUnit files", "missing")
            for path in matches:
                ran = len(junit(path)["passed"])
                if ran < wanted["minimumPassed"]:
                    differs("count", subject, f"{ran} passed, at least {wanted['minimumPassed']} required", "too few")
        if wanted := entry.get("split"):
            for run in sorted(mine):
                found, joined = split_problems(wanted, files[run])
                copies |= joined
                for detail in found:
                    differs("split", f"{entry['workflow']} / {wanted['part']}*", f"run {run}: {detail}")
        known = [re.compile(w["file"]) for w in entry.get("reports", [])] + [re.compile(p) for p in entry.get("supporting", [])]
        for run in sorted(mine):
            for _name, path in files[run]:
                if path.suffix != ".json" or any(pattern.fullmatch(path.name) for pattern in known):
                    continue
                try:
                    document = json.loads(path.read_text(encoding="utf-8-sig"))
                except ValueError:
                    continue
                if isinstance(document, dict) and "verdict" in document:
                    differs("unlisted", f"{entry['workflow']} / {path.name}", f"states {document['verdict']} and is not in the policy")
    # ---- each JUnit file must hold exactly the tests of the job that wrote it
    parts = {run: entry["split"] for entry in policy["runs"] if "split" in entry
             for run in {run["id"] for run, _ in chosen.values() if run["workflow"] == entry["workflow"]}}
    listed_tests = Counter({f"{where}::{name}" for entry in policy["runs"] for wanted in entry.get("junit", [])
                            for where, names in wanted.get("tests", {}).items() for name in names})
    for run in sorted(chosen_runs):
        workflow, suite = chosen_runs[run]["workflow"], parts.get(run)
        for artifact, path in files[run]:
            if path.suffix != ".xml" or (suite and (artifact == suite["joined"] or artifact.startswith(suite["part"]))
                                         and path == folder / "artifacts" / str(run) / artifact / suite["junit"]):
                continue  # a part, or the parts joined: split_problems() compared them with the collection
            subject = f"{workflow} / {artifact.replace(sha, 'SHA')} / {path.name}"
            rules = contents.get((run, artifact, path), [])
            if not rules and any("job" in row and re.fullmatch(row["file"], path.name) and re.fullmatch(row.get("artifact", ".*"), artifact)
                                 for entry in policy["runs"] if entry["workflow"] == workflow for row in entry.get("junit", [])):
                continue  # its job ran again in a newer run, and that result is compared
            if len(rules) != 1:
                differs("unlisted", subject, f"{len(rules)} entries of the policy say which tests it holds, one is required")
                continue
            wanted, rule = rules[0], rules[0].get("collectedBy")
            if rule is None:
                expected = Counter(f"{where}::{name}" for where, names in wanted["tests"].items() for name in names)
            else:
                # A whole suite: every test file of this SHA, except those left to others, as the other suite collected it.
                away = {dotted(name) for name, _ in handed_over} | {dotted(name) for name in rule["without"]}
                modules = {dotted(name) for name in saved["testFiles"]}
                collected = Counter(identity(node) for other, split in parts.items() if chosen_runs[other]["workflow"] == rule["workflow"]
                                    for name, listing in files[other] if name == f"{split['part']}0" and listing.name == split["collection"]
                                    for node in json.loads(listing.read_text(encoding="utf-8")))
                there = {owner(name, modules) for name in collected}
                collected += Counter({name: 1 for name in listed_tests if owner(name, modules) not in there})
                expected = Counter({name: count for name, count in collected.items() if owner(name, modules) in modules - away})
                if unknown := modules - away - {owner(name, modules) for name in expected}:
                    differs("content", subject, f"nothing says which tests these files hold: {', '.join(sorted(unknown)[:5])}")
            for detail in content_problems(path, wanted, expected):
                differs("content", subject, detail)
    if "onSite" in policy:
        document, absent = on_site_bundle(on_site, policy["onSite"], sha)
        held = unconfirmed(document, again) if document else set()
        for row in policy["onSite"]["acceptance"]:
            value = field(document, row["field"]) if document else None
            value = absent if document is None else NOT_REPEATED if row["field"] in held else value
            acceptance.append({"report": ON_SITE, "field": row["field"], "value": value, "needs": row["needs"], "reason": row["reason"],
                               "met": document is not None and row["field"] not in held and same(value, row["accepted"][0])})
    for run in chosen_runs.values():
        base = folder / "artifacts" / str(run["id"])
        paths = [path for _name, path in files[run["id"]]]
        for path in [path for path in paths if path.suffix == ".xml"]:
            found = junit(path)
            if path in replacements:
                checksum, _ = replacements[path]
                if _hash(path) != checksum:
                    raise Unreadable("AC-11 JUnit changed")
                # The importer reproduced this exact XML from the original automatic report.
                # Only its missing-session placeholder is now counted in the combined report.
                placeholder = "ac11.accessibility::manualAcceptanceMissingCount"
                if found["failed"].get(placeholder) == "manual-acceptance-not-supplied":
                    del found["failed"][placeholder]
            relative = path.relative_to(base).as_posix().replace(sha, "SHA")
            if not any(found.values()):
                continue
            junit_rows.append({"workflow": run["workflow"], "run": run["id"], "file": relative,
                               **{key: len(value) for key, value in found.items()}})
            for key, tests in found.items():
                for test, message in tests.items():
                    outcomes[key][test].append((run["workflow"], message))
        for path in [path for path in paths if path.suffix == ".jsonl"]:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                event = json.loads(line) if line.startswith("{") else {}
                if event.get("Test") and event.get("Action") in ("pass", "fail", "skip"):
                    key = {"pass": "passed", "fail": "failed", "skip": "skipped"}[event["Action"]]
                    outcomes[key][f"go::{event['Test']}"].append((run["workflow"], ""))
        for path in [path for path in paths if path.suffix == ".log"]:
            for state, tests in log_counts(path.read_text(encoding="utf-8", errors="replace"))[1].items():
                for test in tests:
                    outcomes[state][test].append((run["workflow"], ""))

    for run, job in chosen.values():
        if logs.get(job["id"]) is not None:
            for state, tests in log_counts(logs[job["id"]])[1].items():
                for test in tests:
                    outcomes[state][test].append((run["workflow"], ""))

    # A skipped test that no JUnit file names could be any test. JUnit writes an expected failure as skipped.
    for run in chosen_runs.values():
        counted = [log_counts(logs[job["id"]])[0] for job in run["jobs"] if logs.get(job["id"]) is not None]
        in_logs = sum(totals.get("skipped", 0) + totals.get("xfailed", 0) for totals in counted)
        named = sum(case.find("skipped") is not None for _name, path in files[run["id"]] if path.suffix == ".xml" and path not in copies
                    for case in ET.parse(path).iter("testcase"))
        if in_logs != named:
            differs("skips", run["workflow"], f"run {run['id']}: the logs report {in_logs} skipped tests, the JUnit files name {named}")

    for item in policy["requiredTests"]:
        if not any(re.fullmatch(item["test"], test) for test in outcomes["passed"]):
            differs("required test", item["test"], f"did not pass on this SHA; {item['reason']}", "not passed")
    unmet = {(row["report"], row["field"]) for row in acceptance if not row["met"]}
    for test, where in sorted(outcomes["failed"].items()):
        # Counted once, in the second line, and only while the report says the same.
        where = [(workflow, message) for workflow, message in where if ACCEPTANCE_TESTS.get((workflow, test)) not in unmet]
        if where:
            differs("test", test, f"failed in {', '.join(sorted({w for w, _ in where}))}: {where[0][1]}", "failed")
    never = []
    for test, where in sorted(outcomes["skipped"].items()):
        if test in outcomes["passed"]:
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

    # A name in a list or in a command is not an execution: each lane file needs a passed test of its own.
    lanes = []
    for path in sorted(lane_only):
        module = path.removesuffix(".py").replace("/", ".")
        shown = sorted({workflow for workflow, name in passed_in if name == module or name.startswith(module + ".")})
        lanes.append({"file": path, "ranIn": shown})
        if not shown:
            differs("lane file", path, "only a special lane runs it, and no test of it is named as passed", "not run")

    observed = {row["report"] for row in reports}
    # A file that every suite ignored leaves no skipped case behind, only silence.
    recorded = {test.split("::")[0] for tests in outcomes.values() for test in tests}
    silent = []
    for path in saved["testFiles"]:
        module = path.removesuffix(".py").replace("/", ".")
        if not any(name == module or name.startswith(module + ".") for name in recorded):
            silent.append(path)
            differs("test file", path, "no test of this file was recorded as run or skipped", "silent")

    for item in exceptions:
        # A report that never appeared is already a difference of its own.
        if not item["seen"] and (item["kind"] != "report" or item["subject"] in observed):
            problems.append({"kind": "stale exception", "subject": item["subject"], "detail": "nothing matched it any more"})
    code = "FAIL" if problems else "PASS_WITH_EXCEPTIONS" if exceptions else "PASS"
    accepted = "PASS" if all(row["met"] for row in acceptance) else "FAIL"
    return {"schemaVersion": "2.0.0", "sha": sha, "verdict": "FAIL" if accepted == "FAIL" else code,
            "lines": {"code": code, "acceptance": accepted}, "problems": problems, "exceptions": exceptions,
            "acceptance": acceptance, "jobs": rows, "reports": reports, "junit": junit_rows, "neverRan": never,
            "silentFiles": silent, "filesLeftToAnotherSuite": left, "laneFiles": lanes, "limitations": policy["limitations"],
            "totals": {"distinctPassed": len(outcomes["passed"]), "distinctSkippedSomewhere": len(outcomes["skipped"])}}


# ---------------------------------------------------------------- starts

def starts(policy: dict, workflows: dict[str, dict], registered: dict[str, str] | None = None) -> tuple[list[dict], list[str]]:
    """How each workflow of the policy begins on the release branch, and what stops one.

    GitHub starts a dispatch for every workflow it already knows, also when the default branch does
    not hold the file; ``registered`` is that list. The file on the release branch must allow it.
    """
    branch, rows, problems, groups = policy["branch"], [], [], {}
    for entry in policy["runs"]:
        name = entry["workflow"]
        document = workflows.get(name)
        if document is None:
            problems.append(f"{name}: the release branch has no such file")
            continue
        events = document.get("on", document.get(True)) or {}
        events = dict.fromkeys([events] if isinstance(events, str) else events) if not isinstance(events, dict) else events
        push = events.get("push") or {}
        pushed = "push" in events and any(fnmatchcase(branch, pattern) for pattern in push.get("branches", ["*"]))
        dispatch = (events.get("workflow_dispatch") or {}).get("inputs") or {}
        for start in entry["start"]:
            given = start.get("inputs", {})
            rows.append({"workflow": name, "event": start["event"], "inputs": given, "after": start.get("after", []),
                         "alsoOnPush": pushed and start["event"] != "push"})
            if start["event"] == "push" and (not pushed or "paths" in push):
                problems.append(f"{name}: a push to {branch} does not always start it")
            if start["event"] == "workflow_dispatch":
                if "workflow_dispatch" not in events:
                    problems.append(f"{name}: it has no workflow_dispatch")
                if registered is not None and registered.get(name) != "active":
                    problems.append(f"{name}: GitHub does not know it yet; its first run needs a push")
                if set(given) - set(dispatch) or {key for key, value in dispatch.items() if (value or {}).get("required") and "default" not in value} - set(given):
                    problems.append(f"{name}: the inputs do not match its workflow_dispatch")
        for job, body in document["jobs"].items():
            for where, condition in [(job, body.get("if"))] + [(f"{job} / {step.get('name')}", step.get("if")) for step in body.get("steps", [])]:
                condition = str(condition or "")
                if re.search(r"refs/heads/|ref_name *==", condition) and branch not in condition and "!=" not in condition \
                        and "workflow_dispatch' ||" not in condition and not entry.get("optional"):
                    problems.append(f"{name} / {where}: its condition names other branches, so it is left out on {branch}")
        group = document.get("concurrency")
        group = group.get("group") if isinstance(group, dict) else group
        if group:
            group = re.sub(r"\$\{\{ *github\.workflow *\}\}", str(document.get("name", name)), group)
            if group in groups:
                problems.append(f"{name}: shares its concurrency group with {groups[group]}, so one cancels the other")
            groups[group] = name
            if len(entry["start"]) > 1:
                problems.append(f"{name}: it starts more than once in one concurrency group")
    return rows, problems


def starts_markdown(rows: list[dict], problems: list[str], branch: str) -> str:
    lines = [f"# `{branch}`에서 시작하는 방법", "", "| 워크플로 | 시작 | 입력 | 먼저 끝나야 하는 것 | push로도 시작 |", "|---|---|---|---|---|"]
    lines += [f"| {r['workflow']} | {r['event']} | {json.dumps(r['inputs']) if r['inputs'] else '-'} | {', '.join(r['after']) or '-'} | "
              f"{'예' if r['alsoOnPush'] else '-'} |" for r in rows]
    lines += ["", f"## 시작하지 못하는 것 {len(problems)}건", "", *([f"- {p}" for p in problems] or ["- 없음"]), "", "## 직접 시작하는 명령", "", "```"]
    lines += [f"gh workflow run {r['workflow']} --ref {branch}" + "".join(f" -f {k}={v}" for k, v in r["inputs"].items())
              for r in rows if r["event"] == "workflow_dispatch"]
    return "\n".join([*lines, "```", ""])


def markdown(result: dict) -> str:
    def cell(value) -> str:
        return str(value).replace("|", "\\|").replace("\n", " ")

    met = sum(row["met"] for row in result["acceptance"])
    lines = [f"# 후보 `{result['sha']}` 판정: **{result['verdict']}**", "",
             f"1. 코드와 자동 시험: **{result['lines']['code']}** (어긋난 것 {len(result['problems'])}건, 예외 {len(result['exceptions'])}건)",
             f"2. 실기기와 사람 확인이 필요한 인수: **{result['lines']['acceptance']}** ({len(result['acceptance'])}건 가운데 {met}건 확인)", "",
             "두 줄이 모두 통과해야 완료입니다. 초록 표시가 아니라 보고서와 기록에 적힌 값으로 판정했습니다.", "",
             f"## 1줄: 어긋난 것 {len(result['problems'])}건", ""]
    nowhere = {test["test"] for test in result["neverRan"]}
    listed_below = [p for p in result["problems"] if p["kind"] == "test" and p["subject"] in nowhere]
    lines += [f"- [{p['kind']}] {cell(p['subject'])}: {cell(p['detail'])}" for p in result["problems"] if p not in listed_below]
    lines += [f"- [test] 어디서도 돌지 않은 시험 {len(listed_below)}건 (아래 목록, 예외 제외)"] if listed_below else []
    lines += [] if result["problems"] else ["- 없음"]
    lines += ["", f"## 2줄: 실기기나 사람이 확인할 것 {len(result['acceptance'])}건", "", "| 보고서 | 항목 | 값 | 확인 | 필요한 것 | 이유 |", "|---|---|---|---|---|---|"]
    lines += [f"| {cell(r['report'])} | {cell(r['field'])} | {cell(json.dumps(r['value'], ensure_ascii=False))} | {'예' if r['met'] else '아니요'} | "
              f"{ {DEVICES: '실기기', PERSON: '사람'}[r['needs']]} | {cell(r['reason'])} |" for r in result["acceptance"]]
    lines += ["", f"## 1줄의 예외 {len(result['exceptions'])}건 (미측정이며 통과로 세지 않음)", ""]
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
    parser.add_argument("command", choices=("fetch", "judge", "starts"))
    parser.add_argument("--sha", default="")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--policy", type=Path, default=POLICY)
    parser.add_argument("--ac11-field", type=Path, help="judge: private signed AC-11 folder; human token on stdin")
    parser.add_argument("--on-site", type=Path, help="judge: folder with the S12 bundle written on PC3 for this SHA")
    parser.add_argument("--on-site-evidence", type=Path, help="judge: the raw files behind that bundle (docs/on-site-evidence.md); "
                        "without them its on-site items are held. Needs --release-manifest, --tenant and INV_READINESS_DSN")
    parser.add_argument("--release-manifest", type=Path, help="judge: approved images of this SHA")
    parser.add_argument("--tenant", default="", help="judge: tenant of the operating database; never written out")
    args = parser.parse_args(argv)
    try:
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        if args.command == "starts":
            import yaml
            workflows = {path.name: yaml.safe_load(path.read_text(encoding="utf-8")) for path in (ROOT / ".github/workflows").glob("*.yml")}
            known = {Path(row["path"]).name: row["state"] for row in _pages(policy["repository"], "actions/workflows?per_page=100", "workflows")}
            rows, problems = starts(policy, workflows, known)
            text = starts_markdown(rows, problems, policy["branch"])
            print(text)
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / "starts.md").write_text(text, encoding="utf-8")
            return 1 if problems else 0
        if not re.fullmatch(r"[0-9a-f]{40}", args.sha) or args.out is None:
            raise Unreadable("--sha needs the full commit SHA, and --out the folder")
        if args.command == "fetch":
            fetch(args.sha, args.out, policy)
            return 0
        again = None
        if args.on_site_evidence is not None:
            from collect_s12_acceptance_evidence import judge_on_site
            args.readiness_dsn_env, args.executor = "INV_READINESS_DSN", "release-verdict"
            again = judge_on_site(args, args.sha)
        result = judge(args.sha, args.out, policy, args.on_site, again, args.ac11_field)
    except (Unreadable, OSError, ValueError, KeyError) as error:
        print(f"release verdict could not be read: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    (args.out / "verdict.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (args.out / "verdict.md").write_text(markdown(result), encoding="utf-8")
    print(f"code {result['lines']['code']}, acceptance {result['lines']['acceptance']}: {len(result['problems'])} differences, {len(result['exceptions'])} exceptions, "
          f"{len(result['neverRan'])} tests ran nowhere")
    return 1 if result["verdict"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
