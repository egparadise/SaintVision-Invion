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
        # Do not publish paths, host identities, nonces or child output.
        for reason in ("operator files require a root-owned protected path",
                       "the node refused the observation", "renewals are not open here yet",
                       "unexpected observation", "public file required", "the fleet check refused",
                       "PermissionError", "FileNotFoundError", "ModuleNotFoundError", "ValueError"):
            if reason in out:
                print("ROUND_REFUSAL", reason, flush=True)
        if action == "observe":
            diagnose_source(linux)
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

def diagnose_source(linux):
    """On failed source observation only, locate the failing read without exposing the record."""
    import subprocess
    import secrets
    from handover_second import LAB
    code = """
import os, sys, traceback
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, '/opt/saintvision/normal/deploy/lan')
try:
    from node_fixed_host import dispatch
    dispatch(SimpleNamespace(command='inspect-source',worker_root=Path(sys.argv[1]),nonce=sys.argv[2]))
except Exception as exc:
    for frame in traceback.extract_tb(exc.__traceback__)[-5:]:
        print(Path(frame.filename).name, frame.name, frame.lineno)
    sys.exit(1)
"""
    for n in range(1,5):
        slot = "node"+str(n)
        pid = int((LAB/slot/"sshd.pid").read_text())
        probe = subprocess.run(["nsenter", "-m", "-t", str(pid), "/opt/saintvision/venv/bin/python",
                                "-IB", "-c", code, str(linux.workers[slot]), secrets.token_hex(32)],
                               capture_output=True, timeout=90, env={"PATH":"/usr/bin:/bin"})
        frames = [line for line in probe.stdout.decode("ascii","replace").splitlines()
                  if re.fullmatch(r"[a-z_]+[.]py [a-z_]+ [0-9]+",line)]
        print("SOURCE_DIAGNOSTIC",slot,probe.returncode,frames,flush=True)
