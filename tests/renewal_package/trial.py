"""NB-250 as its own text, pasted into a real terminal. Disposable machine only; the package is built by the product's own tool."""
import hashlib,io,json,os,pathlib,re,shlex,shutil,signal,subprocess as sp,sys,tarfile,time
import pexpect
HERE=pathlib.Path(__file__).resolve().parent
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_REF"]=="refs/heads/ci/claude/renewal-package" and os.geteuid()==0
T0,RAW=(HERE/"T0.txt").read_text("utf8"),(HERE/"NB-250.sh").read_text("utf8")
R=pathlib.Path("/opt/saintvision"); N=R/"normal"; W=pathlib.Path("/root/in"); W.mkdir(mode=0o700)
sha=lambda b:hashlib.sha256(b).hexdigest()
def text(tar,pin):
    s=RAW.replace("'<옮겨 온 정기 갱신 묶음 tar의 절대 경로>'",shlex.quote(str(tar))).replace("{{C19_RENEWAL_BUNDLE_SHA256}}",pin)
    assert "<옮" not in s and "{{" not in s
    return s
def paste(tar,pin):
    c=pexpect.spawn("/bin/bash",["--noprofile","--norc","-i"],encoding="utf8",timeout=60,echo=False,env=dict(os.environ,PS1="",PS2="",HISTFILE="/dev/null",LC_ALL="C.UTF-8"))
    c.sendline("bind 'set enable-bracketed-paste off' 2>/dev/null; echo REA''DY"); c.expect("READY")
    for line in (T0+"\n"+text(tar,pin)).split("\n"):c.sendline(line)
    c.sendline("echo AF''TER"); c.expect("AFTER"); out=c.before; c.close(force=True)
    return out.replace("\r","")
def tree():
    return sorted((str(p.relative_to(R)),oct(p.lstat().st_mode),p.lstat().st_uid,sha(p.read_bytes()) if p.is_file() else "") for p in N.rglob("*")) if N.exists() else None
def left():return [p.name for p in R.iterdir() if p.name.startswith(".normal.")]
def no(name,tar,pin,word):
    before,had=tree(),sorted(left()); out=paste(tar,pin)
    assert word in out and "RENEWAL_PACKAGE_READY" not in out and "종료 코드 0" not in out,out[-600:]
    assert tree()==before and sorted(left())==had,name
    print("RESULT refused",name,flush=True)
def packed(name,change):
    files=dict(GOOD); extra=[]
    change(files,extra); p=W/name
    with tarfile.open(p,"w",format=tarfile.USTAR_FORMAT) as t:
        for n,b in files.items():
            i=tarfile.TarInfo(n); i.size=len(b); t.addfile(i,io.BytesIO(b))
        for i in extra:t.addfile(i)
    return p,sha(p.read_bytes())
good=pathlib.Path(sys.argv[1]); pin=sha(good.read_bytes())
with tarfile.open(good) as t:GOOD={m.name:t.extractfile(m).read() for m in t}
for p in ("/","/opt"):assert os.stat(p).st_uid==0
sp.run(["setfacl","-b","-k","/opt"]); os.chmod("/opt",0o755); R.mkdir(mode=0o755,exist_ok=True); os.chmod(R,0o755)
no("before NB-194",good,pin,"NB-194를 먼저")
(R/"tools").mkdir(); (R/"deploy/lan").mkdir(parents=True)
no("another hash",good,"0"*64,"승인된 묶음과 다릅니다")
no("slot not filled",good,"none","해시가 없습니다")
R.chmod(0o775); no("folder others can write",good,pin,"root만 바꿀 수 있는 폴더가 아닙니다"); R.chmod(0o755)
def link(f,e):i=tarfile.TarInfo("tools/x"); i.type=tarfile.SYMTYPE; i.linkname="/etc/passwd"; e.append(i)
no("link inside",*packed("link.tar",link),"놓을 수 없는 항목")
no("way out",*packed("up.tar",lambda f,e:f.update({"../out":b"x"})),"놓을 수 없는 항목"); assert not (R/"out").exists()
no("file not listed",*packed("more.tar",lambda f,e:f.update({"tools/more.py":b"x"})),"목록과 파일이 다릅니다")
no("file changed",*packed("changed.tar",lambda f,e:f.update({"tools/lan_pilot.py":b"x"})),"목록과 파일이 다릅니다")
# Killed at many points, the block and everything it started: there is either nothing or the whole package, and the same text finishes it.
script=(W/"run.sh"); script.write_text(T0+"\n"+text(good,pin)+"\n"); seen=[0,0]
def go(wait=None):
    p=sp.Popen(["bash",str(script)],stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL,start_new_session=True); at=time.monotonic()
    if wait is None:assert p.wait(60)==0
    else:
        time.sleep(wait)
        try:os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        p.wait(60)
    return time.monotonic()-at
full=go(); shutil.rmtree(N); assert not left()
for i in range(60):
    go(full*(i+1)/56); whole=N.exists(); seen[whole]+=1
    if whole:assert {str(p.relative_to(N)):p.read_bytes() for p in N.rglob("*") if p.is_file()}==GOOD; shutil.rmtree(N)
parts=left(); assert all(seen) and any((R/n/"normal").exists() for n in parts),(seen,len(parts),full)
print("RESULT killed: nothing",seen[0],"whole",seen[1],"work folders left",len(parts),"full",round(full,2),"s",flush=True)
start=time.monotonic(); out=paste(good,pin)
assert "RENEWAL_PACKAGE_PLACED %d"%len(GOOD) in out and "RENEWAL_PACKAGE_READY "+pin in out and "종료 코드 0" in out,out[-600:]
assert left()==parts or sorted(left())==sorted(parts)          # only its own work folder is removed
print("RESULT placed",len(GOOD),"files",round(time.monotonic()-start,1),"s",flush=True)
was=tree(); out=paste(good,pin); assert "RENEWAL_PACKAGE_SAME" in out and "RENEWAL_PACKAGE_READY" in out and tree()==was
print("RESULT again: same, nothing changed",flush=True)
(N/"tools/more.py").write_text("x"); no("already another content",good,pin,"다른 내용이나 권한"); (N/"tools/more.py").unlink()
(N/"tools/lan_pilot.py").chmod(0o664); no("already another mode",good,pin,"다른 내용이나 권한"); (N/"tools/lan_pilot.py").chmod(0o644)
# The readers' own checks.
TREE=sys.argv[2]; sys.path[:0]=[TREE+"/tools",TREE+"/deploy/lan"]; from node_bootstrap_issuance import secure; from build_normal_renewal_pilot import RESULT
for n in GOOD:secure(N/n)
assert sha((N/"tools/lan_pilot.py").read_bytes())==RESULT
bad=[]
for n in ("tools/node_fleet_preflight.py","deploy/lan/worker_leaf_rotation.py","deploy/lan/node_first_release_cli.py","tools/node_offline_renewal.py"):
    path=":".join((str(N/"tools"),str(N/"deploy/lan"),TREE+"/services/control-plane/src",TREE))
    done=sp.run([sys.executable,"-B",str(N/n),"--help"],capture_output=True,text=True,env={"PATH":"/usr/bin:/bin","PYTHONPATH":path},cwd="/")
    if done.returncode or "usage:" not in done.stdout:bad.append((n,done.returncode,done.stderr[-400:]))
assert not bad,bad
assert tree()==was
print("RESULT readers accept it; NB250_DONE",flush=True)
