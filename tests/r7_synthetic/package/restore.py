"""Offline Keycloak 26.4.7 clone. Linux production entry point requires tmpfs and a disconnected VM."""
import argparse, contextlib, datetime as dt, hashlib, json, os, secrets, shutil, signal, socket
import subprocess as sp
import sys, tarfile, tempfile, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path, PurePosixPath

def check(ok):
    if not ok:raise ValueError("restore gate failed")

def digest(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        while block:=f.read(1048576):h.update(block)
    return h.hexdigest()

def unpack(tar, data):
    data.mkdir()
    seen=set()
    with tarfile.open(tar,"r:") as archive:
        for m in archive:
            path=PurePosixPath(m.name)
            check(not path.is_absolute() and ".." not in path.parts and "\\" not in m.name and ":" not in m.name)
            target=data.joinpath(*path.parts)
            if m.isdir():target.mkdir(parents=True,exist_ok=True);continue
            check(m.isreg() and target not in seen);seen.add(target)
            target.parent.mkdir(parents=True,exist_ok=True)
            with target.open("xb") as dest, archive.extractfile(m) as src:shutil.copyfileobj(src,dest)
    check((data/"h2/keycloakdb.mv.db").is_file())

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def count_api(base,user,password,cutoff):
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def api(path,auth=None,form=None):
        req=urllib.request.Request(base+path,data=urllib.parse.urlencode(form).encode() if form else None)
        if auth:req.add_header("Authorization","Bearer "+auth)
        with client.open(req,timeout=4) as resp:return json.load(resp)
    auth=api("/realms/master/protocol/openid-connect/token",form=dict(grant_type="password",client_id="admin-cli",username=user,password=password))["access_token"]
    rows={}
    for realm in api("/admin/realms?briefRepresentation=true",auth):
        name=realm["realm"]; prefix="/admin/realms/"+urllib.parse.quote(name,safe="")
        count=api(prefix+"/users/count",auth)
        check(type(count) is int and count>=0)
        if name=="master":
            check(count>=1);count-=1
        latest=None
        for event in ("CREATE","UPDATE","DELETE"):
            first=0
            while True:
                params=urllib.parse.urlencode(dict(operationTypes=event,includeRepresentation="false",first=first,max=100))
                page=api(prefix+"/admin-events?"+params,auth)
                check(isinstance(page,list) and first<1000000)
                for entry in page:
                    t=entry["time"]
                    if entry.get("operationType")==event and type(t) is int and t<=cutoff:
                        latest=max(latest or t,t)
                if len(page)<100:break
                first+=len(page)
        bucket=name if name in ("master",json.loads(Path(__file__).with_name("site.json").read_text())["realm"]) else "other"
        n,previous,missing=rows.get(bucket,(0,None,False))
        rows[bucket]=n+count,max([i for i in (previous,latest) if i is not None],default=None),missing or latest is None
    check("master" in rows)
    return rows

def stop_child(proc):
    if os.name=="nt":
        # Synthetic Windows harness only. Kill descendants of this invocation.
        import psutil
        tree=psutil.Process(proc.pid).children(recursive=True) if proc.poll() is None else []
        if proc.poll() is None:
            sp.run(["taskkill","/PID",str(proc.pid),"/T","/F"],stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        proc.wait(timeout=15)
        for child in tree:
            if child.is_running():
                with contextlib.suppress(psutil.NoSuchProcess):child.kill()
        _,alive=psutil.wait_procs(tree,timeout=10)
        check(not alive)
    else:
        try:os.killpg(proc.pid,signal.SIGTERM)
        except ProcessLookupError:pass
        try:proc.wait(timeout=15)
        except sp.TimeoutExpired:pass
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        proc.wait(timeout=5)

def collect(root, kc_dist, make_tar, expected_sha, cutoff, inject=None):
    proc=None
    listen_port=None
    work=Path(tempfile.mkdtemp(prefix="restore-",dir=root))
    try:
        home=work/"kc"
        check(not (kc_dist/"data/h2").exists())
        shutil.copytree(kc_dist,home,ignore=shutil.ignore_patterns("data"))
        tar=work/"plain.tar";make_tar(tar)
        check(digest(tar)==expected_sha)
        unpack(tar,home/"data")
        tar.unlink()
        env={k:v for k,v in os.environ.items() if k.upper() in ("OS","PATH","SYSTEMROOT","COMSPEC","PATHEXT","JAVA_HOME","WINDIR","SYSTEMDRIVE","USERNAME","USER")}
        env.update(HOME=str(work),USERPROFILE=str(work),TMP=str(work),TEMP=str(work),TMPDIR=str(work),
                   JAVA_OPTS_KC_HEAP="-Xms96m -Xmx512m",KC_CACHE="local",JAVA_OPTS_APPEND="-Djava.io.tmpdir="+str(work))
        cli=str(home/"bin"/("kc.bat" if os.name=="nt" else "kc.sh"))
        user="restore-"+secrets.token_hex(16);password=secrets.token_urlsafe(32)
        def command(args,extra=None):
            return sp.Popen([cli,*args],cwd=home,env=env|(extra or {}),stdin=sp.DEVNULL,
                            stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=os.name!="nt")
        proc=command(["bootstrap-admin","user","--username",user,"--password:env","RESTORE_ONCE","--no-prompt","--db=dev-file"],{"RESTORE_ONCE":password})
        check(proc.wait(timeout=240)==0);proc=None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        listen_port=port
        base="http://127.0.0.1:"+str(port)
        proc=command(["start-dev","--db=dev-file","--http-host=127.0.0.1","--http-port="+str(port),"--hostname="+base])
        direct=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        for _ in range(180):
            check(proc.poll() is None)
            try:
                with direct.open(base+"/realms/master/.well-known/openid-configuration",timeout=1) as r:
                    if r.status==200:break
            except (OSError,ValueError):pass
            time.sleep(1)
        else:raise TimeoutError()
        result=count_api(base,user,password,cutoff)
        if inject:inject()
        return result
    finally:
        try:
            if proc is not None:stop_child(proc)
            if listen_port is not None:
                for _ in range(40):
                    if os.name=="nt":
                        import psutil
                        listening=any(c.status==psutil.CONN_LISTEN and c.laddr.port==listen_port for c in psutil.net_connections("tcp"))
                    else:
                        listening=any(line.split()[3]=="0A" and int(line.split()[1].split(":")[-1],16)==listen_port
                                      for table in ("/proc/net/tcp","/proc/net/tcp6") if Path(table).exists()
                                      for line in Path(table).read_text().splitlines()[1:])
                    if not listening:break
                    time.sleep(.25)
                else:raise RuntimeError("clone listener remains")
        finally:
            shutil.rmtree(work)
            check(not work.exists())

@contextlib.contextmanager
def ram_space(job):
    import resource
    check(os.geteuid()==0 and os.readlink("/proc/self/ns/mnt")!=os.readlink("/proc/1/ns/mnt"))
    check(sp.check_output(["findmnt","-no","PROPAGATION","-T","/"]).strip()==b"private")
    check({row.split(":")[0].strip() for row in Path("/proc/net/dev").read_text().splitlines()[2:]}=={"lo"})
    check(len(Path("/proc/swaps").read_text().splitlines())==1)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=job/"plain";root.mkdir(mode=0o700)
    mounted=False
    try:
        sp.run(["mount","-t","tmpfs","-o","mode=0700,nodev,nosuid,size=2G","tmpfs",str(root)],check=True)
        mounted=True
        check(sp.check_output(["findmnt","-no","FSTYPE","--mountpoint",str(root)]).strip()==b"tmpfs")
        yield root
    finally:
        if mounted:sp.run(["umount",str(root)],check=True)
        check(not root.is_mount());root.rmdir();check(not root.exists())

def decrypt_to(path,cipher,gnupg_home,command="gpg"):
    with path.open("xb") as dest:
        sp.run([command,"--homedir",str(gnupg_home),"--batch","--pinentry-mode","ask","--decrypt",str(cipher)],stdout=dest,stderr=sp.DEVNULL,check=True,timeout=120)

    check(path.stat().st_size>0)

def restore_approval(path):
    c=json.loads(path.read_text(encoding="utf-8-sig"))
    for k in ("restore_from","restore_until","operator","cipher_medium","key_medium","recipient_subkey_fpr"):
        if not isinstance(c.get(k),str) or not c[k].strip():raise ValueError("restore approval incomplete")
    import re
    check(re.fullmatch("[0-9A-F]{40}",c["recipient_subkey_fpr"]) and c["cipher_medium"].strip().casefold()!=c["key_medium"].strip().casefold())
    now=dt.datetime.now(dt.timezone.utc)
    check(dt.datetime.fromisoformat(c["restore_from"])<=now<dt.datetime.fromisoformat(c["restore_until"]))
    return c

def key_mode(home,fpr):
    # Match only the approved key; inspect agent metadata, never private key bytes.
    listing=sp.run(["gpg","--homedir",str(home),"--batch","--with-colons","--with-keygrip","--list-secret-keys",fpr],
                   capture_output=True,text=True)
    current=None;grip=None
    for line in listing.stdout.splitlines():
        fields=line.split(":")
        if fields[0] in ("sec","ssb"):current=None
        if fields[0]=="fpr":current=fields[9]
        if fields[0]=="grp" and current==fpr:grip=fields[9]
    if not grip:
        pub=sp.run(["gpg","--homedir",str(home),"--batch","--with-colons","--list-keys",fpr],
                   capture_output=True,text=True)
        present=any(l.startswith("fpr:") and l.split(":")[9]==fpr for l in pub.stdout.splitlines())
        raise ValueError("PUBLIC_KEY_ONLY" if present else "SECRET_KEY_UNAVAILABLE")
    import re
    check(re.fullmatch("[0-9A-F]{40}",grip))
    info=sp.run(["gpg-connect-agent","--homedir",str(home),"KEYINFO "+grip,"/bye"],capture_output=True,text=True)
    for line in info.stdout.splitlines():
        p=line.split()
        if len(p)>=8 and p[:3]==["S","KEYINFO",grip]:
            if p[3]=="T":return "HARDWARE_PINENTRY"
            if p[3]=="D" and p[7]=="P":return "PASSPHRASE_PINENTRY"
            if p[3]=="D" and p[7]=="C":return "UNPROTECTED_SECRET"
    raise ValueError("KEY_PROTECTION_UNCONFIRMED")

def owned_agent(home):
    result=sp.run(["gpg-connect-agent","--homedir",str(home),"--no-autostart","GETINFO pid","/bye"],
                  capture_output=True,text=True)
    pid=next((line[2:] for line in result.stdout.splitlines() if line.startswith("D ")),None)
    if pid is None:
        return False
    check(pid.isdecimal() and Path("/proc",pid,"cgroup").read_text()==Path("/proc/self/cgroup").read_text())
    return True

def physical_disks(path):
    source=sp.check_output(["findmnt","-n","-o","MAJ:MIN","-T",str(path)],text=True).strip()
    device=Path("/dev/block")/source
    check(device.exists())
    rows=sp.check_output(["lsblk","-s","-n","-r","-o","TYPE,MAJ:MIN",str(device)],text=True).splitlines()
    disks={r.split()[1] for r in rows if r.split()[0]=="disk"}
    check(disks)
    return disks

def check_key_medium(key,backup):
    protected=physical_disks(key)
    check(protected.isdisjoint(physical_disks(Path("/"))|physical_disks(backup)))
    # A separate internal disk is still a local disk. Fail closed for unknown transport.
    for disk in protected:
        result=sp.check_output(["lsblk","--nodeps","--json","-o","RM,TRAN","/dev/block/"+disk],text=True)
        rows=json.loads(result)["blockdevices"]
        check(len(rows)==1 and (rows[0]["rm"] in (True,1,"1") or rows[0]["tran"]=="usb"))

def main():
    p=argparse.ArgumentParser()
    for n in ("backup","distribution","key-home","approval","job"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args()
    c=restore_approval(a.approval)
    from supervisor import ROOT
    import re
    check(a.job.parent==ROOT and re.fullmatch("job-[0-9a-f]{32}",a.job.name))
    unit="offline-"+a.job.name+".service"
    check(Path("/proc/self/cgroup").read_text().strip()=="0::/system.slice/"+unit)
    check(a.key_home.is_dir() and a.key_home.resolve()==a.key_home and not a.key_home.stat().st_mode & 0o077)
    # Use only a dedicated restore key home, never the account's shared agent.
    check(a.key_home!=Path.home()/".gnupg")
    os.environ["GPG_TTY"]=os.ttyname(sys.stdin.fileno())
    backup=a.backup.resolve(strict=True);cipher=backup/"data.tar.gpg"
    check(digest(cipher)==(backup/"cipher.sha256").read_text().split()[0])
    expected=(backup/"plain.sha256").read_text().split()[0]
    stop=dt.datetime.fromisoformat((backup/"stopped.utc").read_text().strip().replace("Z","+00:00"))
    check(stop.tzinfo and stop.timestamp()<time.time())
    def decrypt(path):decrypt_to(path,cipher,a.key_home)
    check_key_medium(a.key_home,backup)
    owned_agent(a.key_home)
    try:
        mode=key_mode(a.key_home,c["recipient_subkey_fpr"])
        print(mode,flush=True)
        if mode in ("PASSPHRASE_PINENTRY","HARDWARE_PINENTRY"):
            print("Enter the passphrase or PIN only in GnuPG pinentry.",flush=True)
        with ram_space(a.job) as root:
            result=collect(root,a.distribution.resolve(strict=True),decrypt,expected,int(stop.timestamp()*1000))
    except ValueError as exc:
        if str(exc) in ("PUBLIC_KEY_ONLY","SECRET_KEY_UNAVAILABLE","KEY_PROTECTION_UNCONFIRMED"):print(str(exc),file=sys.stderr)
        raise
    finally:
        if owned_agent(a.key_home):sp.run(["gpgconf","--homedir",str(a.key_home),"--kill","gpg-agent"],check=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    for name,(n,t,partial) in sorted(result.items()):
        print(name,n,dt.datetime.fromtimestamp(t/1000,dt.timezone.utc).isoformat() if t is not None else "unknown",
              "partial" if partial else "retained","actual_last_change_unknown")
    print("PLAINTEXT_REMOVAL_VERIFIED")
if __name__=="__main__":
    def interrupt(*args):
        for sig in (signal.SIGINT,signal.SIGTERM,getattr(signal,"SIGHUP",None)):
            if sig is not None:signal.signal(sig,signal.SIG_IGN)
        raise InterruptedError()
    for sig in (signal.SIGINT,signal.SIGTERM,getattr(signal,"SIGHUP",None)):
        if sig is not None:signal.signal(sig,interrupt)
    try:main()
    except Exception:
        print("RESTORE_INCOMPLETE: verify clone process, tmpfs unmount and media removal",file=sys.stderr)
        sys.exit(1)

