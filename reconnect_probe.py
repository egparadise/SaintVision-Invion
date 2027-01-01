"""Test only. The product's own send() runs all the time while the connection is lost, restarted or stopped."""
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
for n in range(80): (site.archive / f"{1:08X}{0:08X}{n:08X}").write_bytes(os.urandom(1 << 20))
done, tally, local = threading.Event(), {"complete": 0, "refused": 0, "sent": 0, "arrived": 0, "other": []}, []
def keep_sending():
    while not done.is_set():
        for old in there.glob("*.gz.age"): old.unlink()
        try:
            sent = tool.send(site)
            tally["complete"] += 1; tally["sent"] += sent; tally["arrived"] += len(list(there.glob("*.gz.age")))
        except tool.Refused: tally["refused"] += 1; time.sleep(.01)
        except Exception as error: tally["other"].append(type(error).__name__)
worker = threading.Thread(target=keep_sending); worker.start()
def plain():
    """What lies on this machine's own disk under the mount point."""
    sh("sudo", "mkdir", "-p", "/mnt/under", check=False)
    sh("sudo", "mount", "--bind", "/", "/mnt/under")
    try: return sorted(str(p.relative_to("/mnt/under/mnt/pitr-sshfs")) for p in Path("/mnt/under/mnt/pitr-sshfs").rglob("*"))
    finally: sh("sudo", "umount", "/mnt/under")
for cycle in range(5 if event == "kill" else 15):
    time.sleep(1.5 + cycle * .13)
    if event == "kill": sh("sudo", "systemctl", "kill", "-s", "KILL", unit); time.sleep(6)
    elif event == "restart": sh("sudo", "systemctl", "restart", unit)
    else: sh("sudo", "systemctl", "stop", unit); time.sleep(2); sh("sudo", "systemctl", "start", unit)
    connected()
    if found := plain():
        local.append({"cycle": cycle, "files": len(found), "first": found[:2]})
done.set(); worker.join()
print("RESULT", layout, event, json.dumps({**tally, "cyclesWithLocalFiles": len(local), "examples": local[:3]}), flush=True)
