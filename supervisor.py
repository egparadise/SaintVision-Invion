"""Linux restore supervisor. Registry metadata contains no credentials."""
import argparse, fcntl, json, os, re, subprocess as sp, sys, uuid
from pathlib import Path

ROOT=Path("/run/offline-restore-jobs")
def run(*args, codes=(0,)):
    p=sp.run(args,stdin=sp.DEVNULL,capture_output=True,text=True)
    if p.returncode not in codes:raise RuntimeError("supervisor command failed")
    return p.stdout.strip()

def clean():
    for job in ROOT.glob("job-*"):
        if not re.fullmatch(r"job-[0-9a-f]{32}",job.name) or job.is_symlink() or job.stat().st_uid!=0:
            raise RuntimeError("unexpected registry entry")
        unit="offline-"+job.name+".service"
        description="Owned restore "+job.name
        state=run("systemctl","show","-p","LoadState","--value",unit,codes=(0,4))
        if state!="not-found":
            if run("systemctl","show","-p","Description","--value",unit)!=description:
                raise RuntimeError("unit ownership mismatch")
            group=run("systemctl","show","-p","ControlGroup","--value",unit)
            if group and group!="/system.slice/"+unit:raise RuntimeError("unexpected cgroup")
            run("systemctl","stop",unit,codes=(0,5))
        cg=Path("/sys/fs/cgroup/system.slice")/unit
        if cg.exists() and any(x.read_text().strip() for x in cg.rglob("cgroup.procs")):
            raise RuntimeError("restore processes remain")
        point=job/"plain"
        if point.is_symlink() or point.is_mount():raise RuntimeError("unexpected mount remains")
        if point.exists():point.rmdir()  # only empty, never recursively remove an unknown directory
        job.rmdir()
        print("OWNED_RESTORE_CLEANUP_VERIFIED",flush=True)

def main():
    if os.geteuid()!=0:raise PermissionError()
    os.umask(0o077);ROOT.mkdir(mode=0o700,exist_ok=True)
    if ROOT.is_symlink() or ROOT.stat().st_uid!=0 or ROOT.stat().st_mode&0o077:raise PermissionError()
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        clean()
        if sys.argv[1:]==["--cleanup"]:return
        if not sys.argv[1:]:raise ValueError("missing arguments")
        from restore import restore_approval
        ap=argparse.ArgumentParser(add_help=False);ap.add_argument("--approval",required=True,type=Path)
        a,_=ap.parse_known_args()
        restore_approval(a.approval)
        job=ROOT/("job-"+uuid.uuid4().hex);job.mkdir()
        unit="offline-"+job.name
        try:
            # A non-daemon child of this service is confined to its cgroup, independent of PID reuse.
            cmd=["systemd-run","--pty","--wait","--collect","--quiet","--unit="+unit,
                 "--description=Owned restore "+job.name,"-p","KillMode=control-group","-p","SendSIGKILL=yes",
                 "-p","Delegate=no","-p","PrivateNetwork=yes","-p","PrivateTmp=yes","-p","LimitCORE=0",
                 "-p","MemorySwapMax=0","-p","TimeoutStopSec=15s","unshare","--mount","--propagation","private",
                 sys.executable,"-B",str(Path(__file__).with_name("restore.py").resolve()),"--job",str(job),*sys.argv[1:]]
            sp.run(cmd,check=True)
        finally:clean()
if __name__=="__main__":
    try:main()
    except Exception:
        print("RESTORE_SUPERVISOR_INCOMPLETE; run supervisor.py --cleanup",file=sys.stderr)
        sys.exit(1)

