#!/usr/bin/python3 -ISB
import hashlib, json, os, re, stat, subprocess, sys, tempfile
from pathlib import Path

def require(ok):
    if not ok: raise SystemExit("STOP: PG16 installation refused")
def parent(path):
    for p in reversed((path,*path.parents)):
        if not os.path.lexists(p): p.mkdir(mode=0o755)
        st=p.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022)
def publish(file,body):
    fd,tmp=tempfile.mkstemp(dir=file.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(body)
            stream.flush()
            os.fchmod(stream.fileno(),0o755)
            os.fsync(stream.fileno())
        os.link(tmp,file)
    finally:
        os.unlink(tmp)
    d=os.open(file.parent,os.O_RDONLY|os.O_DIRECTORY)
    try: os.fsync(d)
    finally: os.close(d)

observed,approved,expected=sys.argv[1:]
require(os.getuid()==0 and observed==approved and re.fullmatch("sha256:[0-9a-f]{64}",approved))
files=[Path("/usr/lib/postgresql/16/bin/pg_dump"),Path("/usr/bin/pg_dump")]
require(not any(os.path.lexists(p) for p in files))
env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent","DOCKER_CONFIG":"/nonexistent"}
img="postgres@"+approved
meta=json.loads(subprocess.check_output(["/usr/bin/docker","--host=unix:///var/run/docker.sock","image","inspect",img],
                     env=env,stderr=subprocess.DEVNULL))[0]
require(img in meta["RepoDigests"] and meta["Os"]=="linux" and meta["Architecture"]=="amd64")
body=Path(__file__).with_name("pg16_dump.in").read_bytes()
require(body.count(b"@@PIN@@")==1)
body=body.replace(b"@@PIN@@",approved.encode())
digest=hashlib.sha256(body).hexdigest()
if expected=="preview":
    print("PG16_PREVIEW",digest)
    sys.exit(0)
require(expected==digest)
os.umask(0o022)
for f in files: parent(f.parent)
for f in files:
    publish(f,body)
    s=f.lstat()
    require(s.st_uid==0 and s.st_nlink==1 and s.st_mode==stat.S_IFREG|0o755 and f.read_bytes()==body)
    require(b" 16." in subprocess.check_output([str(f),"--version"],timeout=5,env=env))
print("PG16_CLIENT_READY",digest)
