"""Check positively identified, masked systemd start paths on an enrolled host."""
import json
import subprocess
import sys
from pathlib import Path

def read(*cmd):
    return subprocess.check_output(cmd,text=True,timeout=8).strip()

def main(c):
    machine=Path("/etc/machine-id").read_text().strip()
    if machine!=c["machine"] or not c["units"]:raise ValueError()
    for u in c["units"]:
        if read("systemctl","show","-p","LoadState","--value",u)!="masked":raise ValueError()
        if read("systemctl","show","-p","ActiveState","--value",u)!="inactive":raise ValueError()
        if not (Path("/etc/systemd/system")/u).is_symlink() or (Path("/etc/systemd/system")/u).resolve()!=Path("/dev/null"):raise ValueError()
    # Enrolled site verifier checks external orchestrators, cron and stale recovery jobs.
    result=json.loads(read(*c["other_launchers_probe"]))
    if result.get("fenced") is not True or result.get("transaction")!=c["transaction"]:raise ValueError()
    print(json.dumps(dict(machine=machine,transaction=c["transaction"],fenced=True)))
if __name__=="__main__":
    try:main(json.loads(Path(sys.argv[1]).read_text()))
    except Exception:sys.exit("LAUNCHER_FENCE_UNVERIFIED")

