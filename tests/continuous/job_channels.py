"""Private disposable channels. All ordinary users must already exist."""
from contextlib import contextmanager
from pathlib import PurePosixPath as P
import os,re,subprocess,time,shlex
from continuity import require

def hosted():
    require(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
            os.environ.get("GITHUB_ACTIONS")=="true" and
            os.environ.get("GITHUB_REF")=="refs/heads/ci/codex/new-inputs-s04" and
            os.geteuid()==0,"hosted runner only")

def allowed(c,a,x,b,y):
    x,y=P(x),P(y)
    require(all(p.is_absolute() and ".." not in p.parts and str(p).startswith("/") and
                not str(p).startswith("//") and not re.search(r"[\r\n\0]",str(p)) for p in (x,y)) and
            (x.name==y.name or (a,b)==("pc4-user","pc3-user")),"transfer paths")
    n=x.name
    if n=="identity.age":
        dest=P("/root/recovery-input/identity.age")
        return (a,b,x,y) in (("pc4","pc3",P("/etc/saintvision/pc4-recovery/identity.age"),dest),("pc3","pc2",dest,dest))
    if (a,b) in (("pc3-user","pc4-user"),("pc4-user","pc3-user"),("pc3","pc4-user")):
        first=P("/home",c["users"]["pc3"],"sv-pc4-copy")
        second=P("/home",c["users"]["pc4"],"saintvision-share")
        def work(p):return p.parent==second and re.fullmatch(r"pc4-check\.[A-Za-z0-9]{8}",p.name)
        if a=="pc3-user":
            return n in ("manifest.json","snapshot.dump") and x.parent.parent==first and re.fullmatch("S4-[a-f0-9]{16}",x.parent.name) and y.parent.name=="copy" and work(y.parent.parent)
        if a=="pc4-user":
            return work(x.parent) and n=="pc4-restore.json" and y.parent==first and re.fullmatch(r"S4-[a-f0-9]{16}\.pc4-restore\.json",y.name)
        if x.parent==P("/root/continuous/approved-restore"):return n in ("verify.tar","pc4_restore.py") and work(y.parent)

    if (a,b)==("ubuntu24","pc3"):
        return x==y==P("/root/pg-client-proof/postgresql-client-16.deb")
    if (a,b)==("pc3","pc4"):
        if n=="release.tar.age":
            return (x.parent,y.parent) in c.get("release_transfers",set()) and x.parent.parent==P(c["middle"]["dirs"]["pc3"]) and bool(re.fullmatch(r"release\.[A-Za-z0-9]{8}",x.parent.name))
        if n=="space.json":
            return x==P("/root/continuous/space.json") and y==P("/root/continuous/move/pc4/space.json")
        return n in ("manifest.json","snapshot.dump") and x.parent==P("/root/continuous/move/old/bundle") and y.parent==P("/root/continuous/move/pc4/bundle")
    f=c["middle"]
    if (a,b)==("pc3","pc4-user"):
        return n in ("verify.tar","pc4_restore.py") and x.parent==P(f["export"]) and bool(
            re.fullmatch(r"/home/"+re.escape(c["users"]["pc4"])+r"/saintvision-share/pc4-check\.[a-zA-Z0-9]{8}",str(y.parent)))
    if (a,b)==("pc2","pc5"):
        return x.parent==P(f["ex2"]) and y.parent==P(f["ex5"]) and bool(re.fullmatch("[a-f0-9]{64}[.]json",n))
    if (a,b)==("pc5","pc2"):
        return x.parent==P(f["ex5"]) and y.parent==P(f["ex2"]) and bool(re.fullmatch("[a-f0-9]{64}[.]ack",n))
    if (a,b)==("pc3","pc3"):
        return x==P("/etc/saintvision/handover/closure/closure.json") and y==P(c["trust"])/"issuance/bootstrap"/c["tenant"]/"closure.json"
    if (a,b)==("pc3","pc5") and n=="auth-config.js":
        return x.parent==P(f["auth_out"])/"public" and y.parent==P(f["screen"])
    if (a,b)==("pc3","pc5") and n=="enable.json":
        return x.parent==P(c["private"]) and y.parent==P(f["dirs"]["pc5"])
    return (a,b)==("pc5","pc3") and n=="enable.sig" and x.parent==P(f["dirs"]["pc5"]) and y.parent==P(c["private"])

