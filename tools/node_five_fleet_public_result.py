"""Export only enumerated stage outcomes from a private disposable run."""
import argparse
import json
from pathlib import Path
import re
import subprocess

STAGES = ("three-transition", "three-renew", "add-pc1", "four-renew", "add-pc5", "five-renew",
          "five-rerenew", "reject-old-certificates")
COUNTS = (3, 3, 4, 4, 5, 5, 5, 5)


# Docker may quote arbitrary build context, URLs and credentials. Only literal
# diagnostics survive, in their original line order. Never copy unmatched text.
BUILD_MESSAGES = (
    "failed to solve", "failed to build", "failed to resolve source metadata",
    "failed to fetch anonymous token", "failed to authorize", "failed to do request",
    "failed to compute cache key", "failed to calculate checksum", "failed to copy",
    "failed to read dockerfile", "failed to extract layer", "failed to register layer",
    "too many requests", "toomanyrequests", "pull rate limit", "unauthorized",
    "access denied", "permission denied", "manifest unknown", "not found",
    "no matching manifest", "no space left on device", "read-only file system",
    "i/o timeout", "context deadline exceeded", "tls handshake timeout",
    "certificate signed by unknown authority", "connection reset by peer",
    "connection refused", "no such host", "temporary failure in name resolution",
    "unexpected eof", "network is unreachable", "cannot connect to the docker daemon",
    "internal server error", "bad gateway", "service unavailable", "gateway timeout",
    "400 bad request", "401 unauthorized", "403 forbidden", "404 not found",
    "429 too many requests", "500 internal server error", "502 bad gateway",
    "503 service unavailable", "504 gateway timeout", "error", "canceled", "killed",
)
BUILD_PATTERN = re.compile("|".join(map(re.escape, sorted(BUILD_MESSAGES, key=len, reverse=True))))


def build_tail(text):
    return [BUILD_PATTERN.findall(line.lower())[:8] or ["[redacted]"]
            for line in text[-8192:].splitlines()[-8:]]


def add_diagnostics(summary, marker):
    lines = marker
    if isinstance(marker, dict):
        lines = marker.get("lines")
        code, tail = marker.get("exitCode"), marker.get("tail")
        if (type(code) is int and 0 < abs(code) <= 255 and isinstance(tail, list) and len(tail) <= 8
                and all(isinstance(row, list) and 1 <= len(row) <= 8
                        and all(word in BUILD_MESSAGES or word == "[redacted]" for word in row)
                        for row in tail)):
            summary["dockerBuild"] = {"exitCode": code, "tail": tail}
    if isinstance(lines, list) and all(type(i) is int and 0 < i < 10000 for i in lines):
        summary["harnessSourceLines"] = lines[-8:]


