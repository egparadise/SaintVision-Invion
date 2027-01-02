"""Exercise the pinned local timer controls only in a new GitHub-hosted Linux VM."""
import hashlib, os, shlex, subprocess as sp, time, tempfile
from pathlib import Path
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.getuid()==0
base=Path("tests/founding_blocks")
src=(base/"NB-167.bash").read_text()
access=Path("keytime/access").resolve()
held=Path("/var/lib/sv-keytime/held")
assert not held.exists()
digest=hashlib.sha256((access/"sv-keytime.sh").read_bytes()).hexdigest()
assert digest in src
unit="owner-visible.timer"
def active():
    return sp.run(["systemctl","is-active","--quiet",unit]).returncode==0
def paste(step,expected,bad=False):
    import re
    code=src
    for key,val in (("ACCESS",access),("STEP",step)):
        code,count=re.subn(key+"='<[^']+>'",lambda _:key+"="+shlex.quote(str(val)),code)
        assert count==1
    p=sp.run(["bash","-c",(base/"NB-T0.bash").read_text()+"\n"+code],capture_output=True,text=True,timeout=120)
    if (p.returncode==0)==bad or expected not in p.stdout+p.stderr:
        print("unexpected",step,p.returncode,[s for s in ("업데이트","예약 작업","원격 화면","다른 로그인","조회","SSH","기록","목록","port") if s in p.stderr])
        raise ValueError(step)
    print("TIMER",step,p.returncode,expected)
for suffix,body in (("service","[Service]\nType=oneshot\nExecStart=/usr/bin/true\n"),("timer","[Timer]\nOnActiveSec=4h\n")):
    with Path("/run/systemd/system/owner-visible."+suffix).open("x") as stream:stream.write(body)
sp.run(["systemctl","daemon-reload"],check=True)
sp.run(["systemctl","start",unit],check=True)
assert active()
paste("check","NOT CLEAR",True)
try:
    paste("hold","KEY_USE_CLEAR")
    assert not active() and unit in held.read_text().splitlines()
    # Drop the shell between phases. Recovery must use the durable file, not shell state.
    paste("check","KEY_USE_CLEAR")
finally:
    if held.exists():paste("release","RELEASED")
assert active() and not held.exists()
paste("release","RELEASED")
assert active()
sp.run(["systemctl","stop",unit],check=True)
for suffix in ("timer","service"):Path("/run/systemd/system/owner-visible."+suffix).unlink()
sp.run(["systemctl","daemon-reload"],check=True)
print("OWNER_OK","167",hashlib.sha256(src.encode()).hexdigest())
