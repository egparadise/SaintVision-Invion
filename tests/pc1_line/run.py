"""Only a synthetic unprivileged account in a throwaway container, no SSH server."""
import os, sys, pexpect, subprocess as sp
from pathlib import Path
from hashlib import sha256
assert os.environ.get("TRIAL")=="container" and Path("/.dockerenv").exists()
assert os.getuid()!=0 and Path.home()==Path("/home/trial")
os.umask(0o077)
d=Path.home()/".ssh"
d.mkdir()
f=d/"authorized_keys"
def pub(name):
    sp.run(["ssh-keygen","-q","-t","ed25519","-C","trial","-N","","-f",name],check=True)
    return Path(name+".pub").read_bytes()
def fp(path):
    return sp.check_output(["ssh-keygen","-lf",path]).decode().split()[1]
raw=pub("fixture")
key=raw.split()[1]
other=pub("other")
other2=pub("end").rstrip()
source=Path("/tmp/370.sh").read_bytes()
cmd=source.decode()
for value in (str(Path.cwd()/"fixture.pub"),fp("fixture.pub"),fp("/etc/ssh/ssh_host_ed25519_key.pub"),"192.0.2.50"):
    import re
    cmd=re.sub(r"='<[^'\n]+>'","='"+value+"'",cmd,count=1)
print("SOURCE NB-370",sha256(source).hexdigest(),flush=True)
def paste(want,code,answer=None,change=False,**extra):
    child=pexpect.spawn("/bin/bash",["--norc","--noprofile","-c",cmd],encoding="utf-8",echo=False,timeout=10,env=dict(os.environ,**extra))
    if answer is not None:
        child.expect_exact("RESTRICT")
        assert "바꿀 줄" in child.before and "바꾼 뒤" in child.before
        if change: f.write_bytes(start+b"# concurrent\n")
        child.sendline(answer)
    child.expect(pexpect.EOF)
    child.close()
    assert want in child.before and child.exitstatus==code and "종료 코드 "+str(code) in child.before,(want,child.exitstatus)
def deny(data,reason,code=1,answer=None,**extra):
    f.write_bytes(data)
    paste(reason,code,answer,**extra)
    assert f.read_bytes()==data and not list(d.glob("*.bak"))
start=other+b"\n# reader\n"+raw+other2
deny(start,"본체",2,SSH_CONNECTION="fixture")
deny(start,"확인하지 않았습니다",answer="")
deny(start+raw,"한 줄만")
deny(other+b"restrict "+raw,"옵션")
deny(other,"한 줄만")
(d/"authorized_keys2").write_bytes(raw)
deny(start,"authorized_keys2")
(d/"authorized_keys2").unlink()
paste("그사이 내용",1,"RESTRICT",change=True)
assert f.read_bytes()==start+b"# concurrent\n" and not list(d.glob("*.bak"))
f.write_bytes(start)
paste("PC1_KEY_RESTRICTED",0,"RESTRICT")
expected=b'from="192.0.2.50",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 '+key+b" pc5-first\n"
assert f.read_bytes()==start.replace(raw,expected)
backup,=d.glob("*.bak")
assert backup.read_bytes()==raw and backup.stat().st_mode==f.stat().st_mode==0o100600
paste("PC1_KEY_ALREADY_RESTRICTED",0)
assert f.read_bytes()==start.replace(raw,expected) and backup.read_bytes()==raw
print("PC1_RESTRICT_OK refused=7 preserved=2 replay=1")

body=Path("/tmp/225a.sh").read_text()
for step,mark in (("add","PC1_KEY_READY"),("remove","PC1_KEY_REMOVED")):
    cmd=body
    for v in (step,str(Path.cwd()/"fixture.pub"),fp("fixture.pub"),fp("/etc/ssh/ssh_host_ed25519_key.pub"),"192.0.2.50"):
        cmd=re.sub(r"='<[^'\n]+>'","='"+v+"'",cmd,count=1)
    if step=="add":
        paste(mark,0)
    else:
        child=pexpect.spawn("/bin/bash",["--norc","--noprofile","-c",cmd],encoding="utf-8",echo=False,timeout=14)
        child.expect_exact("REMOVE")
        child.sendline("REMOVE")
        child.expect(pexpect.EOF)
        child.close()
        assert child.exitstatus==0 and mark in child.before and "종료 코드 0" in child.before
assert f.read_bytes()==start.replace(raw,b"")+b"\n" and backup.read_bytes()==raw
print("NB225A_ADD_REMOVE_OK")
