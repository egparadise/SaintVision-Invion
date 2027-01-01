"""Test only. The connection goes away exactly after one file is finished and before send() opens the next one."""
import json, os, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, "tools")
import pitr_archive as tool
layout, event = sys.argv[1:]
unit, seen, far = "sv-pitr-offsite.service", Path("/mnt/pitr-sshfs"), Path(os.environ["PITR_OFFSITE"])
def sh(*a, check=True): return subprocess.run(a, check=check, capture_output=True, text=True).stdout
def connected():
    for _ in range(600):
        if os.path.ismount(seen) and (far / "probe").exists() == (seen / "probe").exists(): return
        time.sleep(.1)
    raise SystemExit("not connected")
sub = "" if layout == "root" else "wal"
(far / "probe").unlink(missing_ok=True)
connected()
offsite, there = seen / sub, far / sub
there.mkdir(exist_ok=True)
base = Path(os.environ["PITR_DATA"]) / "probe"
for name in ("archive", "backups"): (base / name).mkdir(mode=0o700, parents=True)
key = subprocess.run(["age-keygen"], capture_output=True, text=True, check=True).stdout
recipient = next(l.split()[-1] for l in key.splitlines() if "public key" in l)
config = base / "pitr.json"
config.write_text(json.dumps({"container": "none", "archive": str(base / "archive"), "backups": str(base / "backups"),
                              "offsite": str(offsite), "recipient": recipient, "minFreeGiB": 1, "keepDays": 7}))
site = tool.Site(config)
tool.offsite_init(site)
for n in range(6): (site.archive / f"{1:08X}{0:08X}{n:08X}").write_bytes(os.urandom(1 << 20))
def plain():
    """What lies on this machine's own disk under the mount point."""
    sh("sudo", "mkdir", "-p", "/mnt/under", check=False)
    sh("sudo", "mount", "--bind", "/", "/mnt/under")
    try: return sorted(str(p.relative_to("/mnt/under/mnt/pitr-sshfs")) for p in Path("/mnt/under/mnt/pitr-sshfs").rglob("*"))
    finally: sh("sudo", "umount", "/mnt/under")
class CutBeforeThird:
    """Stands in for the name pattern: send() asks it once per file, right before it opens that file."""
    def __init__(self, real): self.real, self.calls = real, 0
    def fullmatch(self, name):
        self.calls += 1
        if self.calls == 3:
            if event == "stop": sh("sudo", "systemctl", "stop", unit)
            else:
                sh("sudo", "systemctl", "kill", "-s", "KILL", unit)
            until = time.monotonic() + 30
            while time.monotonic() < until:
                try:
                    os.stat(seen)
                    if not os.path.ismount(seen): break
                except OSError: pass
        return self.real.fullmatch(name)
real = tool.WANTED
for round_ in range(4):
    for old in there.glob("*.gz.age*"): old.unlink()
    tool.WANTED = CutBeforeThird(real)
    try: outcome = f"returned {tool.send(site)}"
    except Exception as error: outcome = f"{type(error).__name__}: {error}"
    tool.WANTED = real
    arrived = len(list(there.glob("*.gz.age")))
    if event == "stop": sh("sudo", "systemctl", "start", unit)
    connected()
    local = plain()
    again = tool.send(site)
    print("RESULT", layout, event, json.dumps({"round": round_, "send": outcome, "arrived": arrived, "localFiles": [f for f in local if f != "probe"],
          "nextSend": again, "arrivedAfterNext": len(list(there.glob("*.gz.age")))}), flush=True)
    sh("sudo", "mkdir", "-p", "/mnt/under"); sh("sudo", "mount", "--bind", "/", "/mnt/under")
    for f in local: Path("/mnt/under/mnt/pitr-sshfs", f).unlink(missing_ok=True)
    sh("sudo", "umount", "/mnt/under")
