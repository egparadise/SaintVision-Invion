from pathlib import Path
import hashlib, subprocess, pexpect, re
import job_channels as j
j.hosted()
def docker(*args):
    return subprocess.check_output(["docker",*args],text=True).strip()
ids={pc:docker("inspect","--format","{{.Id}}",pc) for pc in ("pc1","pc2","pc4","pc5")}
src=Path("/root/trial-export")
src.mkdir(mode=0o700)
c=j.attach(dict(users={"pc4":"operator"},middle={"export":src}),ids)
def run(pc,script):
    rc,out=c["channels"][pc](script,"")
    assert rc==0
    return out.strip()
inner=run("pc4-user","docker info --format '{{.ID}}'")
assert inner and inner!=docker("info","--format","{{.ID}}")
assert run("pc4-user","id -u")!="0"
assert docker("inspect","--format","{{len .Mounts}}","pc4")=="0"
print("PC4_SEPARATE_ENGINE",flush=True)
p=src/"verify.tar"
docker("save","-o",str(p),"busybox:1.37")
pin=hashlib.sha256(p.read_bytes()).hexdigest()
dest=Path(run("pc4-user",'mkdir -m700 "$HOME/saintvision-share" && mktemp -d "$HOME/saintvision-share/pc4-check.XXXXXXXX"'))/"verify.tar"
def fail(want):
    try:c["copy"]("pc3",p,"pc4-user",dest,want)
    except RuntimeError:return
    raise AssertionError("copy accepted")
fail("0"*64)
assert run("pc4-user",f"test ! -e {dest}")==""
c["copy"]("pc3",p,"pc4-user",dest,pin)
fail(pin)
assert run("pc4-user",f"stat -c '%U:%a' {dest}")=="operator:600"
assert run("pc4-user",f"sha256sum {dest}").split()[0]==pin
print("PC4_EXCLUSIVE_COPY_OK",flush=True)
line="read -r -p 'answer: ' v </dev/tty; echo done-$v"
with c["spawn"]("pc3",line) as a,c["spawn"]("pc4-user",line) as b:
    for child in (a,b):child.expect_exact("answer: ",timeout=15)
    for child,v in ((b,"B"),(a,"A")):
        child.sendline(v)
        child.expect_exact("done-"+v,timeout=10)
        child.expect(pexpect.EOF,timeout=10)
        child.close()
        assert child.exitstatus==0
print("PC3_PC4_TWO_TERMINALS_OK",flush=True)
rc,text=c["user_prompt"]("pc4",f"""set -eu
docker load -i {dest}
docker run --pull=never --network=none --rm busybox:1.37 echo PRIVATE_ENGINE_OK
test -z "$(docker ps -aq)"
""",[])
assert rc==0 and "PRIVATE_ENGINE_OK" in text
print("PC4_USER_NO_PULL_RUN_REMOVED",flush=True)
