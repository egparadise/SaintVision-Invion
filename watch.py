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

@contextlib.contextmanager
def lock(directory):
    import fcntl
    with (directory/"restart.lock").open("a") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        yield

def eligible(b):
    ws=b.writers()
    if ws and ws!=[b.ID]:raise Failure(11)
    state=b.inspect(b.ID,"{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}}").split()
    if len(state)!=3:raise Failure(14)
    if state[1]=="true" or state[2]=="137":raise Failure(13)
    return state[0]

def start_once(b,root):
    with lock(root):
        state=eligible(b)
        if state=="running":return
        if state!="exited":raise Failure(14)
        marker=root/"start-issued"
        if marker.exists():return
        marker.touch(exist_ok=False)
        try:b.run("docker","start",b.ID,limit=12)
        except (ValueError,OSError,subprocess.TimeoutExpired):pass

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
        b.run("systemd-run","--quiet","--collect","--unit="+self.name,f"--on-active={b.SITE['seconds']}s",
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
    if not re.fullmatch(re.escape(b.SITE["prefix"])+r"[a-f0-9]{32}",name) or (root/"owner").read_text()!=name:raise Failure(2)
    with lock(root):
        (root/"fired").touch()
        if not (root/"stop-issued").exists():return
    start_once(b,root)
    # The parent may have lost its session or died. Verify on the independent timer.
    import time
    c=json.loads((root/"watch-config.json").read_text())
    expected=(root/"precheck.sha256").read_text()
    b.ACTIVE_DEADLINE=b.CLOCK()+115
    hits=0
    try:
        while b.CLOCK()<b.ACTIVE_DEADLINE:
            try:
                state=eligible(b)
                if state=="running" and b.dig(repr(b.public_probes(c)).encode())==expected:
                    hits+=1
                    if hits==2:
                        for n in ("plain.sha256.partial","data.gpg.partial"):
                            (root/n).unlink(missing_ok=True)
                        return
                else:hits=0
            except (ValueError,KeyError,TypeError,StopIteration,OSError,subprocess.TimeoutExpired):hits=0
            time.sleep(1)
    finally:b.ACTIVE_DEADLINE=None
    raise Failure(12 if eligible(b)=="running" else 10)
if __name__=="__main__":
    import backup as b
    try:fire(b,Path(sys.argv[1]),sys.argv[2])
    except Exception as e:
        print(MESSAGES.get(getattr(e,"code",14),MESSAGES[14]),file=sys.stderr)
        sys.exit(getattr(e,"code",14))

