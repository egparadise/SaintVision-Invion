import fcntl,hashlib,json,os,pty,re,select,shlex,struct,subprocess,sys,termios,time,traceback
from pathlib import Path
class Shell:
    def __init__(self, *setup):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null")
            for key in list(os.environ):
                if key.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG", "PITR")):
                    del os.environ[key]
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'")
        for text in setup:
            self.paste(text)

    def paste(self, text, answer=None, number=True, limit=240, when=None):
        """``when=(file, bytes)`` types the bytes once the file exists. Returns the shown exit code and the output after the paste."""
        self.n += 1
        mark, data = f"END{self.n}", ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        got, until, asked, sent = b"", time.time() + limit, answer is None, False
        while time.time() < until:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], .2)
            if w:
                data = data[os.write(self.fd, data[:512]):]
            if r:
                try:
                    got += os.read(self.fd, 65536)
                except OSError:
                    return None, "SHELL CLOSED"
            if when and when[0].exists():
                os.write(self.fd, when[1]); when = None
            if not data and not r and not when:
                if not asked:
                    q = re.search("번호 (\\d{4}): $".encode(), got)
                    if q:
                        data, asked = (answer + (" " + q[1].decode() if number else "") + "\r").encode(), True
                    elif re.search("\n종료 코드 \\d+".encode(), got):
                        asked = True
                elif not sent:
                    data, sent = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                shown = re.findall(r"^종료 코드 (\d+)", out, re.M)
                return int(shown[-1]) if shown else int(m[1]), out.split("\n)\n")[-1]
        return None, "TIMEOUT " + got[-800:].decode("utf-8", "replace")



B=json.loads(Path(__file__).with_name("blocks.json").read_bytes())
SHA="f9a24a40e87e59f8dab6994c157f0f6d15b88735"
TREE="7097d1d698d55d89a004793c1f4ba9d9e401b9c4"
REF="origin/release/f9a24a40"

def git(folder,*args):
    return subprocess.check_output(["git","-C",folder,*args],stderr=subprocess.PIPE,text=True).strip()

def verify(path):
    assert git(path,"rev-parse","HEAD")==SHA
    assert git(path,"rev-parse","HEAD^{tree}")==TREE
    assert git(path,"rev-parse","--is-shallow-repository")=="false"
    assert git(path,"remote","get-url","origin")=="https://github.com/egparadise/SaintVision-Invion.git"
    assert git(path,"rev-parse",REF)==SHA
    assert git(path,"branch","--show-current")==""
    assert not git(path,"status","--porcelain","--ignored","--untracked-files=all")
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",GIT_TERMINAL_PROMPT="0")
    for key in ("INV_READINESS_DSN","INV_PITR_DSN","PYTHONPATH"):
        env.pop(key,None)
    test="""
from tools import collect_s12_acceptance_evidence as s
import sys
sha,ref=sys.argv[1:]
p=s.collect_provenance_at_repo_root("transcript")
assert p["working_tree_clean_status"] and p["commit_sha"]==sha
assert ref in s.remote_reachability(sha)["refs"]
live=s.remote_reachability(sha,ref)
assert live["reachable"] and live["freshness"]=="fresh"
"""
    subprocess.run([sys.executable,"-B","-c",test,SHA,REF],cwd=path,capture_output=True,check=True,env=env,timeout=90)
    result=subprocess.run([sys.executable,"-B","tools/collect_s12_acceptance_evidence.py","--tenant","sample","--reachable-ref",REF],cwd=path,capture_output=True,env=env,timeout=90)
    assert result.returncode==2 and b"neither INV_READINESS_DSN nor INV_PITR_DSN is set" in result.stderr
    assert not git(path,"status","--porcelain","--ignored","--untracked-files=all")
    print("S12 repository checks passed; stopped before observation",flush=True)

