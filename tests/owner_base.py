"""Disposable base backup, remote ciphertext readback, local PG16 verification."""
import hashlib, os, re, shlex, subprocess, sys, time, json, uuid, tempfile, signal, shutil
from pathlib import Path
import pexpect, psycopg

assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.getuid()!=0
os.umask(0o077)
root=Path(tempfile.mkdtemp(dir=Path.home()))
blocks=Path("tests/founding_blocks")
def script(n):return (blocks/f"NB-{n}.bash").read_text()
def call(*args):return subprocess.check_output(args,stderr=subprocess.DEVNULL,text=True).strip()
def sql(query,args=()):
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"]) as c:
        cur=c.execute(query,args)
        if cur.description:return cur.fetchall()
tenant=str(uuid.uuid4())
actor="usr_"+"2"*26
sql("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
sql("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'fixture','Fixture')",(tenant,))
sql("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,'fixture','Fixture')",(tenant,actor))
def rows():return sql("SELECT backup_id,off_site,verified FROM public.backup_records WHERE tenant_id=%s ORDER BY 1",(tenant,))
work,keep,far,seen,opened,key,domains=[root/n for n in ("work","keep","far","seen","opened","key","map.json")]
for p in (work,keep,far,seen):p.mkdir()
domains.write_text(json.dumps({"schemaVersion":"inv-off-site-failure-domains:2","domains":[
    {"id":"control-server","mounts":[{"locationPrefix":"control-server/base/","readRoot":str(keep)}]},
    {"id":"restore-host","mounts":[{"locationPrefix":"restore-host/base/","readRoot":str(seen)}]}]}))
call("age-keygen","-o",key)
recipient=call("age-keygen","-y",key)
image=call("docker","inspect","-f","{{.Image}}",os.environ["INV_S12_POSTGRES"])
name="base-trial.tar.age"
take=dict(TENANT=tenant,ACTOR=actor,CONTAINER=os.environ["INV_S12_POSTGRES"],RECIPIENT=recipient,WORK=work,KEEP=keep,NAME=name)
def mounted():return subprocess.run(["findmnt","-M",seen],capture_output=True).returncode==0
def paste(n,values,expected="",*,bad=False,ask=False,interrupt=None):
    body=script(n)
    for k,v in values.items():
        body,count=re.subn(r"\b"+k+r"='<[^']+>'",lambda _:k+"="+shlex.quote(str(v)),body,count=1)
        assert count==1,k
    assert not re.search(r"='<[^']+>'",body)
    proc=pexpect.spawn("/bin/bash",["-c",script("T0")+"\n"+body],env=dict(os.environ,REPO=str(Path.cwd()),PYTHON_BIN=sys.executable),timeout=160,encoding="utf8",echo=False)
    try:
        if ask:
            proc.expect_exact("DSN(화면에 나오지 않음): ")
            proc.sendline(os.environ["INV_TEST_ADMIN_DSN"])
        if interrupt:
            until=time.monotonic()+80
            while time.monotonic()<until and proc.isalive() and not interrupt():time.sleep(.002)
            assert proc.isalive()
            proc.sendintr()
        proc.expect(pexpect.EOF)
        out=proc.before
    finally:proc.close()
    assert os.environ["INV_TEST_ADMIN_DSN"] not in out
    if (proc.exitstatus==0)==bad or expected not in out:
        raise AssertionError((n,proc.exitstatus,expected,re.findall(r"error|refused|failed|Permission denied|중단|invalid|not found",out,re.I)[-5:]))
    assert not mounted() and not list(work.glob("plain-*"))
    print("BASE_CASE",n,proc.exitstatus,"cut" if interrupt else "reject" if bad else "normal",flush=True)
    return out
def mark(n):print("OWNER_OK",n,hashlib.sha256(script(n).encode()).hexdigest(),flush=True)

paste("82a",dict(take,ACTOR="nobody"),"not an active user",bad=True,ask=True)
assert not rows() and not (keep/name).exists()
out=paste("82a",take,"BASE_BACKUP_OK recorded",ask=True)
backup,digest,plain=re.search(r"BACKUP='([^']+)' SHA256='([^']+)' PLAIN_SHA256='([^']+)'",out).groups()
assert len(rows())==1
assert backup in paste("82a",take,"BASE_BACKUP_OK replayed",ask=True)
mark("82a")
move=dict(NAME=name,BACKUP=backup,SHA256=digest,TENANT=tenant,ACTOR=actor,KEEP=keep,MAP=domains,FAR_HOST=os.environ["USER"]+"@localhost",FAR=far,SEEN=seen)
paste("82b",dict(move,SHA256="0"*64),bad=True)
assert not (far/name).exists()
(far/(name+".partial")).write_bytes(b"partial")
paste("82b",dict(move,BACKUP="bkp_"+"0"*26),"source backup is unavailable",bad=True,ask=True)
assert not list(far.glob("*.partial")) and len(rows())==1 and (far/name).read_bytes()==(keep/name).read_bytes()
paste("82b",move,bad=True,ask=True,interrupt=mounted)
assert not mounted()
paste("82b",move,"OFFSITE_OK",ask=True)
assert len(rows())==2 and sum(1 for _,off,verified in rows() if off and verified)==1
paste("82b",move,"OFFSITE_OK",ask=True)
assert len(rows())==2
mark("82b")
view=dict(NAME=name,SHA256=digest,PLAIN_SHA256=plain,FAR=far,KEY=key,OPEN=opened,IMAGE=image,AFTER="delete")
paste("82c",dict(view,PLAIN_SHA256="0"*64),bad=True)
assert not opened.exists()
for mode in ["delete","keep"]:
    paste("82c",dict(view,AFTER=mode),bad=True,interrupt=lambda:(opened/"base.tar").exists())
    assert not opened.exists()
    paste("82c",dict(view,AFTER=mode),"OPEN_OK "+name+" "+mode)
    assert opened.exists()==(mode=="keep")
assert (opened/"data/backup_label").is_file() and not (opened/"base.tar").exists()
paste("82c",view,bad=True)
assert (opened/"data/backup_label").is_file()
shutil.rmtree(root)
assert not root.exists()
mark("82c")
