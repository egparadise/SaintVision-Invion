"""Disposable interactive Bash, adapted from shell_blocks.Shell at 5a6099dd."""
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import shlex
import signal
import struct
import subprocess
import sys
import termios
import threading
import time

class Shell:
    def __init__(self, *setup):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null", HOME="/root")
            for k in list(os.environ):
                if k.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG")): del os.environ[k]
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'; umask 022")
        for s in setup: self.paste(s)

    def paste(self, text, answer=None, limit=100, raw=False, early=""):
        """The number shown by the question is added to the answer unless raw; early is typed while the block already runs, a second before the question.
        Returns (code printed by the block or by the shell, output after the pasted text)."""
        self.n += 1; mark = f"END{self.n}"
        if early: text, n = re.subn(r"(?m)^((?:PGSERVICE=\S+ )?sure ')", r"sleep 1; \1", text); assert n == 1
        data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        tail = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode()
        answers = [answer] if isinstance(answer, str) else list(answer or []); pos = 0
        got, end, state = b"", time.time() + limit, "answer" if answers else "mark"
        if early: after, state = state, "early"
        while time.time() < end:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], 0.2)
            if w: data = data[os.write(self.fd, data[:512]):]
            if r:
                try: got += os.read(self.fd, 65536)
                except OSError: return None, "SHELL CLOSED"
            if not data and not r:
                if state == "early":
                    if b"\x1b[?2004l" in got: data, state = early.encode(), after  # the shell stopped reading; the block runs
                elif state == "answer":
                    q = re.search(r"번호 (\d{4}): $".encode(), got[pos:])
                    if q:
                        self.code = q[1].decode() if q[1] else None
                        data, pos = (answers.pop(0) + (f" {self.code}" if q[1] and not raw else "") + "\r").encode(), len(got); state = "answer" if answers else "mark"
                    elif re.search(r"\n종료 코드 \d+".encode(), got): state = "mark"
                elif state == "mark": data, state = tail, "done"
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                e = re.findall(r"종료 코드 (\d+)", out)
                return int(e[-1]) if e else int(m[1]), out.split("\n)\n")[-1] if "\n)\n" in out else out
        return None, "TIMEOUT " + got[-400:].decode("utf-8", "replace")



# The wrapper passes plans and signatures to the real driver. Only external
# observations and HTTP responses are replaced with disposable in-process doubles.
WRAPPER = r'''
import os,sys,signal,json,time
from pathlib import Path
root=Path.cwd()
sys.path[:0]=[str(root),str(root/"tests"),str(root/"services/control-plane/src"),str(root/"src")]
from tools import placement_load as p
from test_placement_load import Fixture
folder=Path(__file__).parent
mode=(folder/"mode").read_text()
assert os.environ.get("INV_PLACEMENT_READ_DSN") and not any(
    os.environ["INV_PLACEMENT_READ_DSN"] in arg for arg in sys.argv)
import psycopg
original_execute=psycopg.Connection.execute
def audit(conn, query, *args, **kwargs):
    if query in ("BEGIN READ ONLY","SELECT 1","ROLLBACK"):
        with (folder/"sql").open("a") as file:
            print(query,file=file)
        if query=="SELECT 1" and mode=="read-error":
            raise RuntimeError("synthetic read interruption")
    return original_execute(conn,query,*args,**kwargs)
psycopg.Connection.execute=audit
f=Fixture()
f.backup={"completedAt":"synthetic","ageSeconds":1}
f.preflight=lambda: ("b"*40,{"api":"a"*64})
p.FieldProbe=lambda *_:f
for key in ("resource_usage","prepare_model_run","run","cancel"):
    setattr(p.ApprovedHttpAdapter,key,getattr(f,key))
if "-m" not in sys.argv:
    sys.argv=sys.argv[sys.argv.index("-"):]
    exec(compile(sys.stdin.read(),"<block>","exec"))
    sys.exit()
args=sys.argv[sys.argv.index("-m")+2:]
if "--execute" not in args:
    sys.exit(p.plan.main(args))
journal=Path(args[args.index("--journal")+1])
output=Path(args[args.index("--output")+1])
if "--recover-only" in args:
    if mode=="unclean":
        sys.exit(1)
    (journal/"active").unlink(missing_ok=True)
    output.write_text(json.dumps(dict(status="UNMEASURED",reason="RECOVERY_ONLY",residue=[])))
    sys.exit(3)
if mode in ("interrupt","hangup","unclean","failed"):
    journal.mkdir(mode=0o700)
    (journal/"active").touch()
    if mode in ("interrupt","hangup"):
        time.sleep(20)
    sys.exit(1)
if mode=="partial":
    output.write_text(json.dumps({"status":"UNMEASURED"}))
    sys.exit(3)
sys.exit(p.plan.main(args))
'''


