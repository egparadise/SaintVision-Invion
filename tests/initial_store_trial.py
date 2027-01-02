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
    result=sp.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError("command failed",args[0],result.returncode)
    return result.stdout.strip()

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
        body=re.sub(r"(API_CARD|API_CARD_SHA|API_ENV_SHA|API_CONTAINER|RECEIPT_SHA)=''",lambda m:m[1]+"="+shlex.quote(str(vals.get(m[1],""))),raw)
        return ["bash","-c",re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                lambda m:m[1]+"="+shlex.quote(str(vals[m[1]])),body)]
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

    # A disposable DB of the same shape as the queries, with a synthetic approval record.
    from uuid import uuid4
    tenant,epoch=str(uuid4()),str(uuid4())
    def sql(statement):
        return output("docker","exec","saintvision-postgres","psql","-XAtq","-v","ON_ERROR_STOP=1",
                      "-U","postgres","-d","saintvision","-c",statement)
    sql(f"""CREATE SCHEMA inv;
        CREATE TABLE inv.tenant_controls (tenant_id text,kill_switch boolean);
        INSERT INTO inv.tenant_controls VALUES ('{tenant}',false);
        CREATE TABLE inv.control_epoch(singleton boolean,epoch text);
        INSERT INTO inv.control_epoch VALUES (true,'{epoch}');
        CREATE TABLE alembic_version(version_num text);
        INSERT INTO alembic_version VALUES ('0091_single_operator_approval');
        CREATE TABLE inv.runs AS SELECT '{tenant}'::text tenant_id,'project'::text project_id,
            n::text run_id,case when n=4 then 'awaiting_approval' else 'draft' end state,
            1 version,0 attempt,now() created_at,now() updated_at FROM generate_series(1,4) n;
        CREATE TABLE inv.approval_requests AS SELECT tenant_id, run_id, 'a'::text approval_id,
            'p'::text requester_id, 'digest'::text action_digest, 1 bound_run_version,
            'pending'::text status,created_at,created_at+interval '1 day' expires_at FROM inv.runs WHERE run_id='4';
        CREATE TABLE projects(project_id text);""")
    system,oid=sql("SELECT system_identifier::text,oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()").split("|")
    records=Path("/var/lib/saintvision-old-runs")
    records.mkdir(mode=0o700)
    runs=[[tenant,"project",str(i),"draft" if i<4 else "awaiting_approval",1,0] for i in range(1,5)]
    stamp=int(sql("SELECT (extract(epoch from created_at)*1000000)::bigint FROM inv.runs LIMIT 1"))
    identity=dict(runs=[r+[stamp,stamp] for r in runs],
                  approvals=[[tenant,"4","a","p","digest",1,"pending",stamp,stamp+86400000000]])
    (records/"decision-0001.json").write_text(json.dumps(dict(answer="CANCEL_OK",
        identity=hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(",",":")).encode()).hexdigest())))
    nb158=(blocks/"NB-T0.bash").read_text()+(blocks/"NB-158.bash").read_text()
    def apply(name,body,vals):
        return re.sub(r"(?m)^([A-Z0-9_]+)='<[^'\n]+>'$",
                      lambda x:x[1]+"="+shlex.quote(vals[x[1]]) if x[1] in vals else x[0],body)
    result=sp.run(["bash","-c",apply("save",nb158,dict(STEP="save",WHEN="none",PG="saintvision-postgres",DB="saintvision"))],capture_output=True)
    if result.returncode:
        raise RuntimeError("NB158 save failed",result.returncode)
    saved=result.stdout.decode()
    assert "OLD_RUNS_SAVED" in saved
    archive=records/"archive-0001.jsonl"
    grant=Path("/etc/saintvision/node-transition-approval/issuance/bootstrap")/tenant/"installation.json"
    grant.parent.mkdir(mode=0o700,parents=True)
    grant.write_text(json.dumps(dict(tenant=tenant,epoch=epoch,systemIdentifier=system,database="saintvision")))
    api="saintvision-control-plane"
    output("docker","run","-d","--name",api,"--network","none","postgres:16","sleep","3600")
    info=json.loads(output("docker","inspect",api))[0]
    envfile=args["ENV_FILE"]
    with envfile.open("a") as f:
        f.write("INV_RECOVERY_EPOCH="+epoch+"\n")
    card=base/"input.card"
    fields=dict(NEW_ENV=str(envfile),APPROVED_SHA=args["APPROVED_SHA"],MOVE_SYSTEM=system,MOVE_OID=oid,
                MOVE_TENANT=tenant,INSTALL_PIN=sha(grant),CONTROL_PLANE_ID=info["Image"],OLD_RUNS_PIN=sha(archive))
    def write_card(**change):
        card.write_text("".join(k+"="+shlex.quote(v)+"\n" for k,v in {**fields,**change}.items()))
        args.update(API_CARD_SHA=sha(card))
    write_card()
    args.update(STAGE="S4-api",API_CARD=str(card),API_ENV_SHA=sha(envfile),API_CONTAINER=info["Id"])
    refuse(b"different or active API",*command("copy","none"))
    output("docker","stop","-t","1",api)
    write_card(MOVE_OID=str(int(oid)+1))
    refuse(b"database identity",*command("copy","none"))
    write_card()
    sql("UPDATE inv.runs SET version=2 WHERE run_id='1'")
    refuse(b"NB158 differs",*command("copy","none"))
    sql("UPDATE inv.runs SET version=1 WHERE run_id='1'")
    print("ACTIVE_OTHER_DATABASE_OTHER_FOUR_REFUSED",flush=True)
    def verify(folder):
        return command("verify",folder,RECEIPT_SHA=sha(folder/"receipt.json"))
    refuse(b"S4-api only",*verify(d))
    copied=output(*command("copy","none"))
    fresh=Path(next(line[2:] for line in copied.splitlines() if line.startswith("D ")))
    finish=command("finish",fresh,SET=sha(fresh/"set.json"),REMOTE=sha(fresh/"release.tar.age"))
    sql("UPDATE inv.runs SET version=2 WHERE run_id='3'")
    refuse(b"NB158 differs",*finish)
    assert not (fresh/"receipt.json").exists()
    sql("UPDATE inv.runs SET version=1 WHERE run_id='3'")
    assert "RELEASE_RECEIPT_OK S4" in output(*finish)
    assert json.loads((fresh/"receipt.json").read_text())["mode"]=="S4-api"
    assert "S4_API_RECEIPT_ACCEPTED" in output(*verify(fresh))
    (fresh/"control.dump").chmod(0o644)
    refuse(b"unsafe API archive", *verify(fresh))
    (fresh/"control.dump").chmod(0o600)
    output("docker","restart","saintvision-minio")
    result=sp.run(verify(fresh),capture_output=True)
    assert result.returncode and b"stale API receipt" in result.stderr
    sql("UPDATE inv.tenant_controls SET kill_switch=true")
    copied=output(*command("copy","none"))
    assert "MINIO_RESTORE_OK 0 " in copied
    closed=Path(next(line[2:] for line in copied.splitlines() if line.startswith("D ")))
    assert "RELEASE_RECEIPT_OK S4" in output(*command("finish",closed,SET=sha(closed/"set.json"),REMOTE=sha(closed/"release.tar.age")))
    assert "S4_API_RECEIPT_ACCEPTED" in output(*verify(closed))
    assert not (records/"s7-started").exists() and not list(records.glob("before-*.json"))
    (records/"s7-started").touch(mode=0o600)
    refuse(b"worker phase entered",*command("copy","none"))
    (records/"s7-started").unlink()
    output("docker","create","--name","saintvision-worker","--network","none","postgres:16","true")
    refuse(b"later service exists",*command("copy","none"))
    output("docker","rm","saintvision-worker")
    refuse(b"later service created",*command("copy","none"))
    print("S4_API_VERIFIED_STALE_AND_WORKER_REFUSED",flush=True)

if __name__=="__main__":
    test_store()
