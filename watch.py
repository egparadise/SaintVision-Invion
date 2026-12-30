"""Independent one-shot watchdog and single-start arbitration (Linux/systemd)."""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

class Failure(Exception):
    def __init__(self, code): self.code=code

MESSAGES={1:"BACKUP_FAILED_SERVICE_VERIFIED_UP",2:"PREFLIGHT_REFUSED",
          10:"CRITICAL_SERVICE_DOWN",11:"CRITICAL_UNEXPECTED_WRITER",
          12:"SERVICE_RUNNING_READINESS_UNVERIFIED",13:"CRITICAL_OOM_OR_137",
          14:"CRITICAL_SERVICE_STATE_UNKNOWN",15:"SERVICE_VERIFIED_UP_TIMER_CLEANUP_FAILED",16:"MOUNT_CLEANUP_FAILED"}

def state_path(output):
    return Path("/run")/("offline-state-"+output.name)

def control(b,root,action):
    # The independent child owns the kernel lock even if the interactive parent is suspended.
    args=["flock","--timeout","3","--conflict-exit-code","75","/run/offline-recovery-control.lock",
          sys.executable,str(Path(__file__).resolve()),"--control",action,str(root)]
    result=subprocess.run(args,timeout=70 if action=="stop" else 20,capture_output=True,start_new_session=True,stdin=subprocess.DEVNULL)
    if result.returncode in (11,13,14):raise Failure(result.returncode)
    if result.returncode:raise ValueError("control unavailable")

def locked_control(b,root,action):
    if action=="stop":
        if (root/"fired").exists():raise Failure(2)
        generation=b.inspect(b.ID,"{{.State.StartedAt}}")
        if not generation:raise Failure(14)
        with (root/"stop-issued").open("x") as mark:
            mark.write(generation)
        b.run("docker","stop","--time","60",b.ID,limit=65)
    elif action=="start":
        state=eligible(b)
        if state=="running":
            # A successful health probe of the original instance cannot settle an outstanding stop.
            if not root.is_dir():raise ValueError("recovery metadata unavailable")
            marker=root/"stop-issued"
            if marker.exists():
                generation=marker.read_text().strip()
                if not generation or generation==b.inspect(b.ID,"{{.State.StartedAt}}"):
                    raise ValueError("stop has not settled")
            return
        if state!="exited":raise Failure(14)
        b.run("docker","start",b.ID,limit=12)
    else:raise Failure(2)

def eligible(b):
    ws=b.writers()
    if ws and ws!=[b.ID]:raise Failure(11)
    state=b.inspect(b.ID,"{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}}").split()
    if len(state)!=3:raise Failure(14)
    if state[1]=="true" or state[2]=="137":raise Failure(13)
    return state[0]

class Timer:
    def __init__(self,b,root):
        self.b=b;self.root=root
        self.name=b.SITE["prefix"]+uuid.uuid4().hex
    def arm(self):
        b=self.b
        pane=b.run("tmux","display-message","-p","#{pane_pid}").decode().strip()
        pid=os.getpid()
        while str(pid)!=pane:
            if pid<=1:raise Failure(2)
            pid=int(Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()[1])
        b.run("systemd-run","--quiet","--unit="+self.name,f"--on-active={b.SITE['seconds']}s",
              "--timer-property=AccuracySec=1s",sys.executable,str(Path(__file__).resolve()),
              str(self.root),self.name)
        try:self.check()
        except Exception:
            self.disarm()
            raise
    def check(self):
        self.b.run("systemctl","is-active","--quiet",self.name+".timer")
        self.b.require(self.b.run("systemctl","show","-p","SubState","--value",self.name+".timer").strip()==b"waiting")
        self.b.require(not (self.root/"fired").exists())
    def disarm(self):
        # A fired, collected transient unit may already have disappeared.
        for suffix in (".timer",".service"):
            unit=self.name+suffix
            load=self.b.run("systemctl","show","-p","LoadState","--value",unit,codes=(0,4)).strip()
            if load!=b"not-found":self.b.run("systemctl","stop",unit,codes=(0,5))
            state=self.b.run("systemctl","show","-p","ActiveState","--value",unit,codes=(0,4)).strip()
            self.b.require(state==b"inactive")

def fire(b,root,name):
    if not re.fullmatch(re.escape(b.SITE["prefix"])+r"[a-f0-9]{32}",name):raise Failure(2)
    import time
    # The target is pinned in the locally installed package. Recovery does not need the backup medium.
    try:(root/"fired").touch()
    except OSError:print("RECOVERY_METADATA_UNAVAILABLE",file=sys.stderr)
    hits=0
    end=b.CLOCK()+115
    while b.CLOCK()<end:
        try:
            control(b,root,"start")
            c=json.loads((root/"watch-config.json").read_text())
            expected=(root/"precheck.sha256").read_text()
            actual=b.dig(repr(b.public_probes(c)).encode())
            if b.equal_evidence("timer_health",expected,actual):
                hits+=1
                if hits==2:
                    (root/"watch-verified").touch()
                    return
            else:hits=0
        except (ValueError,KeyError,TypeError,StopIteration,OSError,subprocess.TimeoutExpired):hits=0
        time.sleep(1)
    raise Failure(12 if eligible(b)=="running" else 10)
ALERT=Path("/run/offline-recovery-owner-alert")

def archive_alert():
    if ALERT.exists():
        ALERT.rename(ALERT.with_name(ALERT.name+".previous-"+uuid.uuid4().hex))

def owner_alert(code):
    archive_alert()
    ALERT.write_text(MESSAGES.get(code,"RECOVERY_FAILED")+"\n")

if __name__=="__main__":
    import backup as b
    try:
        if len(sys.argv)==4 and sys.argv[1]=="--control":locked_control(b,Path(sys.argv[3]),sys.argv[2])
        else:fire(b,Path(sys.argv[1]),sys.argv[2])
    except Exception as e:
        code=getattr(e,"code",14)
        # A failed docker client call during start is retryable under the outer deadline.
        if sys.argv[1:3]==["--control","start"] and not isinstance(e,Failure):code=1
        print(MESSAGES.get(code,"RECOVERY_FAILED"),file=sys.stderr)
        if sys.argv[1]!="--control":
            print("OWNER_ACTION_REQUIRED: inspect container state and writers; when safe: docker start "+b.ID,file=sys.stderr,flush=True)
            try:owner_alert(code)
            except OSError:pass
            subprocess.run(["logger","-p","daemon.crit","--","Cold backup recovery needs owner attention; inspect the failed systemd unit"])
        sys.exit(code)
