"""Export only enumerated stage outcomes from a private disposable run."""
import argparse
import json
from pathlib import Path
import re

STAGES = ("three-transition", "three-renew", "add-pc1", "four-renew", "add-pc5", "five-renew",
          "five-rerenew", "reject-old-certificates")
COUNTS = (3, 3, 4, 4, 5, 5, 5, 5)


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
    return (dict(productRevision=revision, status=status, stages=stages),
            dict(completedStages=completed, executedStages=len(completed)),
            dict(outcome=cpu["outcome"] if cpu.get("outcome") in {"continued","recovered"} else None,
                 oneCompletedResult=cpu.get("completedResults") == 1,
                 busyRefusalObserved=busy.get("renewalRefusalExit") == 1))


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    for name in ("private", "revision", "summary", "stages", "cpu"):
        args.add_argument(name, type=Path)
    files = args.parse_args()
    values = export(json.loads(files.private.read_bytes()), files.revision.read_text().strip())
    for path, result in zip((files.summary, files.stages, files.cpu), values, strict=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