# Each component is opened relative to its pinned parent. The receiver publishes
# only a complete, matching stream with an exclusive link on the same filesystem.
TRANSFER = """import os,sys,stat,hashlib,secrets
from pathlib import PurePosixPath
op,path,pin=sys.argv[1:]
p=PurePosixPath(path)
def check(ok):
    if not ok:raise ValueError('transfer refused')
check(p.is_absolute() and '..' not in p.parts)
d=os.open('/',os.O_DIRECTORY)
for part in p.parts[1:-1]:
    fd=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=d)
    os.close(d)
    d=fd
if op=='read':
    with os.fdopen(os.open(p.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=d),'rb') as f:
        st=os.fstat(f.fileno())
        check(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size>0)
        while chunk:=f.read(1048576):
            sys.stdout.buffer.write(chunk)
else:
    check(op=='write')
    tmp='.copy-'+secrets.token_hex(16)
    fd=os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o600,dir_fd=d)
    try:
        h=hashlib.sha256()
        with os.fdopen(fd,'wb') as f:
            while chunk:=sys.stdin.buffer.read(1048576):
                h.update(chunk)
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
            check(f.tell()>0 and h.hexdigest()==pin)
        os.link(tmp,p.name,src_dir_fd=d,dst_dir_fd=d,follow_symlinks=False)
    finally:
        os.unlink(tmp,dir_fd=d)
    os.fsync(d)
"""

def frame(script):
    return ("(\n"+script.rstrip("\n")+"\n); exit $?\n").encode()

