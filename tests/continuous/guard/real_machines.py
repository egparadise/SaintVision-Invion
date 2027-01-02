"""Builds the machines exactly as the continuous rehearsal does and seals them with the real list. No block runs here.

What is printed as a violation is what the list does not explain yet. This shows only that the list fits the machines.
It is not the rehearsal and it is never a PASS."""
from pathlib import Path
import contextlib, json, os, re, subprocess, sys
here = Path(__file__).resolve().parent
linkage = here.parents[2] / "linkage/tests/continuous"
sys.path[:0] = [str(here.parent), str(linkage)]
import footprint as fp
import job_channels, prepare_fixture as fx
os.chdir(linkage)
WORK = Path(os.environ["RUNNER_TEMP"])
job_channels.hosted = lambda: fp.need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0, "hosted runner only")
out = sys.stdout
guard = fp.Guard({}, here.parent / "rehearsal-allow.json", out=out, here=linkage)
guard.begin(WORK / "origin.json")

class Built(BaseException):
    pass

def attach(ctx, ids):
    bases = {pc: re.match(r"FROM (\S+)", fx.dockerfile(pc))[1] for pc in ids}
    guard.seal(ids, bases)
    # Left alone, nothing may change. What does is noise the list does not know.
    import time
    for name in ("idle-1", "idle-2", "idle-3"):
        time.sleep(20)
        guard.stage(name)
    raise Built

import explore
explore.job_channels.attach = attach
pins = {}
Path("pins.json").write_text(json.dumps(pins))
try:
    explore.main()
except Built:
    pass
seen = {}
for kind, machine, what, change in guard.found:
    seen[kind, machine] = seen.get((kind, machine), 0) + 1
for key, n in sorted(seen.items()):
    print("REAL_OPEN", *key, n, flush=True, file=out)
unused = [r["id"] for r in guard.doc["allow"] if r["id"] not in guard.used]
print("REAL_UNUSED", *unused, flush=True, file=out)
guard.finish(complete=False)
print("REAL_MACHINES", "open=" + str(len(guard.found)), "unused=" + str(len(unused)), flush=True, file=out)
raise SystemExit(bool(guard.found or unused))