def main():
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    print("block digest",hashlib.sha256(B["134"].encode()).hexdigest(),flush=True)
    base=Path(os.environ["RUNNER_TEMP"])/"source-checks"
    base.mkdir(mode=0o700)
    empty=base/"empty"
    empty.mkdir()
    other=base/"existing"
    subprocess.run(["git","init","-q",other],check=True)
    (other/"keep").write_bytes(b"keep")
    git(other,"add","keep")
    git(other,"-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","sample")
    previous=git(other,"rev-parse","HEAD")
    os.chdir(empty)
    shell=Shell(B["T0"])
    def try_block(label,path,expected,source=B["134"],message=""):
        body=source.replace("<아직 없는 새 폴더의 절대 경로>",str(path))
        rc,out=shell.paste(body,limit=420)
        print(label,"exit",rc,flush=True)
        assert rc==expected and f"종료 코드 {expected}" in out and message in out
        assert ("승인 커밋 확인: " in out)==(rc==0)
        alive,reported=shell.paste("printf 'CONTINUE-%s\\n' \"$$\"")
        assert alive==0 and f"CONTINUE-{shell.pid}" in reported
        print(label,"same shell alive",flush=True)
    a=base/"first"
    try_block("empty working directory",a,0)
    verify(a)
    try_block("repeat same target",a,2,message="아직 없는 폴더")
    try_block("already empty target",empty,2,message="아직 없는 폴더")
    assert not list(empty.iterdir())
    try_block("existing repository target",other,2,message="아직 없는 폴더")
    assert shell.paste("cd -- "+shlex.quote(str(other)))[0]==0
    b=base/"second"
    try_block("existing repository working directory",b,0)
    verify(b)
    assert git(other,"rev-parse","HEAD")==previous and not git(other,"status","--porcelain","--ignored")
    assert (other/"keep").read_bytes()==b"keep"
    ancestor=git(a,"rev-parse","HEAD^^")
    assert git(a,"rev-parse",ancestor+"^{tree}")!=TREE
    try_block("different existing commit",base/"previous",2,B["134"].replace(SHA,ancestor),message="승인 커밋이 아니거나")
    try_block("mismatched tree",base/"wrong-tree",2,B["134"].replace(TREE,"1"*40),message="승인 커밋이 아니거나")
    assert git(base/"wrong-tree","rev-parse","HEAD")==SHA
    try_block("missing commit",base/"missing",128,B["134"].replace(SHA,"2"*40))
    assert shell.paste("unset no_proxy NO_PROXY; export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.proxy GIT_CONFIG_VALUE_0=http://127.0.0.1:1")[0]==0
    try_block("unavailable network",base/"offline",128,message="Failed to connect")
    assert shell.paste("unset GIT_CONFIG_COUNT GIT_CONFIG_KEY_0 GIT_CONFIG_VALUE_0")[0]==0
    assert git(a,"rev-parse","HEAD")==SHA and git(b,"rev-parse","HEAD")==SHA
    parent=git(a,"rev-parse","HEAD^")
    assert parent!=SHA and git(a,"rev-parse",parent+"^{tree}")==TREE
    altered=base/"same-tree"
    try_block("modified SHA same tree accepted",altered,0,B["134"].replace(SHA,parent),message="승인 커밋 확인: "+parent)
    assert git(altered,"rev-parse","HEAD")==parent
    private=base/"private"
    private.mkdir(mode=0o700)
    for folder,code in ((a,0),(altered,2)):
        t1=B["T1"].replace("<후보 저장소 폴더>",str(folder)).replace("<비공개 작업 폴더>",str(private))
        rc,out=shell.paste(t1)
        assert rc==0 and "APPROVED_SHA="+SHA in out and "중단:" not in out
        rc,out=shell.paste('( tooldir "${REPO:?}" )')
        print("tooldir",code,rc,flush=True)
        assert rc==code and ("중단:" in out)==(code!=0)
    assert shell.paste("true")[0]==0
    print("source transcript complete",SHA,TREE,flush=True)

try:
    main()
except Exception as error:
    print("stopped",type(error).__name__,[x.lineno for x in traceback.extract_tb(error.__traceback__)],flush=True)
    sys.exit(1)
