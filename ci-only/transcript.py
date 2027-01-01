"""Test branch only. The field blocks themselves, pasted into a real terminal, against a disposable server.
The terminal part follows tests/fixtures/shell_blocks.py of ci/claude/paste-check-11."""
import datetime as dt, fcntl, hashlib, json, os, pty, re, select, shutil, stat, struct, subprocess, sys, termios, time
from pathlib import Path
ROOT = Path.cwd()
TEST = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tests"))
import pg_pitr_archive as lab
HERE, FAR = Path("/srv/pitr-field"), Path(os.environ["PITR_OFFSITE"]) / "far"
VENV = "/opt/saintvision/venv/bin/python"
bad = []


B=json.loads((TEST / "blocks.json").read_bytes())
def fill(key,*args):
    values=iter(args)
    return re.sub(r"<[^<>\n]+>",lambda m:str(next(values)),B[key])
def check(name,ok):
    print(("ok " if ok else "FAIL ")+name,flush=True)
    assert ok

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


def sudo(*args):
    return subprocess.run(["sudo", *map(str, args)], check=True, capture_output=True, text=True).stdout



def exercise():
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    sha=lab.run("git","rev-parse","HEAD").stdout.strip()
    assert sha==os.environ["PRODUCT"]
    print("product",sha,flush=True)
    sudo("install","-d","-o",os.getuid(),"-g",os.getgid(),HERE,"/opt/saintvision","/opt/saintvision/venv/bin")
    seen,private=HERE/"seen",HERE/"private"
    for p in (seen,private):p.mkdir(mode=0o700)
    Path(VENV).symlink_to(sys.executable)
    repo=Path("/opt/saintvision/current")
    lab.run("git","clone","--quiet","--no-local",ROOT,repo)
    assert lab.run("git","rev-parse","HEAD",cwd=repo).stdout.strip()==sha
    place=lab.Place(HERE/"lab")
    key=place.base/"restore-pc/key"
    config=private/"config"
    live=Path("/etc/saintvision/pitr.json")
    remote=FAR/"wal"
    marker=remote/".sv-wal-offsite"
    host=os.environ["USER"]+"@127.0.0.1"
    def configure(path,install=False):
        settings=json.loads(place.path.read_bytes())
        settings.update(offsite=str(path),minFreeGiB=2)
        config.write_text(json.dumps(settings))
        if install:sudo("install","-m","0640","-g",os.getgid(),config,live)
    far,pc=Shell(B["0"]),Shell(B["0"],fill("1",repo,sha,private))
    def paste(label,shell,block,code,mark="",**kwargs):
        rc,out=shell.paste(block,**kwargs)
        print(label,"exit",rc,flush=True)
        if rc!=code or mark not in out:
            print("observations",[k for k in ("TIMEOUT","refused","problems","permission denied","No such file","not mounted","OFF_SITE_UNAVAILABLE","타이머","연결되지","SSH","FUSE","missingBetween","NO_BASE_BACKUP","does not exist","Traceback","not ready") if k in out],flush=True)
        check(label,rc==code and mark in out)
        return out
    def disconnect():
        sudo("systemctl","disable","--now","sv-pitr-offsite.service")
        lab.wait("disconnect",lambda:not seen.is_mount(),20)
        check("nothing under mount",not list(seen.iterdir()))
    paste("90a new",far,fill("90a",FAR),0,"FAR_WAL_OK")
    assert all(stat.S_IMODE(p.stat().st_mode)==0o700 for p in (FAR,remote))
    paste("90a duplicate",far,fill("90a",FAR),2,"새 폴더")
    connect=fill("90b",config,host,FAR,seen)
    configure(seen)
    paste("90b mount refused",pc,connect,2,"SEEN 아래")
    assert not live.exists()
    configure(seen/"wal")
    remote.rename(FAR/"reserve")
    paste("90b missing wal",pc,connect,2,"wal 폴더가 없습니다")
    disconnect()
    (FAR/"reserve").rename(remote)
    # Remove the real remote marker between offsite-init and the second SSH connection.
    import threading
    watcher=subprocess.Popen(["inotifywait","-m","-e","open","--format","%e","/usr/bin/ssh"],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    assert "Setting up" in watcher.stderr.readline()
    assert "established" in watcher.stderr.readline()
    def lose_marker():
        for event in watcher.stdout:
            if marker.is_file():
                marker.unlink()
                return
    thread=threading.Thread(target=lose_marker,daemon=True)
    thread.start()
    try:
        paste("90b remote marker missing",pc,connect,2,"표식이 복원 PC에 없습니다")
        assert not marker.exists()
    finally:
        watcher.terminate()
        watcher.wait(timeout=5)
        thread.join(5)
    disconnect()
    paste("90b retry",pc,connect,0,"OFFSITE_READY")
    check("real sshfs",lab.run("findmnt","-n","-o","FSTYPE","--target",seen).stdout.strip()=="fuse.sshfs" and marker.is_file())

    def init_refused(folder,archive,reason):
        settings=json.loads(config.read_bytes())
        settings.update(offsite=str(folder),archive=str(archive))
        sample=private/"invalid.json"
        sample.write_text(json.dumps(settings))
        r=lab.run(VENV,"-B",repo/"tools/pitr_archive.py","--config",sample,"offsite-init",ok=False)
        check("offsite-init "+reason,r.returncode==2 and json.loads(r.stdout)=={"refused":reason} and not (folder/lab.tool.OFFSITE_MARK).exists())
    init_refused(seen,place.base/"wal","the off-site folder is the connection point itself; use a folder below it")
    local=HERE/"system-disk"
    local.mkdir(mode=0o700)
    assert local.stat().st_dev==os.stat("/").st_dev!=place.offsite.stat().st_dev
    init_refused(local,place.offsite,"the off-site folder is on this PC's system disk; is it connected?")
    configure(seen/"wal")
    normal=lab.run(VENV,"-B",repo/"tools/pitr_archive.py","--config",config,"offsite-init")
    check("offsite-init nested wal",json.loads(normal.stdout)=={"marked":True} and marker.is_file())
    on=fill("92",lab.CONTAINER,"no")
    configure(seen,True)
    for name,block in (("92",on),("93",B["93"])):
        paste(name+" mount refused",pc,block,2,"연결 지점 자체")
    configure(seen/"wal",True)
    disconnect()
    paste("92 disconnected",pc,on,1,'"ready": false')
    assert not (seen/"wal").exists()
    paste("90b reconnect",pc,connect,0,"OFFSITE_READY")
    paste("92 store",pc,on,0,"ENABLE_DONE RESTART=no",answer=lab.CONTAINER)
    assert lab.tool.state(place.site.server())=="on-after-restart"
    place.compose("up","-d","--pull=never","--no-deps","--force-recreate","postgres")
    lab.answering()
    assert lab.tool.state(place.site.server())=="on"
    paste("93 timer",pc,B["93"],0,"ARCHIVING_OK",limit=430)
    sudo("systemctl","disable","--now","sv-pitr-collect.timer")
    sudo("systemctl","stop","sv-pitr-collect.service")
    place.base_backup("data")
    lab.run("scp","-q",place.bases/"data.tar.age",host+":"+str(FAR/"data.tar.age"))
    opened=FAR/"opened"
    opened.mkdir(mode=0o700)
    lab.run("bash","-c",'set -o pipefail; age -d -i "$1" "$2" | tar -xf - -C "$3"',"_",key,FAR/"data.tar.age",opened)
    assert (opened/"data/backup_label").is_file()
    lab.query("CREATE TABLE public.sample_point (n int)")
    lab.query("INSERT INTO public.sample_point VALUES(1)")
    time.sleep(.3)
    target=lab.query("SELECT clock_timestamp()")[0][0].isoformat()
    time.sleep(.3)
    lab.query("INSERT INTO public.sample_point VALUES(2)")
    hand=[VENV,"-B",repo/"tools/pitr_archive.py","--config",live]
    disconnect()
    r=lab.run(*hand,"verify","--switch",ok=False)
    s=lab.run(*hand,"status",ok=False)
    check("offline refused and no local fallback",r.returncode==2 and s.returncode==1 and "OFF_SITE_UNAVAILABLE" in s.stdout and not list(seen.iterdir()))
    paste("90b resume collection",pc,connect,0,"OFFSITE_READY")
    assert json.loads(lab.run(*hand,"verify","--switch").stdout)["verified"]
    disconnect()
    check("WAL only in subdirectory",any(remote.glob("*.gz.age")) and not any(FAR.glob("*.gz.age")))
    tool=TEST/"pitr_records.py"
    pin="4495150b49e4b5385cedaf93f536d2e87a19b80ccd01d0aa621d0d1cca27c673"
    assert hashlib.sha256(tool.read_bytes()).hexdigest()==pin
    missing=FAR/"empty"
    missing.mkdir()
    args=[repo,VENV,tool,pin,key]
    paste("98b missing",far,fill("98b",*args,missing,FAR/"scratch0",FAR/"none.json"),2)
    assert not (FAR/"scratch0").exists() and not (FAR/"none.json").exists()
    paste("98b copies",far,fill("98b",*args,FAR,FAR/"scratch",FAR/"copies.json"),0,"COPIES_OK")
    copies=json.loads((FAR/"copies.json").read_bytes())["wal"]
    originals={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (place.base/"wal").iterdir() if re.fullmatch("[0-9A-F]{24}",p.name)}
    check("hashes match",bool(originals) and copies==originals and not (FAR/"scratch").exists())
    def restore(folder,name):
        return fill("97",repo,VENV,key,folder,opened,FAR/name,place.image,target,name)
    paste("97 missing",far,restore(missing,"without-wal"),2)
    paste("97 recover",far,restore(FAR,"recovered-sample"),0,"RECOVERED_OK",limit=450)
    assert json.loads((FAR/"recovered-sample/recover.json").read_bytes())["recovered"]
    sql="SELECT n FROM public.sample_point ORDER BY n"
    check("point in time",lab.query(sql)==[(1,),(2,)] and lab.query(sql,dsn=lab.DSN.replace(":5432",":55433"))==[(1,)])
    print("verified segments",len(copies),flush=True)

    # Only after real recovery, age the disposable backup metadata as in the retention tests.
    paste("90b before prune",pc,connect,0,"OFFSITE_READY")
    archive=place.base/"wal"
    edge=next(b.start_segment for b in lab.tool.backups(place.site) if b.name=="data")
    history,=archive.glob(edge+".*.backup")
    for path in (place.bases/"data/backup_label",history):
        aged=dt.datetime.now(dt.timezone.utc)-dt.timedelta(days=9)
        path.write_text(re.sub(r"(?m)^(START|STOP) TIME: .*$",rf"\1 TIME: {aged:%Y-%m-%d %H:%M:%S} UTC",path.read_text()))
    plan=json.loads(lab.run(*hand,"prune").stdout)
    check("eligible real WAL",plan["keepFrom"]==edge and plan["deleteWal"]>0 and plan["deleteOffSite"]>0)
    old={p.name for p in remote.glob("*.gz.age")}
    pending=archive/lab.tool.PRUNING
    # Stop real sshfs just before the first actual remote unlink. No substituted filesystem or product calls.
    launcher="""
import os,sys,subprocess,runpy
from pathlib import Path
sys.argv=sys.argv[1:]
sys.path.insert(0,str(Path(sys.argv[0]).parent))
def interrupt(event,args):
    if event=="os.remove" and str(args[0]).endswith(".gz.age") and args[1]>=0:
        subprocess.run(["sudo","systemctl","stop","sv-pitr-offsite.service"],check=True)
sys.addaudithook(interrupt)
runpy.run_path(sys.argv[0],run_name="__main__")
"""
    loss=lab.run(VENV,"-B","-c",launcher,*hand[2:],"prune","--apply",ok=False)
    message="the off-site folder was lost while it was pruned; run prune again"
    check("prune interruption: "+message,loss.returncode==2 and json.loads(loss.stdout)=={"refused":message})
    check("prune pending without fallback",pending.is_file() and not seen.is_mount() and not list(seen.iterdir()) and old=={p.name for p in remote.glob("*.gz.age")})
    alarm=lab.run(*hand,"status",ok=False)
    codes={a["code"] for a in json.loads(alarm.stdout)["alarms"]}
    check("OFF_SITE_UNAVAILABLE and PRUNE_UNFINISHED",alarm.returncode==1 and {"OFF_SITE_UNAVAILABLE","PRUNE_UNFINISHED"}<=codes)
    paste("90b reconnect before retry",pc,connect,0,"OFFSITE_READY")
    paste("95 retry",pc,fill("95",lab.CONTAINER),0,"PRUNE_DONE",answer=lab.CONTAINER)
    after=json.loads(lab.run(*hand,"prune").stdout)
    alarm=lab.run(*hand,"status",ok=False)
    codes={a["code"] for a in json.loads(alarm.stdout)["alarms"]}
    check("prune finished",not pending.exists() and after["deleteWal"]==after["deleteOffSite"]==0 and not {"OFF_SITE_UNAVAILABLE","PRUNE_UNFINISHED"}&codes)
    check("only eligible files removed",{p.name for p in remote.glob("*.gz.age")}=={n for n in old if n[:24]>=edge} and (remote/(edge+".gz.age")).is_file() and (archive/edge).is_file())
    disconnect()

try:
    exercise()
except Exception as error:
    import traceback
    print("stopped",type(error).__name__,[f.lineno for f in traceback.extract_tb(error.__traceback__)],flush=True)
    sys.exit(1)
