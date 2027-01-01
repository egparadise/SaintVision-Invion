"""Host-side staging only. No renewal input or receipt is added to the worker mounts."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import re
import time

def handoff(root, image, args):
    station = Path("/etc/saintvision")
    trace = Path("/var/tmp/pc5-steps")
    def command(*values):
        start = time.monotonic()
        p = subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/"tools/pc5_manager.py"),*values],
                           capture_output=True)
        with trace.open("a") as log:
            print("elapsed",values[0],round(time.monotonic()-start,3),p.returncode,file=log)
            for line in p.stderr.decode(errors="replace").splitlines():
                if re.fullmatch(r"[a-z_0-9]+\.py [0-9]+|PC5 refused [a-zA-Z]+|PC5 import seconds [0-9.]+",line):
                    print(line,file=log)
        p.check_returncode()
    def arg(name):
        return Path(args[args.index("--"+name)+1])
    bundle = arg("bundle")
    batch = bundle.parents[1]/"batch.json"
    key = hashlib.sha256(batch.read_bytes()).hexdigest()
    step = args[0]
    target = station/"renewal-node5"/key
    source=target/step
    source.mkdir(parents=True,exist_ok=True,mode=0o700)
    suffix = ""
    extra = []
    if step=="inspect-install":
        (station/"relay.json").write_text(json.dumps(dict(managerImage=image,generation=1,nodes=dict(node5=bundle.name))))
        command("prepare")
        # Existing fleet is past founding. Mirror only the empty directory created by import-node5.
        Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/etc/node-transition-approval").mkdir(mode=0o700,exist_ok=True)
        trust=station/"node-transition-approval"
        operator=station/"operator-node5"
        operator.mkdir(exist_ok=True)
        shutil.copyfile(trust/"operator.pub",operator/"operator.pub")
        command("trust-operator","--pin",(trust/"operator.spki-sha256").read_text().strip())
        shutil.copyfile(batch, source/"batch.json")
        for f in bundle.iterdir():
            shutil.copyfile(f,source/f.name)
        suffix="-"+str(arg("nonce"))
        extra=["--nonce",str(arg("nonce"))]
    if step=="install":
        shutil.copyfile(arg("fleet-check"),source/"fleet-check.json")
    if step=="finalize":
        for name,dest in [("first-release","first-release.json"),("first-release-signature","first-release.sig"),("commit-receipt","commit-receipt.json")]:
            shutil.copyfile(arg(name), source/dest)
    command("renew",step,key,*extra)
    result=target/"results"/(step+suffix+".json")
    value=json.loads(result.read_bytes())
    if step=="finalize":
        stamp=(root/"first-fixed-finalized.json").stat().st_mtime_ns
        result.unlink()
        command("renew","export-finalize",key)
        assert json.loads(result.read_bytes())==value
        assert (root/"first-fixed-finalized.json").stat().st_mtime_ns==stamp
        with trace.open("a") as log:
            print("restored-first-result",file=log)
    with trace.open("a") as log:
        print(step,file=log)
    return value

if __name__=="__main__":
    # The existing five-host fixture signed these two installed paths before the first renewal.
    # Retain that binding, including inode checks. All inboxes and outputs use the product CLI.
    p=Path("tools/pc5_renewal.py")
    p.write_text(p.read_text().replace('ROOT = HOME / "worker"','ROOT = Path("/var/lib/transition-interruption/work/operator/workers/node5")'))
    p=Path("tools/pc5_manager.py")
    p.write_text(p.read_text().replace('    return [*cmd, image]', '''    if not setup or source is None and Path("/var/lib/transition-interruption/work/operator/workers/node5").exists():
        for name in ("operator/workers/node5","nodes/node5/config"):
            path="/var/lib/transition-interruption/work/"+name
            cmd.extend(["--mount",f"type=bind,src={path},dst={path}"])
    return [*cmd, image]'''))