def export(raw, revision):
    completed = raw["completedStages"]
    attempted = raw["attemptedStages"]
    if (not re.fullmatch("[0-9a-f]{40}", revision) or not isinstance(completed, list)
            or completed != list(STAGES[:len(completed)]) or type(attempted) is not int
            or not len(completed) <= attempted <= min(len(completed) + 1, 8)):
        raise ValueError("invalid harness progress")
    status = raw["status"]
    if status not in {"FAIL", "PASS", "BOOTSTRAP_VERIFIED"} or (status == "PASS" and len(completed) != 8):
        raise ValueError("inconsistent harness outcome")
    stages = [{"name": name, "outcome": "PASS" if i < len(completed) else "FAIL" if i < attempted else "NOT_RUN",
               "authenticatedHeartbeatCount": COUNTS[i] if i < len(completed) else None}
              for i, name in enumerate(STAGES)]
    cpu = raw.get("cpuRestart") or {}
    busy = raw.get("cpuBusyRefusal") or {}
    checks = raw.get("retiredCredentialChecks", [])
    for check in checks:
        if (set(check) != {"stage", "archivedAt", "slot", "validAtProbe", "priorPinExcluded", "refusal"}
                or check["stage"] not in STAGES or check["archivedAt"] not in STAGES
                or check["slot"] not in {f"node{i}" for i in range(1, 6)}
                or type(check["validAtProbe"]) is not bool or check["priorPinExcluded"] is not True
                or check["refusal"] not in {"expired", "revoked", "untrusted-ca", "peer-bad-certificate"}):
            raise ValueError("invalid public refusal evidence")
    mode = raw.get("mode")
    slots = raw.get("postOpenJobs", [])
    if not isinstance(slots,list) or slots != [f"node{i}" for i in range(1, len(slots)+1)] or len(slots)>5:
        raise ValueError("invalid post-opening evidence")
    if status == "PASS" and mode == "rollout" and len(slots) != 5:
        raise ValueError("five successful jobs required")
    if status == "PASS" and mode == "cpu-continuity" and (
            cpu.get("outcome") not in {"continued","recovered"} or cpu.get("completedResults") != 1
            or busy.get("renewalRefusalExit") != 1):
        raise ValueError("CPU restart and busy-refusal evidence required")
    if status == "PASS" and mode == "cpu-short-restart" and (
            cpu.get("outcome") != "interrupted" or cpu.get("failedRuns") != 1 or cpu.get("successfulRuns") != 0
            or cpu.get("exitCode") not in (137,143) or cpu.get("reason") != "cancelled" or busy.get("renewalRefusalExit") != 1):
        raise ValueError("one interrupted run and its cancellation receipt required")
    if status == "PASS" and mode == "cpu-idle-restart" and (
            cpu.get("outcome") != "idle-restart" or cpu.get("completedResults") != 2 or busy.get("renewalRefusalExit") != 1):
        raise ValueError("short job before and after idle restart required")
    if mode not in ("rollout","cpu-idle-restart","cpu-short-restart","cpu-continuity","bootstrap-only",None,"fleet-stages"):
        raise ValueError("unexpected run scenario")
    return (dict(productRevision=revision, status=status, scenario=mode, stages=stages, retiredCredentialChecks=checks),
            dict(completedStages=completed, executedStages=len(completed)),
            dict(scenario=mode, postOpenJobs=slots,
                 longCpuAcceptance=(status if mode == "cpu-continuity" else "INCOMPLETE"), outcome=cpu["outcome"] if cpu.get("outcome") in {"continued","recovered","interrupted","idle-restart"} else None,
                 interruptedExitCode=cpu.get("exitCode") if mode == "cpu-short-restart" else None,
                 shortJobSuccesses=cpu.get("completedResults") if mode == "cpu-idle-restart" else None,
                 oneCompletedResult=cpu.get("completedResults") == 1,
                 busyRefusalObserved=busy.get("renewalRefusalExit") == 1))


