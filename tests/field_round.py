"""Run the actual PowerShell block locally on the disposable Linux host."""
from pathlib import Path
import re
import sys
import pexpect
from pg_founding_handover import BLOCKS, clean, sha

def step(linux,action,batch="-",secret=None):
    data=dict(python=sys.executable,copy="/root/pc5copy",step=action,batch=batch,without="-")
    shell=(BLOCKS/"NB-174.ps1").read_text()
    raw=re.sub(r"(?m)^\$(\w+) = '<.*>'$",lambda m:"$"+m[1]+" = '"+data[m[1]]+"'",shell)
    path=linux.r.tmp/("round-"+action+".ps1")
    linux.r.put(path,raw.encode())
    if action=="first":
        import subprocess
        return subprocess.Popen(["pwsh","-NoLogo","-NoProfile","-File",str(path)],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=clean(),start_new_session=True)
    child=pexpect.spawn("pwsh",["-NoLogo","-NoProfile","-File",str(path)],timeout=240,encoding="utf8",env=clean(),echo=False)
    try:
        if action in ("seal","round"):
            word="BACKUP DONE" if action=="seal" else "PLACE"
            child.expect_exact(word+" 를 적으세요: ")
            child.sendline(word)
            if action=="seal":
                child.expect_exact("Key passphrase: ")
                child.sendline(secret.decode())
        child.expect(pexpect.EOF)
    except (pexpect.EOF,pexpect.TIMEOUT):
        raise RuntimeError("NB174 prompt",action,re.findall(r"node[1-5] [a-z]+|[A-Za-z]+Error|[가-힣 ]{5,}",child.before)[-8:]) from None
    finally:
        child.close(force=True)
    out=child.before
    if child.exitstatus!=0 or "ROUND_STEP_OK "+action not in out:
        raise RuntimeError("NB174",action,re.findall(r"node[1-5] [a-z]+|[A-Za-z]+Error|[가-힣 ]{5,}",out)[-10:])
    print("FIELD_174",action,flush=True)
    if action=="observe":
        assert "OBSERVED 5" in out
        return Path(re.search(r"관측 폴더\s+(\S+)",out)[1]),re.search(r"nonce\s+([0-9a-f]{64})",out)[1]
    return out

def distribute(linux,cycle):
    batch=sha(cycle.bundle/"batch.json")
    assert "ROUND READY 5" in step(linux,"round",batch)
    checked=Path("/etc/saintvision/s14")/batch/"checked.json"
    assert checked.is_file()
    return checked
