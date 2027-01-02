"""The WAL timer check against the real timer and service units. Only the collector itself is a stand-in."""
import os
from pathlib import Path
import subprocess
import sys
import time

from common import PRIVATE, REPO, Site, note, run

CURRENT, PLAN = Path("/opt/saintvision/current/tools"), Path("/opt/saintvision/pitr-plan")
STAND_IN = """import json, sys, time
from pathlib import Path
plan, count = json.loads(Path("/opt/saintvision/pitr-plan").read_text()), Path("/opt/saintvision/pitr-count")
if sys.argv[-1] == "collect":
    time.sleep(plan["slow"])
    if plan.get("refuse"): print(json.dumps(dict(refused="synthetic refusal"))); sys.exit(2)
if sys.argv[-1] == "status":
    n = int(count.read_text() if count.exists() else 0) + 1
    count.write_text(str(n))
    if n > plan["results"]: sys.exit(2)
    codes = plan["codes"]
    print(json.dumps(dict(alarms=[dict(code=c) for c in codes])))
    sys.exit(1 if codes else 0)
"""


def case(t, label, wanted, *, slow=0, results=99, codes=("NO_BASE_BACKUP",), refuse=False, ok=False, least=0, most=300):
    subprocess.run(["systemctl", "disable", "--now", "sv-pitr-collect.timer"], capture_output=True, stdin=subprocess.DEVNULL)
    subprocess.run(["systemctl", "stop", "sv-pitr-collect.service"], capture_output=True, stdin=subprocess.DEVNULL)
    Path("/opt/saintvision/pitr-count").unlink(missing_ok=True)
    PLAN.write_text(__import__("json").dumps(dict(slow=slow, results=results, codes=list(codes), refuse=refuse)))
    begun = time.monotonic()
    out = t.ok("NB-93", (), wanted, limit=320) if ok else t.no(label, "NB-93", (), wanted, limit=320)
    spent = time.monotonic() - begun
    note("TIMED", label, round(spent))
    assert least <= spent <= most, (label, spent)
    return out


def main():
    os.chdir("/")
    (Path("/etc/saintvision")).mkdir(mode=0o755, exist_ok=True)
    Path("/etc/saintvision/pitr.json").write_text('{"offsite": null, "container": "synthetic"}')
    CURRENT.mkdir(parents=True, exist_ok=True)
    for p in (REPO / "tools/pitr_archive.py", CURRENT / "pitr_archive.py"):
        p.write_text(STAND_IN)
    with Site(pc3=True) as t:
        case(t, "quick", "ARCHIVING_OK 새 타이머 결과 2번", ok=True, most=135)
        # Just after a tick, two fresh results of a slow collector need more than the former fixed 130 seconds.
        while time.time() % 60 // 1 != 32:
            time.sleep(0.5)
        case(t, "slow", "ARCHIVING_OK 새 타이머 결과 2번", slow=45, ok=True, least=131, most=250)
        case(t, "only one result", "새 성공 결과가 1번뿐입니다", results=1, least=239, most=290)
        case(t, "a refused collection", "synthetic refusal", refuse=True, most=100)
        case(t, "another alarm", "LAST_WAL_NOT_KEPT", codes=("LAST_WAL_NOT_KEPT",), most=100)
        # Results written before this paste do not count again.
        before = run("journalctl", "-u", "sv-pitr-collect.service", "-o", "cat", "--no-pager").count("NO_BASE_BACKUP")
        assert before >= 5, before
        case(t, "nothing new", "새 성공 결과가 0번뿐입니다", results=0, least=239, most=290)
    note("timer PASS")


if __name__ == "__main__":
    from terminal import where
    with where():
        main()
    sys.exit(0)