def attach(ctx,containers):
    hosted()
    require(set(containers) in ({"pc1","pc2","pc4","pc5"},{"pc1","pc2","pc4","pc5","ubuntu24"}) and
            len(set(containers.values()))==len(containers) and
            all(re.fullmatch("[a-f0-9]{64}",v) for v in containers.values()),"job-local roles")
    ids=dict(containers)
    users=dict(ctx.get("users",{}))
    def command(pc,script,tty=False):
        hosted()
        require(isinstance(script,str) and script and "\0" not in script,"invalid script")
        runner=pc=="pc3-runner"
        base="pc3" if runner else pc.removesuffix("-user")
        require(base in ids or base=="pc3","unknown role")
        args=[] if base=="pc3" else ["docker","exec","-it" if tty else "-i",ids[base]]
        if pc=="ubuntu24" and script==ctx.get("preparation",{}).get(("238a",1)):
            from preparation import DEB
            args[-1:-1]=["--workdir",str(DEB.parent)]
        normal=pc!=base
        if normal:
            name="runner" if runner else users.get(base,"")
            require(runner or base!="pc3" or name!="runner","runner reserved")
            if runner:
                args+=["/usr/bin/env","-i","PATH=/usr/local/bin:/usr/bin:/bin",
                       *[k+"="+os.environ[k] for k in ("GITHUB_ACTIONS","RUNNER_ENVIRONMENT","GITHUB_REF")]]
            require(base in ("pc1","pc3","pc4") and re.fullmatch("[a-z_][a-z0-9_-]{0,30}",name) and name!="root","user")
            args+=["/usr/sbin/runuser","-u",name,"--"]
        init="set +x\n"
        if normal:
            init+='test "$(id -u)" != 0 && cd "$HOME" || exit 2\n'
        if runner:
            init+='test "$(id -un)" = runner || exit 2\n'
        if pc=="pc4-user":
            init+='id -nG | tr " " "\\n" | grep -Fxq docker || exit 2\n'
        if tty:
            init+="stty -echo || exit 2\nexport TERM=dumb COMPOSE_PROGRESS=plain COMPOSE_ANSI=never PS1='' PS2='' HISTFILE=/dev/null LC_ALL=C.UTF-8\nprintf 'TTY_ACTIVE\\n'\nexec /bin/bash --noprofile --norc --noediting -i"
        return args+["/bin/bash","--noprofile","--norc","-c",init+("" if tty else script)]
    def channel(pc):
        def call(script,stdin):
            try:
                p=subprocess.run(command(pc,script),input=stdin,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                 encoding="utf8",timeout=1200,check=False)
                return p.returncode,p.stdout
            except Exception:
                raise RuntimeError("channel stopped") from None
        return call
    @contextmanager
    def spawn(pc,script):
        import pexpect
        require(all(len(l.encode())<4095 for l in script.split("\n")) and not re.search(r"[\x00-\x08\x0b-\x1f]",script),"unsafe paste")
        argv=command(pc,script,True)
        child=None
        try:
            child=pexpect.spawn(argv[0],argv[1:],encoding="utf8",echo=False,timeout=1200)
            child.expect_exact("TTY_ACTIVE",timeout=30)
            child.sendline("set +o history; printf 'CHANNEL_%s\\n' READY")
            child.expect_exact("CHANNEL_READY",timeout=30)
            # Parse the entire compound command before any /dev/tty prompts.
            data=frame(script)
            while data:
                n=os.write(child.child_fd,data[:2048])
                require(n>0,"paste stopped")
                data=data[n:]
            yield child
        except Exception:
            raise RuntimeError("interactive step stopped") from None
        finally:
            if child is not None and not child.closed:
                try:child.close(force=True)
                except Exception:raise RuntimeError("terminal cleanup failed") from None
    def prompt(pc,script,steps=()):
        import pexpect
        with spawn(pc,script) as child:
            chunks=[]
            end=time.monotonic()+1200
            for marker,value in steps:
                if isinstance(marker,re.Pattern):
                    child.expect(marker,timeout=max(0,min(120,end-time.monotonic())))
                else:
                    require(marker,"empty prompt")
                    child.expect_exact(marker,timeout=max(0,min(120,end-time.monotonic())))
                chunks.extend([child.before,child.after])
                if callable(value):value=value(child.match)
                require(isinstance(value,str) and not re.search(r"[\r\n\x00]",value),"interactive input")
                child.sendline(value)
            child.expect(pexpect.EOF,timeout=max(0,end-time.monotonic()))
            chunks.append(child.before)
            child.close()
            require(child.exitstatus is not None,"terminal status")
            return child.exitstatus,"".join(chunks).replace("\r\n","\n")
    def copy(a,x,b,y,digest):
        require(re.fullmatch("[0-9a-f]{64}",digest) and allowed(ctx,a,x,b,y),"unapproved transfer")
        def pipe(pc,op,path):
            return command(pc,shlex.join(["/usr/bin/python3","-I","-B","-c",TRANSFER,op,str(path),digest]))
        src=None
        try:
            src=subprocess.Popen(pipe(a,"read",x),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            result=subprocess.run(pipe(b,"write",y),stdin=src.stdout,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=1200)
            src.stdout.close()
            require(src.wait(timeout=10)==result.returncode==0,"transfer")
        except Exception:
            raise RuntimeError("file transfer stopped") from None
        finally:
            if src is not None:
                src.stdout.close()
                if src.poll() is None:
                    src.kill()
                    src.wait()
        return digest
    channels={p:channel(p) for p in (*ids,"pc3","pc3-runner","pc1-user","pc3-user","pc4-user")}
    ctx.update(channels=channels,run=channels["pc3"],prompt=prompt,paste=prompt,spawn=spawn,copy=copy,
               user_prompt=lambda pc,script,steps=():prompt(pc+"-user",script,steps))
    return ctx
