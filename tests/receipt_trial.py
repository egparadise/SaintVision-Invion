"""Exercise both receipt windows on a disposable hosted runner only."""
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess as sp
import sys
import tarfile

SCRIPT = Path("tests/site_release_receipt.py").resolve()
WRITERS = ("saintvision-control-plane","saintvision-worker","saintvision-observer")


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def run(*args,**kwargs):
    return sp.check_output(args,stderr=sp.DEVNULL,**kwargs).decode().strip()


def field(h,step,stage,refused=False,**given):
    """NB-193 as its own text, with the backup login of /root/sv-backup-db."""
    from pg_founding_handover import clean
    values=dict(STEP=step,STAGE=stage,ENV_FILE=h.r.tmp/"receipt.env",NB193=h.r.tmp/"release_receipt.py",SERVICE="sv_backup",
                **{**dict(D="none",SET="none",REMOTE="none"),**given})
    p=sp.run(["bash","-c",h.script("193",values)],capture_output=True,env=clean(),timeout=900)
    out=p.stdout.decode()
    if bool(p.returncode)!=refused:
        raise RuntimeError("NB-193",stage,step,p.returncode,p.stderr.decode().splitlines()[-2:])
    if not refused:print("BLOCK_OK NB-193",stage,step,flush=True)
    return (out,p.stderr) if refused else out


def receipt(h,phase):
    assert os.getenv("GITHUB_ACTIONS")=="true" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.geteuid()==0 and h.name=="saintvision"
    root=h.r.tmp
    key=root/"release-identity"
    m=json.loads(run("docker","inspect","saintvision-minio"))[0]
    env=dict(os.environ,APPROVED_SHA=run("git","rev-parse","HEAD"),REPO=str(Path.cwd()),
             INV_POSTGRES_VOLUME="handover-db",INV_MINIO_VOLUME="handover-store",
             INV_MINIO_IMAGE=m["Config"]["Image"],NB_MC=m["Config"]["Image"],
             )
    if env["NB_MC"].startswith("coollabsio/"):
        env["NB_MC"]="docker.io/"+env["NB_MC"]
    assert env["INV_MINIO_IMAGE"].endswith("72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629")
    env.update(dict(x.split("=",1) for x in m["Config"]["Env"] if x.startswith(("MINIO_ROOT_USER=","MINIO_ROOT_PASSWORD="))))
    names=("INV_POSTGRES_VOLUME","INV_MINIO_VOLUME","INV_MINIO_IMAGE","MINIO_ROOT_USER","MINIO_ROOT_PASSWORD")
    h.r.put(root/"receipt.env","".join(k+"="+shlex.quote(env[k])+"\n" for k in names).encode())
    h.r.put(root/"release_receipt.py",SCRIPT.read_bytes())
    if phase=="S4":
        run("/usr/bin/age-keygen","-o",key)
        run("docker","create","--name",WRITERS[0],"--network","none","founding-api:trial","python","-c","pass")
        run("docker","run","--name",WRITERS[1],"--network","none","founding-api:trial","python","-c","pass")
        run("bash","deploy/release/prepare-workspace-data.sh")
    run("docker","exec","-i","saintvision-minio","sh","-ec",
        'export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"; '
        'mc mb --ignore-existing local/trial >/dev/null; mc pipe local/trial/test/'+phase,
        input=secrets.token_bytes(32768))
    public=run("/usr/bin/age-keygen","-y",key)
    def place(out):
        made,=re.findall(r"(?m)^D (/\S+)$",out)
        return Path(made)
    if phase=="S4":
        run("docker","run","-d","--name",WRITERS[2],"--network","none","founding-api:trial","python","-c","import time; time.sleep(120)")
        out,err=field(h,"copy",phase,True,RECIPIENT=public)
        assert b"writer not stopped" in err and not any(place(out).iterdir())
        run("docker","rm","-f",WRITERS[2])
        print("ACTIVE_WRITER_REFUSED",flush=True)
    out=field(h,"copy",phase,RECIPIENT=public)
    d=h.receipts[phase]=place(out)
    assert "MINIO_RESTORE_OK "+("1" if phase=="S4" else "2")+" " in out
    print(phase,next(line for line in out.splitlines() if line.startswith("MINIO_RESTORE_OK")),flush=True)
    copy=root/("custody-"+phase)
    shutil.copyfile(d/"release.tar.age",copy)
    with sp.Popen(["/usr/bin/age","-d","-i",key,copy],stdout=sp.PIPE) as age:
        with tarfile.open(fileobj=age.stdout,mode="r|") as tar:
            hashes={m.name:hashlib.sha256(tar.extractfile(m).read()).hexdigest() for m in tar}
        age.stdout.read()
        assert age.wait()==0
    assert hashes=={f:sha(d/f) for f in ("set.json","control.dump","minio.tar","objects.tar","working.tar","restore.tar")}
    assert "RELEASE_RECEIPT_OK "+phase in field(h,"finish",phase,RECIPIENT=public,D=d,SET=sha(d/"set.json"),REMOTE=sha(copy))
    if phase=="S4":
        path=d/"receipt.json"
        check=sp.run(["bash","-euc",GATE],capture_output=True,
                     env=dict(env,RECEIPT=str(path),RECEIPT_SHA=sha(path),
                              NB193=str(SCRIPT),NB193_SHA=sha(SCRIPT),PYTHON_BIN=sys.executable))
        assert check.returncode==3 and b"S12 only" in check.stderr and b"PC3 refused" not in check.stderr
        print("FRESH_S4_WRONG_STAGE_REFUSED",flush=True)
        for name in WRITERS[:2]:
            run("docker","rm",name)
        run("docker","restart",m["Id"])
        assert json.loads(run("docker","inspect","saintvision-minio"))[0]["State"]["StartedAt"]!=m["State"]["StartedAt"]
        return
    for which in ("S4","S12"):
        receipt_file=h.receipts[which]/"receipt.json"
        env.update(RECEIPT=str(receipt_file),RECEIPT_SHA=sha(receipt_file),NB193=str(SCRIPT),
                   NB193_SHA=sha(SCRIPT),PYTHON_BIN=sys.executable)
        gate=sp.run(["bash","-euc",GATE],env=env,capture_output=True)
        if which=="S4":
            assert gate.returncode and b"PC3 refused" in gate.stderr and b"S12_RECEIPT_ACCEPTED" not in gate.stdout
            print("STALE_S4_RECEIPT_REFUSED",flush=True)
        else:
            assert gate.returncode==0 and b"S12_RECEIPT_ACCEPTED" in gate.stdout
            print("S12_RECEIPT_ACCEPTED",flush=True)


GATE=r"""export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${APPROVED_SHA:?}" INV_RELEASE_APPROVED_SHA="${APPROVED_SHA:?}" INV_RELEASE_BACKUP_RECEIPT="$RECEIPT"
export INV_WORKSPACE_BACKUP_DIR="${RECEIPT%/*}"
printf '%s  %s\n' "$NB193_SHA" "$NB193" | sha256sum -c - || { echo '중단: release_receipt.py가 승인된 파일이 아닙니다' >&2; exit 2; }
"$PYTHON_BIN" -I "$NB193" gate "$INV_WORKSPACE_BACKUP_DIR" "$RECEIPT_SHA" || { echo '중단: S12의 배포 영수증이 아니거나 그 뒤에 데이터 서비스가 다시 켜졌습니다. 서버를 켜지 않았습니다' >&2; exit 3; }
"""
