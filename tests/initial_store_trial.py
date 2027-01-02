"""Run the field block on a new, isolated store without application servers."""
import json
import os
from pathlib import Path
import re
import hashlib
import shlex
import tarfile
import subprocess as sp
import sys
import shutil

def output(*args):
    return sp.check_output(args,stderr=sp.DEVNULL,text=True).strip()

def state():
    x=json.loads(output("docker","inspect","saintvision-minio"))[0]
    return x["Id"],x["State"]["StartedAt"],x["State"]["Paused"]

def test_store():
    assert os.geteuid()==0 and os.environ["GITHUB_ACTIONS"]=="true" and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    base=Path("/root/interrupt")
    blocks=Path("tests/founding_blocks")
    raw="".join((blocks/f"NB-{n}.bash").read_text() for n in ("T0","T1",193))
    args=dict(REPO=Path.cwd(),PYTHON_BIN=sys.executable,APPROVED_SHA=output("git","rev-parse","HEAD"),
              PRIVATE=base,STAGE="S4-new",NB193=base/"release_receipt.py",ENV_FILE=base/"trial.env",
              SERVICE="sv_backup",RECIPIENT=output("age-keygen","-y",base/"identity"),SET="none",REMOTE="none")
    def command(step,d,**extra):
        vals={**args, "STEP": step, "D": d, **extra}
        return ["bash","-c",re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                lambda m:m[1]+"="+shlex.quote(str(vals[m[1]])),raw)]
    cid,start,paused=state()
    assert not paused

    def sha(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def refuse(reason,*argv):
        result=sp.run(argv, capture_output=True, timeout=90)
        assert result.returncode != 0 and reason in result.stderr

    assert set(output("docker","ps","-a","--format","{{.Names}}").splitlines()) == {
        "saintvision-postgres","saintvision-minio"}
    for stage in ("S4","S12"):
        refuse(b"missing application service",*command("copy","none",STAGE=stage))
    output("docker","create","--name","control-plane-approval-only","--network","none","postgres:16","true")
    refuse(b"unexpected approval service",*command("copy","none"))
    output("docker","rm","control-plane-approval-only")
    trial=Path("/var/lib/saintvision/working/trial")
    trial.write_bytes(os.urandom(32))
    refuse(b"new workspace not empty or invalid",*command("copy","none"))
    trial.unlink()
    assert not list(base.glob("release.*/control.dump"))
    print("S12_AND_NONEMPTY_REFUSED",flush=True)
    copied=output(*command("copy","none"))
    assert "MINIO_RESTORE_OK 0 " in copied
    d=Path(next(line[2:] for line in copied.splitlines() if line.startswith("D ")))
    assert d.parent==base and (d/"control.dump").stat().st_size
    meta=json.loads((d/"set.json").read_bytes())
    assert meta["state"]["beforeServers"] and set(meta["state"])=={"beforeServers","postgres","minio"}
    assert meta["state"]["minio"]==[cid,start] and state()==(cid,start,False)
    for name in ("working","objects","restore"):
        with tarfile.open(d/(name+".tar")) as archive:
            member,=archive.getmembers()
            assert member.isdir() and member.name==name and member.uid==member.gid==65532 and member.mode==0o700
    copy=base/"custody.age"
    shutil.copyfile(d/"release.tar.age",copy)
    with sp.Popen(["age","-d","-i",base/"identity",copy],stdout=sp.PIPE) as age:
        with tarfile.open(fileobj=age.stdout,mode="r|") as archive:
            hashes={m.name:hashlib.sha256(archive.extractfile(m).read()).hexdigest() for m in archive}
        age.stdout.read()
        assert age.wait()==0
    assert hashes=={"set.json":sha(d/"set.json"),**meta["hashes"]}
    finish=command("finish",d,SET=sha(d/"set.json"),REMOTE=sha(copy))
    output("docker","create","--name","saintvision-worker","--network","none","postgres:16","true")
    refuse(b"unexpected application service",*finish)
    assert not (d/"receipt.json").exists()
    output("docker","rm","saintvision-worker")
    refuse(b"stage",*command("finish",d,STAGE="S4",SET=sha(d/"set.json"),REMOTE=sha(copy)))
    assert "RELEASE_RECEIPT_OK S4" in output(*finish)
    receipt=json.loads((d/"receipt.json").read_bytes())
    assert receipt["stage"]=="S4" and receipt["encryptedSha256"]==sha(copy)
    assert receipt["setSha256"]==sha(d/"set.json") and state()==(cid,start,False)
    print("EMPTY_STORE_COPY_FINISH_OK",flush=True)

if __name__=="__main__":
    test_store()
