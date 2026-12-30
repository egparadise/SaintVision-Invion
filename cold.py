# Functions copied verbatim from the approved r7 backup.py; site values are supplied locally.
import contextlib, datetime as dt, hashlib, json, os, re, subprocess as sp, sys, tempfile, time, urllib.parse
from pathlib import Path
CLOCK=time.monotonic
ACTIVE_DEADLINE=None
class CleanupFailure(Exception):pass
class watch:
    Failure=CleanupFailure
def require(ok):
    if not ok: raise ValueError("gate failed")

def run(*args, limit=5, data=None, codes=(0,)):
    if ACTIVE_DEADLINE is not None:
        require(CLOCK()<ACTIVE_DEADLINE)
        limit=min(limit,max(.01,ACTIVE_DEADLINE-CLOCK()))
    p=sp.run(args,input=data if data is not None else b"",capture_output=True,timeout=limit)
    require(p.returncode in codes)
    return p.stdout

def inspect(name, field):
    return run("docker","inspect","-f",field,name).decode().strip()

def writers():
    return run("docker","ps","-q","--no-trunc","--filter","volume="+VOL).decode().split()

def dig(b):return hashlib.sha256(b).hexdigest()

def checked_config(path, remaining=300):
    c=json.loads(Path(path).read_text())
    fields=("window_start","window_end","operator","cipher_medium","key_medium",
            "key_custodian","public_key_home","primary_fpr","enc_fpr","ca","api_ready","api_container",
            "api_jwks_path","backup_dir","offline_drill_record","startup_reserve_evidence")
    require(all(isinstance(c.get(k),str) and c[k].strip() for k in fields))
    require(c["api_jwks_path"]==SITE["jwks"])
    require(c["cipher_medium"].strip().casefold()!=c["key_medium"].strip().casefold())
    require(all(re.fullmatch("[A-F0-9]{40}",c[k]) for k in ("primary_fpr","enc_fpr")))
    now=dt.datetime.now(dt.timezone.utc)
    require(dt.datetime.fromisoformat(c["window_start"])<=now and
            now+dt.timedelta(seconds=remaining)<=dt.datetime.fromisoformat(c["window_end"]))
    require(urllib.parse.urlsplit(c["api_ready"]).hostname in {e[0] for e in SITE["endpoints"]})
    return c

def check_public_recipient(c):
    records=run("gpg","--homedir",c["public_key_home"],"--batch","--with-colons","--with-subkey-fingerprint","--list-keys",c["primary_fpr"]).decode().splitlines()
    allowed={}
    target=None
    for row in records:
        f=row.split(":")
        if f[0] in ("pub","sub"):
            target=(f[0],f[1] not in ("e","r","d","i") and (not f[6] or float(f[6])>time.time()+86400),f[11])
        elif f[0]=="fpr" and target:
            allowed[f[9]]=target
            target=None
    primary=allowed[c["primary_fpr"]]; sub=allowed[c["enc_fpr"]]
    require(primary[:2]==("pub",True) and sub[:2]==("sub",True) and "e" in sub[2])
    require(not run("gpg","--homedir",c["public_key_home"],"--batch","--with-colons","--list-secret-keys").strip())

    # Use the same trust model, recipient and flags as the stream writer.
    require(run("gpg","--homedir",c["public_key_home"],"--batch","--compress-algo","none",
                "--recipient",c["enc_fpr"]+"!","--encrypt","--output","-",data=b"preflight"))

def cold_state(root):
    state=inspect(ID,"{{.State.StartedAt}} {{.State.FinishedAt}} {{.State.Status}} {{.RestartCount}}").split()
    files=[]
    for path in sorted([root,*root.rglob("*")]):
        st=path.lstat()
        files.append((str(path.relative_to(root)),st.st_dev,st.st_ino,st.st_mode,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
    return (state,writers(),files)

def copy_worker(ro,out,c):
    out=Path(out)
    with sp.Popen(["tar","--numeric-owner","--one-file-system","-C",ro,"-cf","-","."],stdout=sp.PIPE,stderr=sp.DEVNULL) as tar:
        try:
            enc=sp.Popen(["gpg","--homedir",c["public_key_home"],"--batch","--compress-algo","none","--recipient",c["enc_fpr"]+"!","--encrypt","--output",str(out/"data.gpg.partial")],stdin=sp.PIPE,stderr=sp.DEVNULL)
            try:
                h=hashlib.sha256()
                while block:=tar.stdout.read(65536):
                    h.update(block);enc.stdin.write(block)
                enc.stdin.close()
                require(tar.wait()==0 and enc.wait()==0)
                with (out/"data.gpg.partial").open("rb") as f: os.fsync(f.fileno())
                (out/"plain.sha256.partial").write_text(h.hexdigest()+"  -\n")
            finally:
                if enc.poll() is None: enc.kill();enc.wait()
        finally:
            if tar.poll() is None: tar.kill();tar.wait()

@contextlib.contextmanager
def mountpoint():
    ro=tempfile.mkdtemp(prefix="cold-ro-")
    try:yield ro
    finally:
        try:os.rmdir(ro)
        except OSError:
            print("MOUNT_DIRECTORY_RETAINED",file=sys.stderr)

def unmount_preserving_error(ro):
    primary=sys.exc_info()[1]
    try:run("umount",ro)
    except Exception:
        print("MOUNT_CLEANUP_REQUIRED",file=sys.stderr)
        if primary is None:raise watch.Failure(16)

