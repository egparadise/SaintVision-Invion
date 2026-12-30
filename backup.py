"""Review-only offline cold-backup runner. No operation without a populated approval file."""
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import tempfile
import time
import urllib.parse
import watch

SITE=json.loads(Path(__file__).with_name("site.json").read_text())
ID,OLD,VOL,ISSUER=(SITE[k] for k in ("id","old","volume","issuer"))
CLOCK=time.monotonic
ACTIVE_DEADLINE=None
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

def canonical_mounts(raw):
    return sorted(json.dumps(m,sort_keys=True,separators=(",",":")) for m in json.loads(raw))

def equal_evidence(label,left,right):
    if left==right:return True
    # Record both compared values as fingerprints without logging addresses or host paths.
    print(label,"expected_sha256="+dig(repr(left).encode()),"observed_sha256="+dig(repr(right).encode()),file=sys.stderr,flush=True)
    return False

def cold_state(root):
    state=inspect(ID,"{{.State.StartedAt}} {{.State.FinishedAt}} {{.State.Status}} {{.RestartCount}}").split()
    files=[]
    for path in sorted([root,*root.rglob("*")]):
        st=path.lstat()
        files.append((str(path.relative_to(root)),st.st_dev,st.st_ino,st.st_mode,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
    return (state,writers(),files)

def public_probes(c):
    facts=[]
    mounts=json.loads(inspect(ID,"{{json .Mounts}}"))
    tls=next(m for m in mounts if m["Destination"]==SITE["tls_mount"])
    require(not tls["RW"])
    cert=Path(tls["Source"])/SITE["cert_file"];key=cert.with_name(SITE["key_file"])
    for name in (cert,key):
        require(name.is_file() and not name.is_symlink())
        run("docker","exec",ID,"sh","-c",'test -r "$1"',"check",SITE["tls_mount"]+"/"+name.name)
    require(not key.stat().st_mode & 0o007)
    run("openssl","x509","-in",str(cert),"-checkend","86400","-noout")
    pub=run("openssl","x509","-in",str(cert),"-pubkey","-noout")
    require(run("openssl","pkey","-pubin","-outform","DER",data=pub)==
            run("openssl","pkey","-in",str(key),"-pubout","-outform","DER"))
    disk_leaf=dig(run("openssl","x509","-in",str(cert),"-outform","DER"))
    for host,port in SITE["endpoints"]:
        base=["curl","--noproxy","*","--max-time","3","-sS","--cacert",c["ca"],"--connect-to",f"{urllib.parse.urlsplit(ISSUER).hostname}:443:{host}:{port}"]
        def fetch(url):
            reply=run(*base,"-w","\n%{http_code}",url)
            body,status=reply.rsplit(b"\n",1)
            require(status==b"200")
            return json.loads(body)
        disc=fetch(ISSUER+"/.well-known/openid-configuration")
        require(disc["issuer"]==ISSUER and disc["jwks_uri"]==ISSUER+"/protocol/openid-connect/certs" and disc["token_endpoint"]==ISSUER+"/protocol/openid-connect/token")
        keys=fetch(disc["jwks_uri"])["keys"];require(keys)
        canon=sorted(json.dumps(k,sort_keys=True,separators=(",",":")) for k in keys)
        raw=run("openssl","s_client","-connect",f"{host}:{port}","-servername",urllib.parse.urlsplit(ISSUER).hostname,"-showcerts")
        leaf=dig(run("openssl","x509","-outform","DER",data=raw));require(leaf==disk_leaf)
        negative=run(*base,"-w","\n%{http_code}","-d","grant_type=invalid-preflight",disc["token_endpoint"])
        body,status=negative.rsplit(b"\n",1);require(status in (b"400",b"401"))
        facts.append((leaf,run("openssl","x509","-noout","-enddate",data=raw),
            [disc[k] for k in ("issuer","authorization_endpoint","token_endpoint","end_session_endpoint","jwks_uri")],
            canon,status,json.loads(body)["error"]))
    require(run("curl","--noproxy","*","-sS","-o","/dev/null","-w","%{http_code}","--max-time","3",c["api_ready"])==b"200")
    facts.append(dig(run("docker","exec",c["api_container"],"cat",c["api_jwks_path"])))
    facts.append(dig(run("curl","--noproxy","*","-fsS","--max-time","3",SITE["portal"])))
    require(writers()==[ID])
    refs=run("docker","ps","-a","--filter","volume="+VOL,"--format","{{.Names}}").decode().split()
    require(set(refs)=={OLD,SITE["container"]})
    require(inspect(ID,"{{.HostConfig.AutoRemove}} {{.HostConfig.RestartPolicy.Name}}")=="false unless-stopped")
    require(inspect(OLD,"{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}")=="exited unless-stopped")
    facts.append(canonical_mounts(inspect(ID,"{{json .Mounts}}")))
    facts.extend([inspect(ID,f) for f in ("{{.Id}}","{{.Image}}","{{json .Args}}","{{json .HostConfig.PortBindings}}","{{.RestartCount}}")])
    facts.append(inspect(OLD,"{{.State.StartedAt}} {{.State.FinishedAt}}"))
    return facts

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

class Runtime:
    def __init__(self,c,config,src,ro,out):
        self.c,self.config,self.src,self.ro,self.out=c,config,src,ro,out
        self.state=watch.state_path(out)
        self.timer=watch.Timer(sys.modules[__name__],self.state)
    def snapshot(self):return public_probes(self.c)
    def stop(self):
        self.timer.check()
        watch.control(sys.modules[__name__],self.state,"stop")
        require(inspect(ID,"{{.State.Status}} {{.State.Pid}} {{.State.OOMKilled}} {{.State.ExitCode}}") in ("exited 0 false 0","exited 0 false 143"))
    def copy(self,deadline,cancel):
        require(not writers())
        (self.out/"stopped.utc").write_text(inspect(ID,"{{.State.FinishedAt}}"))
        root=Path(self.ro);require((root/SITE["database_file"]).is_file() and not any(root.rglob("*.lock.db")))
        p=sp.run(["lsof","-nP","+D",self.src],capture_output=True,timeout=max(.1,min(5,deadline-CLOCK())))
        require(p.returncode==1 and not p.stdout and not p.stderr)
        initial=cold_state(root)
        require(initial[0][2]=="exited" and not initial[1])
        p=sp.Popen([sys.executable,__file__,"--stream",self.ro,str(self.out),self.config],start_new_session=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        try:
            while p.poll() is None:
                require(not cancel() and CLOCK()<deadline)
                time.sleep(.05)
            after=cold_state(root)
            if initial!=after:
                for label,value in (("before",initial),("after",after)):
                    state,active,files=value
                    print("cold_copy",label,"started/finished/status/restarts=",*state,
                          "writers=",len(active),"source_sha256=",dig(repr(files).encode()),file=sys.stderr,flush=True)
                raise ValueError("cold source changed")

            require(p.returncode==0)
        finally:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=2)
    def recover(self,before,deadline):
        global ACTIVE_DEADLINE
        ACTIVE_DEADLINE=deadline
        try:self.recover_until(before,deadline)
        finally:ACTIVE_DEADLINE=None
    def recover_until(self,before,deadline):
        # Stop RPC may complete after a client timeout. Recheck healthy state twice.
        good=0
        while CLOCK()<deadline:
            try:
                watch.control(sys.modules[__name__],self.state,"start")
                if equal_evidence("recovery",before,self.snapshot()):
                    good+=1
                    if good==2:return
                else:good=0
            except (ValueError,KeyError,TypeError,StopIteration,OSError,sp.TimeoutExpired):good=0
            time.sleep(1)
        raise RuntimeError("recovery unverified")
    def finish(self):
        name=self.out/"data.gpg.partial"
        with name.open("rb") as f:
            h=hashlib.file_digest(f,"sha256").hexdigest()
        (self.out/"cipher.sha256").write_text(h+"  data.tar.gpg\n")
        (self.out/"plain.sha256.partial").rename(self.out/"plain.sha256")
        name.rename(self.out/"data.tar.gpg")

def perform(rt):
    cancelled=False
    def notify(*unused):
        nonlocal cancelled
        cancelled=True
    previous={}
    for sig in (signal.SIGINT,signal.SIGTERM,getattr(signal,"SIGHUP",None)):
        if sig is not None:previous[sig]=signal.signal(sig,notify)
    try:
        before=rt.snapshot()
        require(not cancelled)
        (rt.state/"owner").write_text(rt.timer.name)
        (rt.state/"precheck.sha256").write_text(dig(repr(before).encode()))
        (rt.state/"watch-config.json").write_text(json.dumps({k:rt.c[k] for k in ("ca","api_ready","api_container","api_jwks_path")}))
        watch.archive_alert()
        rt.timer.arm()
        start=CLOCK()
        failed=False
        try:
            rt.stop()
            require(not cancelled)
            rt.copy(start+SITE["seconds"]-5,lambda:cancelled or (rt.state/"fired").exists())
        except Exception:
            failed=True
        try:
            rt.recover(before,start+300)
        except watch.Failure:raise
        except Exception:
            try:state=watch.eligible(sys.modules[__name__])
            except watch.Failure:raise
            except Exception:raise watch.Failure(14)
            raise watch.Failure(12 if state=="running" else 10)
        try:rt.timer.disarm()
        except Exception:raise watch.Failure(15)
        if cancelled or failed or (rt.state/"fired").exists():
            for name in ("data.gpg.partial","plain.sha256.partial"):
                try:(rt.out/name).unlink(missing_ok=True)
                except OSError:print("PARTIAL_CLEANUP_REQUIRED",file=sys.stderr)
            raise watch.Failure(1)
        try:rt.finish()
        except Exception:raise watch.Failure(1)
    finally:
        for sig,handler in previous.items():signal.signal(sig,handler)

def main(config):
    import shutil
    require(sys.version_info >= (3,11))
    c=checked_config(config)
    import fcntl
    require(os.geteuid()==0)
    global active_lock
    active_lock=open(SITE["lock"],"a")
    fcntl.flock(active_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    require(os.geteuid()==0 and os.readlink("/proc/self/ns/mnt")!=os.readlink("/proc/1/ns/mnt"))
    require(run("findmnt","-no","PROPAGATION","-T","/").strip()==b"private")
    os.umask(0o077);check_public_recipient(c)
    src=run("docker","volume","inspect","-f","{{.Mountpoint}}",VOL).decode().strip()
    directory=Path(c["backup_dir"]).resolve(strict=True)
    require(directory.stat().st_uid==0 and directory.stat().st_mode & 0o077==0)
    with mountpoint() as ro:
        run("mount","--bind",src,ro)
        try:
            run("mount","-o","remount,bind,ro,noatime",ro)
            require(b"ro" in run("findmnt","-no","VFS-OPTIONS","--mountpoint",ro).strip().split(b","))
            size=int(run("du","--apparent-size","-sb",ro).split()[0])
            require(0<size and size/(303.41*2**20)*1.5+15<115 and shutil.disk_usage(directory).free>2*size+64*2**20)
            out=Path(tempfile.mkdtemp(prefix="cold-job-",dir=directory))
            with tempfile.NamedTemporaryFile(dir=directory) as test:
                require(str(os.getpid()).encode() in run("lsof","-t","--",test.name).split())
            watch.state_path(out).mkdir(mode=0o700)
            perform(Runtime(c,str(Path(config).resolve()),src,ro,out))
        finally:unmount_preserving_error(ro)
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

def stream_entry(ro,out,config):
    active=checked_config(config,remaining=0)
    stage=Path(out).resolve(strict=True)
    require(stage.parent==Path(active["backup_dir"]).resolve(strict=True))
    require(os.geteuid()==0 and (watch.state_path(stage)/"stop-issued").is_file() and not (watch.state_path(stage)/"fired").exists())
    require(not writers())
    require(b"ro" in run("findmnt","-no","VFS-OPTIONS","--mountpoint",ro).strip().split(b","))
    try:copy_worker(ro,str(stage),active)
    finally:
        if (watch.state_path(stage)/"fired").exists():
            for n in ("plain.sha256.partial","data.gpg.partial"):
                (stage/n).unlink(missing_ok=True)

if __name__=="__main__":
    try:
        if len(sys.argv)==5 and sys.argv[1]=="--stream":
            stream_entry(*sys.argv[2:])
        elif len(sys.argv)==2:main(sys.argv[1])
        else:raise ValueError()
    except Exception:
        code=getattr(sys.exc_info()[1],"code",2)
        print(watch.MESSAGES[code],file=sys.stderr)
        if code in (10,11,12,13,14):
            print("docker inspect -f '{{.State.Status}} {{.State.OOMKilled}} {{.State.ExitCode}}' "+ID,file=sys.stderr)
            print("docker ps --filter volume="+VOL,file=sys.stderr)
            if code in (10,13,14):print("Once the cause is resolved and volume has no writer: docker start "+ID,file=sys.stderr)
        sys.exit(code)