def failure_location(raw, work, product):
    failure = raw.get("failure") or {}
    command = failure.get("command")
    if command not in {*STAGES,"assignment-open","assignment-closed","assignment-job","cpu-start","cpu-verify","cpu-busy-start","cpu-busy-resolve","five-rerenew-preflight"}:
        return None
    logs = sorted((work/"commands"/command).glob("*/stderr.txt"))
    if not logs:
        return None
    # Only line coordinates from tracked product files are exportable. Exclude
    # message strings, source lines, local paths and generated fixture data.
    paths = subprocess.check_output(["git","-c","safe.directory="+str(product),"-C",product,
                                     "ls-files","*.py"],text=True).splitlines()
    tracked = set(paths)
    frames = []
    text = re.sub(r"\x1b\[[0-9;]*m", "", logs[-1].read_text(encoding="utf-8", errors="replace"))
    for entry in text.splitlines():
        match = re.search(r'File "([^"]+)", line ([0-9]+)', entry)
        if match:
            path = Path(match[1])
            for base in (product, Path.cwd() / "product"):
                if path.is_relative_to(base):
                    path = path.relative_to(base)
                    break
            if path.as_posix() in tracked:
                frames.append({"source": path.as_posix(), "line": int(match[2])})
    markers = ("operator/state", "operator/approvals/initial/approval.sig",
               "operator/image-path-evidence.json", "operator/normal.tar",
               "operator/retired-control", "operator/transition-commits")
    classes = ("ValueError", "RuntimeError", "CalledProcessError", "PermissionError",
               "KeyError", "ModuleNotFoundError", "ImportError", "FileNotFoundError",
               "AttributeError", "TypeError", "AssertionError")
    admission_codes = ("DATABASE_NOT_FENCED", "DURING_SCAN_CHANGE", "RELATION_INVENTORY",
                       "DEDICATED_READER", "MAINTENANCE_SESSION_LIMITS", "UNSCOPED_LOGIN_PRIVILEGES",
                       "SCRAM_SESSION_REQUIRED", "MAINTENANCE_LOGIN", "INTERVENING_WAL", "RELATION_NAME",
                       "InsufficientPrivilege", "UndefinedFunction", "UndefinedColumn", "UndefinedTable",
                       "OperationalError", "READER_HAS_WRITE_PRIVILEGE", "SEQUENCE_CACHE_UNOBSERVABLE",
                       "UNSUPPORTED_STORAGE", "DATA_CHANGED", "FIRST_INSERT_FENCE_CHANGED")
    admission_code = next((code for code in admission_codes if f"First-record admission refused ({code})." in text), None)
    issuer = [{"side": side, "source": "tools/" + name, "line": int(line)}
              for side, name, line in re.findall(r"(?m)^IssuerCoordinate (control|custodian) (node_[a-z_]+\.py) ([0-9]{1,5})$", text)
              if "tools/" + name in tracked]
    worker_names = {Path(path).name for path in tracked if path.startswith(("tools/", "deploy/lan/"))}
    worker_names.update("fixed_" + name for name in ("worker_leaf_rotation.py", "worker_plain_rotation.py"))
    worker = [{"source": name, "line": int(line)} for name, line in
              re.findall(r"(?m)^worker-frame ([a-z_][a-z_0-9]*\.py):([0-9]{1,5})$", text)
              if name in worker_names]
    observer = re.findall(r"(?m)^worker-observer (docker|arguments|floor|floor-(?:identity|ctime|length|links|mode|type|owner|open|missing|prior|target|repeat|version)|response|unknown)$", text)
    denial = re.findall(
        r"(?m)^renewal-refused (hold|begin_restart|require_idle_node|_advance|_scope|publish|observe-floor|replacement-boot|clear) "
        r"(DomainError|ValueError|RuntimeError|InsufficientPrivilege|CheckViolation|UndefinedTable|"
        r"UndefinedColumn|UndefinedFunction|RaiseException|LockNotAvailable|DeadlockDetected|UnknownFailure) "
        r"(LEASE-0003|RES-0004|NODE-0062|42501|23514|42P01|42703|42883|40P01|55P03|P0001|"
        r"AUTH-0060|AUTH-0062|AUTH-0063|GRAPH-0003|IDEM-0001|VAL-0003|P0002|P0003|"
        r"owner-policy|restore-required|unexpected-channel|replacement-readiness|replacement-roster|"
        r"membership-changed|survivor-readiness|restore-consumption|overlap-unsettled|"
        r"not-running|docker|arguments|floor|response|unknown)$", text)
    import runpy
    allowed = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/fleet_child.py"))["public_child"]
    children = [line.split(" ")[1:] for line in text.splitlines() if allowed(line)]
    safe = dict(zip(("stage", "exception", "code"), denial[-1])) if denial else None
    return {"childFailures": children[-8:], "renewalRefusal": safe, "observerRefusal": observer[-1] if observer else None, "command": command, "frames": frames[-6:], "issuerFrames": issuer[-12:], "workerFrames": worker[-12:], "admissionRefusal": admission_code,
            "stageOutputPresent": (logs[-1].parent / "output.json").is_file(),
            "milestones": [marker for marker in markers if (work / marker).exists()],
            "stderrPresent": bool(text.strip()),
            "errorClass": next((cls for cls in classes if re.search(
                r"(?m)^(?:[a-zA-Z_]+\.)*" + cls + r":", text)), safe["exception"] if safe else None)}



if __name__ == "__main__":
    args = argparse.ArgumentParser()
    for name in ("private", "revision", "summary", "stages", "cpu", "work", "product"):
        args.add_argument(name, type=Path)
    files = args.parse_args()
    raw = json.loads(files.private.read_bytes())
    values = export(raw, files.revision.read_text().strip())
    if raw["status"] == "FAIL":
        values[0]["failureLocation"] = failure_location(raw, files.work, files.product)
        marker = files.private.with_name("harness-failure-lines.json")
        if marker.is_file():
            add_diagnostics(values[0], json.loads(marker.read_bytes()))
    for path, result in zip((files.summary, files.stages, files.cpu), values, strict=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
