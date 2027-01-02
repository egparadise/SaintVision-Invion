"""Builds the machines exactly as the continuous rehearsal does and seals them with the real list. No block runs here.

What is printed as a violation is what the list does not explain yet. This shows only that the list fits the machines.
It is not the rehearsal and it is never a PASS."""
from pathlib import Path
import os, sys, time, traceback
here = Path(__file__).resolve().parent
linkage = here.parents[2] / "linkage/tests/continuous"
sys.path[:0] = [str(here.parent), str(linkage)]
import footprint as fp
import job_channels
os.chdir(linkage)
WORK = Path(os.environ["RUNNER_TEMP"])
job_channels.hosted = lambda: fp.need(os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0, "hosted runner only")
out = sys.stdout
guard = fp.Guard({}, here.parent / "rehearsal-allow.json", out=out, here=linkage)
guard.begin(WORK / "origin.json")

def seal(_, ctx, ids, releases):
    """In the place where the rehearsal seals with its own copy of the guard. The run ends here."""
    code = 1
    try:
        guard.attach(ctx)
        guard.seal(ids, {pc: "ubuntu:" + version for pc, version in releases.items()})
        # Left alone, nothing may change. What does is noise the list does not know.
        for name in ("idle-1", "idle-2", "idle-3"):
            time.sleep(20)
            guard.stage(name)
        seen = {}
        for kind, machine, what, change in guard.found:
            seen[kind, machine] = seen.get((kind, machine), 0) + 1
        for key, n in sorted(seen.items()):
            print("REAL_OPEN", *key, n, flush=True, file=out)
        # The old site's stand-in is built only in a run that begins at S0. Then finish() still requires every entry to be used.
        later = [r["id"] for r in guard.doc["allow"] if r["id"] not in guard.used and r["id"].startswith("old-")]
        unused = [r["id"] for r in guard.doc["allow"] if r["id"] not in guard.used and r["id"] not in later and not r.get("hosted")]
        print("REAL_LATER", *later, flush=True, file=out)
        print("REAL_UNUSED", *unused, flush=True, file=out)
        guard.finish(complete=False)
        print("REAL_MACHINES", "open=" + str(len(guard.found)), "unused=" + str(len(unused)), flush=True, file=out)
        code = int(bool(guard.found or unused))
    except BaseException:
        traceback.print_exc(file=out)     # the trial itself names only the kind of error
    out.flush()
    os._exit(code)

import guard_link
guard_link.create = lambda report: guard
guard_link.register = lambda guard, root: None
guard_link.seal = seal
import explore
guard.begin = lambda path: None       # done above, with the reading the workflow made first
Path("pins.json").write_text("{}")
explore.main()