def run():
    import base64
    import tempfile
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    repo = Path.cwd()
    sys.path[:0] = [str(repo), str(repo/"tests"), str(repo/"services/control-plane/src"), str(repo/"src")]
    from test_placement_load import setup
    from tools import run_five_node_release_load as driver
    from tools import five_node_http_adapter as http

    blocks = json.loads(Path(__file__).with_name("reservation_blocks.json").read_text())
    sha = subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    scratch = tempfile.TemporaryDirectory(dir=repo.parent)
    private = Path(scratch.name)
    folder = private/"reservation"
    folder.mkdir(mode=0o700)
    binary = private/"python"
    binary.write_text("#!"+sys.executable+" -B\n"+WRAPPER)
    binary.chmod(0o700)
    secret = os.urandom(32).hex()
    m = setup()
    m.update(sourceSha=sha, waves=3,rungs=[20,35,50])
    m["placement"]["origin"]="https://trial.invalid"
    key = Ed25519PrivateKey.generate()
    common = dict(approvedBy="fixture", sourceSha=sha, approvedAt="2020-01-01T00:00:00Z",
                  expiresAt="2099-01-01T00:00:00Z")

    def sign(name, schema, payload):
        sig = base64.b64encode(key.sign(driver._canonical(payload))).decode()
        (folder/name).write_text(json.dumps(dict(schemaVersion=schema,payload=payload,signature=sig)))

    sign("approval.json", driver.APPROVAL_SCHEMA, dict(common, runId=m["runId"], windows=m["windows"],
         manifestSha256=driver._digest(m),requestBudget=driver._request_budget(m),
         deviceIds=[d["deviceId"] for d in m["devices"]]))
    sign("http-approval.json", http.APPROVAL_SCHEMA,dict(common,tenantId="tenant",projectId="project",
         allowedBaseUrls=[m["placement"]["origin"]],dataClass="synthetic"))
    (folder/"approval.pub").write_bytes(key.public_key().public_bytes_raw())
    (folder/"manifest.json").write_text(json.dumps(m))
    for name in ("read.dsn","release.dsn","inventory.json","token.json","pc5.json","health.json","release.json"):
        (folder/name).write_text(secret)
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    admin = os.environ.pop("INV_TEST_ADMIN_DSN")
    password = os.urandom(24).hex()
    with psycopg.connect(admin) as conn:
        conn.execute(sql.SQL("CREATE ROLE load_reader LOGIN PASSWORD {}").format(sql.Literal(password)))
        conn.execute("ALTER ROLE load_reader SET default_transaction_read_only=on")
    dsn = make_conninfo(admin, user="load_reader", password=password)
    (folder/"read.dsn").write_text(dsn)
    receipt = dict(modelId="m", version="v", manifestHash="b"*64, sourceRunId="run_"+"A"*26,
                   nodeIds=["node1","node2","node3","node4"], verified=True)
    (folder/"registration.json").write_text(json.dumps(receipt))
    (folder/"registration.key").write_text("trial-key")
    (folder/"model.token").write_text(secret)
    docker = private/"docker"
    docker.write_text("#!"+sys.executable+" -B\n"+r"""
import sys,os,json
from pathlib import Path
root=Path(__file__).parent
assert sys.argv[1:]==["exec","-i","saintvision-control-plane","python","/app/tools/register_model_replicas.py",
                      "--config","/run/saintvision/api.json","--project","project","--model","m",
                      "--version","v","--key","trial-key","--check"]
assert sys.stdin.read()==(root/"reservation/model.token").read_text()+"\n"
assert not any(k in os.environ for k in ("INV_MODEL_TOKEN","INV_PLACEMENT_READ_DSN","INV_RELEASE_INSPECTION_DSN"))
result=json.loads((root/"reservation/registration.json").read_text())
mode=(root/"mode").read_text()
if mode=="missing": result["nodeIds"].pop()
if mode=="hash": result["manifestHash"]="a"*64
if mode=="unverified": result["verified"]=False
if mode=="check-error": sys.exit(1)
print(json.dumps(result))
""")
    docker.chmod(0o700)
    for item in folder.iterdir():
        item.chmod(0o600)
    t1 = blocks["T1"].replace("<후보 저장소 폴더>",str(repo)).replace("<비공개 작업 폴더>",str(private))
    t1 = t1.replace("<최종 승인 SHA 40자>",sha).replace("/opt/saintvision/venv/bin/python",str(binary))
    mode = private/"mode"
    mode.write_text("normal")

    def paste(sh, name, expected, answer=None, text=None):
        code, output = sh.paste(text or blocks[name],answer=answer,limit=55)
        assert secret not in output and password not in output and dsn not in output
        assert code == expected, (name,code,expected,output[-250:])
        print("checked",name,expected,flush=True)
        return output

    def init():
        sh=Shell(blocks["T0"],t1, f'export PATH="{private}:$PATH"')
        paste(sh,"111",0)
        return sh

    # PowerShell runs inside the interactive Linux terminal. Substitute only
    # Windows memory sampling and stop after one real atomic file replacement.
    monitor = private/"monitor.py"
    monitor.write_text("""import runpy
scope = runpy.run_path("tools/pc5_load_memory.py")
scope["main"].__globals__["sample"] = lambda: 511
scope["time"].sleep = lambda _: exit(0)
scope["main"]()
""")
    ps = "pwsh -NoLogo -NoProfile -NonInteractive -Command "
    terminal = Shell()
    paste(terminal, "110", 2, text=ps + shlex.quote(blocks["110"]))
    values = iter([sys.executable, str(monitor), m["runId"], str(private/"pc5.json"), "5"])
    command = re.sub(r"'<[^'>*]+>'", lambda _: "'" + next(values) + "'", blocks["110"])
    paste(terminal, "110", 0, text=ps + shlex.quote(command))
    # Simulate the documented private transfer from PC5 to PC3.
    sample = private/"pc5.json"
    sample.chmod(0o600)
    sample.replace(folder/"pc5.json")
    reading = json.loads((folder/"pc5.json").read_text())
    assert reading["runId"] == m["runId"] and reading["pc5MemoryFreeMiB"] == 511
    assert reading["pc5MemoryBelow512Seconds"] == 0
    os.close(terminal.fd)

    sh=init()
    output=paste(sh,"112",0)
    assert "DB 읽기 왕복 중앙값" in output and "참고용입니다" in output
    assert (private/"sql").read_text().splitlines()==["BEGIN READ ONLY"]+["SELECT 1"]*21+["ROLLBACK"]
    (private/"sql").unlink()
    mode.write_text("read-error")
    assert "DB 읽기 왕복 미측정" in paste(sh,"112",0)
    assert (private/"sql").read_text().splitlines()==["BEGIN READ ONLY","SELECT 1","ROLLBACK"]
    print("read-only round trips and rollback verified",flush=True)
    for bad in ("missing","hash","unverified","check-error"):
        mode.write_text(bad)
        paste(sh,"112",1)
    paste(sh,"113",2,m["runId"])
    assert not list(private.glob("load.*/journal"))
    mode.write_text("normal")
    paste(sh,"114",2)
    paste(sh,"113",2,"wrong")
    out=paste(sh,"113",0,m["runId"])
    assert "남은 예약 0" in out and "저장:" in out
    assert len(list(private.glob("load.*/journal/placement-axis.json")))==1
    paste(sh,"113",3,m["runId"])
    for variant,expected in (("partial",3),("failed",1),("unclean",1)):
        mode.write_text(variant)
        out=paste(sh,"113",expected,m["runId"])
        if variant=="unclean":
            assert "남은 예약 확인 실패" in out
    assert len(list(private.glob("load.*/journal/placement-axis.json")))==1
    for variant in ("interrupt","hangup"):
        mode.write_text(variant)
        old=set(private.glob("load.*/journal/active"))
        def interrupt():
            for _ in range(500):
                if set(private.glob("load.*/journal/active"))-old:
                    if variant=="interrupt":
                        os.write(sh.fd,b"\x03")
                        time.sleep(.05)
                        os.write(sh.fd,b"\x03")
                    else:
                        os.close(sh.fd)
                    return
                time.sleep(.02)
        worker=threading.Thread(target=interrupt)
        worker.start()
        try:
            rc, text=sh.paste(blocks["113"],answer=m["runId"],limit=30)
            assert secret not in text and rc != 0
        except OSError:
            assert variant=="hangup"
        worker.join()
        if variant=="interrupt":
            time.sleep(1)
            assert not (set(private.glob("load.*/journal/active"))-old)
            print("double interrupt cleaned",flush=True)
    for name in ("pc5.json","health.json","release.json","release.dsn","registration.json","registration.key","model.token"):
        (folder/name).unlink()
    mode.write_text("recover")
    sh=Shell(blocks["T0"],t1, f'export PATH="{private}:$PATH"')
    paste(sh,"111",0,text=blocks["111"].replace("\nreservation_env\n","\nreservation_env recover\n"))
    for item in private.glob("load.*/journal/active"):
        paste(sh,"114",0,m["runId"],blocks["114"].replace("<중단한 작업 폴더 절대 경로>",str(item.parent.parent)))
    assert not list(private.glob("load.*/journal/active"))
    print("fresh-shell recovery without observations, no residual markers")
    os.close(sh.fd)
    scratch.cleanup()


if __name__=="__main__":
    run()
