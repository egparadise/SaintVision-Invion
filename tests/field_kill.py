"""Interrupt a real NB-193 copy on the Docker pause event. No fault hooks in the backup program."""
import json
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess as sp
import sys
import time

def output(*args):
    return sp.check_output(args,stderr=sp.DEVNULL,text=True).strip()

def state():
    x=json.loads(output("docker","inspect","saintvision-minio"))[0]
    return x["Id"],x["State"]["StartedAt"],x["State"]["Paused"]

def test_kill():
    assert os.geteuid()==0 and os.environ["GITHUB_ACTIONS"]=="true" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    base=Path("/root/interrupt")
    blocks=Path("tests/founding_blocks")
    raw="".join((blocks/f"NB-{n}.bash").read_text() for n in ("T0","T1",193))
    args=dict(REPO=Path.cwd(),PYTHON_BIN=sys.executable,APPROVED_SHA=output("git","rev-parse","HEAD"),
              PRIVATE=base,STAGE="S4",NB193=base/"release_receipt.py",ENV_FILE=base/"trial.env",
              SERVICE="trial",RECIPIENT=output("age-keygen","-y",base/"identity"),SET="none",REMOTE="none")
    def command(step,d):
        vals=dict(args,STEP=step,D=d)
        return ["bash","-c",re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                lambda m:m[1]+"="+shlex.quote(str(vals[m[1]])),raw)]
    cid,start,paused=state()
    assert not paused
    with sp.Popen(["docker","events","--filter","event=pause","--filter","container="+cid,
                   "--format","{{.Actor.ID}}"],stdout=sp.PIPE) as events:
        try:
            with (base/"copy.log").open("wb") as log:
                with sp.Popen(command("copy","none"),stdout=log,stderr=log,start_new_session=True) as proc:
                    try:
                        for _ in range(180):
                            if select.select([events.stdout],[],[],0.5)[0]:
                                assert events.stdout.readline().decode().strip()==cid
                                os.killpg(proc.pid,signal.SIGKILL)
                                assert proc.wait(5)==-signal.SIGKILL
                                break
                            if proc.poll() is not None:
                                raise RuntimeError("copy exited before pause",proc.returncode)
                        else:
                            raise RuntimeError("no pause event")
                    finally:
                        if proc.poll() is None:
                            os.killpg(proc.pid,signal.SIGKILL)
        finally:
            events.terminate()
    folder,=base.glob("release.*")
    assert state()==(cid,start,True) and json.loads((folder/"freeze.json").read_bytes())["minio"]==[cid,start]
    assert not (folder/"receipt.json").exists()
    print("NB193_INTERRUPTED_PAUSED",flush=True)
    for _ in range(2):
        assert "MINIO_RESPONDING" in output(*command("recover",folder))
        assert state()==(cid,start,False) and not (folder/"receipt.json").exists()
    print("NB193_SAME_CONTAINER_RECOVERED_TWICE",flush=True)

if __name__=="__main__":
    test_kill()
