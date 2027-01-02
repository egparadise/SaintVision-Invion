"""Exercise a real return to the point before begin. Only on a fresh hosted VM."""
import json, os, re, shlex, signal, subprocess, sys, time
from pathlib import Path
import pexpect, psycopg
from pg_founding_handover import BLOCKS, clean, sha

def restore(h):
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and h.name=="saintvision"
    home=h.r.tmp
    doc=json.loads((home/"final/founding.json").read_bytes())
    folder=home/"before-begin"
    # Before enroll, the new state must be held apart and cannot be reused.
    assert not (home/"isolated-state").exists()
    (home/"state").rename(home/"isolated-state")
    assert not (home/"state").exists()
    pin=sha(folder/"manifest.json")
    old=json.loads((folder/"manifest.json").read_bytes())["sourceOid"]
    script=Path("tests/begin_rollback.py").resolve()
    values=dict(REPO=Path.cwd(),APPROVED_SHA=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                PRIVATE=home,PYTHON_BIN=sys.executable,TOOL_PYTHON=sys.executable,SERVICE="trial",SERVICE_FILE=h.service,
                PASS_FILE=home/"restore.pass",OWNER=h.role,EPOCH=h.r.epoch,OPERATION=doc["operation"],BACKUP=folder,
                PIN=pin,ROLLBACK=script)
    source="".join((BLOCKS/f"NB-{n}.bash").read_text() for n in ("T0","T1","137b"))
    source=source.replace("{{C19_PC3_RESTORE_SHA256}}",sha(Path("tools/pc3_restore.py")))
    source=re.sub(r"tooldir '<[^']+>'","tooldir /root/approved-tools",source)
    def run(mode):
        args=dict(values)
        if mode=="wrong-pin":args["PIN"]="0"*64
        text=re.sub(r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                    lambda m:m[1]+"="+shlex.quote(str(args[m[1]])),source)
        child=pexpect.spawn("/bin/bash",["-c",text],env=clean(),encoding="utf8",timeout=240,echo=False)
        try:
            child.expect(r"번호 (\d{4}): ")
            child.sendline(("other" if mode=="decline" else h.name)+" "+child.match[1])
            if mode=="interrupt":
                # Wait for the child's real pg_restore before terminating the wrapper.
                deadline=time.monotonic()+45
                sent=False
                while not sent and time.monotonic()<deadline and child.isalive():
                    for file in Path("/proc").glob("[0-9]*/cmdline"):
                        try:
                            cmd=file.read_bytes().split(b"\0")
                            if not cmd or Path(os.fsdecode(cmd[0])).name!="pg_restore" or b"service=trial dbname=pc3_verify" not in cmd:continue
                            parent=int((file.parent/"stat").read_text().split()[3])
                            wrapper=Path("/proc")/str(parent)
                            if os.fsencode(script) not in (wrapper/"cmdline").read_bytes().split(b"\0"):continue
                            if os.getsid(parent)!=child.pid:continue
                            os.kill(parent,signal.SIGTERM)
                            sent=True
                            break
                        except (ProcessLookupError,FileNotFoundError):pass
                    time.sleep(.02)
                assert sent
            child.expect(pexpect.EOF)
            output=child.before
        finally:child.close()
        if mode=="restore":
            if child.exitstatus!=0 or "BEGIN_ROLLBACK_OK" not in output:
                raise AssertionError((mode,child.exitstatus,re.findall(r"Stopped: ([a-zA-Z0-9 ]+)",output)))
        else:
            assert child.exitstatus and "BEGIN_ROLLBACK_OK" not in output
            if mode=="wrong-pin":assert "manifest pin" in output
            if mode=="decline":assert "번호가 다릅니다" in output
        with psycopg.connect(h.r.owner) as db:
            assert db.execute("SELECT FROM pg_database WHERE datname='pc3_verify'").fetchone() is None
            oid,=db.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()
            rows=db.execute("SELECT operation::text FROM sv_transition.fleet_foundings WHERE operation=%s",(doc["operation"],)).fetchall()
            if mode=="restore":
                proof,=home.glob("out.*/begin-rollback.json")
                result=json.loads(proof.read_bytes())
                assert result["action"]=="restore" and result["manifestSha256"]==pin
                assert result["contentMatched"] and result["rebound"] and "prepared" in result["foundingBefore"]
                assert oid!=old and not rows
                assert db.execute("SELECT oid,datconnlimit FROM pg_database WHERE datname=%s",(result["preserved"],)).fetchone()==(old,0)
                assert db.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchone()==(doc["epoch"],)
            else:
                assert oid==old and rows==[(doc["operation"],)]
                assert not list(home.glob("out.*/begin-rollback.json"))
        print("ROLLBACK_PHASE_OK",mode,flush=True)
    for mode in ("decline","wrong-pin","interrupt","restore"):run(mode)
    for n in ("137a","137b"):print("OWNER_OK",n,sha(BLOCKS/f"NB-{n}.bash"),flush=True)
