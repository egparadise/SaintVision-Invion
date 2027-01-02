"""Run the two field blocks after a real four-node retirement, using disposable server settings."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys

import pexpect
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from founding_linux import docker, canonical, private_pem
from pg_founding_handover import BLOCKS, sha, clean
from receipt_trial import SCRIPT, WRITERS

API, WORK, BASE = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/"


def render(number, values):
    block = (BLOCKS / f"NB-{number}.bash").read_text()
    # No login provider in this isolated network. Retain the original NB-193 gate.
    assert block.count("# 로그인 공개키") == 2
    body = "".join((BLOCKS / f"NB-{n}.bash").read_text() for n in ("T0","T1"))
    body += "".join(line for line in block.splitlines(True) if not line.rstrip().endswith("# 로그인 공개키"))
    body = re.sub(r"([A-Z_][A-Z_0-9]*)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                  lambda m: m[1]+"="+shlex.quote(str(values[m[1]])),body)
    assert not re.search(r"[A-Z_][A-Z_0-9]*='<[^'>]+>'",body)
    if number=="155":
        for name in ("NB193","NB193_SHA"):
            assert name+"="+shlex.quote(str(values[name])) in body.splitlines()
    return body


def paste(number, values, reject):
    body = render(number,values)
    script = values["PRIVATE"] / ("restart-" + number)
    script.write_text(body)
    env = clean()
    env.pop("PYTHONPATH",None)
    proc = pexpect.spawn("/bin/bash",[str(script)],env=env,encoding="utf-8",echo=False,timeout=240)
    try:
        seen = ""
        if not reject and number=="155":
            i=proc.expect([r"번호 ([0-9]{4}): ",pexpect.EOF])
            seen += proc.before
            if i==0:
                proc.sendline(values["APPROVED_SHA"]+" "+proc.match[1])
                proc.expect(pexpect.EOF)
                seen += proc.before
        else:
            proc.expect(pexpect.EOF)
            seen=proc.before
    finally:
        proc.close(force=True)
    if reject:
        ok = proc.exitstatus not in (None,0) and ("비어 있지 않거나" if reject=="busy" else "서명된 이탈 마감") in seen
        assert "FOUNDED_SERVER_READY" not in seen
        if number=="155":assert not set(WRITERS).intersection(docker("ps","--format","{{.Names}}").splitlines())
    else:
        first=values["API_VOLUME"]=="old-api"
        ok = proc.exitstatus==0 and (first or "DEPARTURE_PROVED active 4 closed 1" in seen)
        if number=="154":
            ok = ok and re.search(r"CONFIG_FILES_READY \d+ workspace "+("5" if first else "4"),seen) and "SERVER_CONFIG_READY" in seen
        else:
            ok = ok and ("WORKSPACE_NODES "+("5" if first else "4")) in seen and "FOUNDED_SERVER_READY" in seen
        if number=="155" and values["GATE"]=="drained":ok=ok and "ASSIGNMENT_LOCK_RELEASED" in seen
    if not ok:
        hints=re.findall(r"중단: [가-힣 ]+|\w+Error|DEPARTURE_NOT_PROVED|WORKSPACE_NODES [0-9]|Data recreation [a-z ]+|S12_RECEIPT_ACCEPTED|CONFIG_FILES_READY|DEPARTURE_PROVED",seen)
        print("RESTART_DIAG",number,reject,proc.exitstatus,hints[-6:],flush=True)
        raise RuntimeError("restart block failed",number,reject)
    print("RESTART_BLOCK",number,"busy refused" if reject=="busy" else "missing archive refused" if reject else "workspace 5" if first else "active 4 closed 1 workspace 4", values["GATE"],flush=True)


def restart(linux, cycle, previous=False):
    assert os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("GITHUB_ACTIONS")=="true"
    r=linux.r
    folder=r.tmp/("old-site" if previous else "new-site")
    folder.mkdir(mode=0o700)
    home=folder/"restart-config"
    old_live=hasattr(linux,"assignments")
    if not old_live:
        for name in ("saintvision-minio","saintvision-postgres"):
            docker("network","disconnect","founding",name)
        Path("/var/lib/saintvision").chmod(0o711)
    home.mkdir(mode=0o700)


    def tls(root, tag=""):  # one folder feeds both volumes, so the two configurations use different file names
        return dict(ca_file=f"{root}/{tag}ca.pem", certificate_file=f"{root}/{tag}control-cert.pem", key_file=f"{root}/{tag}control-key.pem")
    old = "nod_" + "0" * 26
    config = dict(identity=dict(tenant_id=r.tenant, issuer=r.jwt.issuer, audience=r.jwt.audience, client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"),
                  allowedOrigins=["https://web.invalid"], approvalLogin=dict(portalOrigin="https://web.invalid", receiptKeyFile=API + "/product.pem"),
                  workspace=dict(workingRoot=BASE + "working", nodeId=old, resources=dict(cpu="old", memory="old"), profile=dict(version="old"),
                                 policyVersion="policy-v1", signingKeyFile=API + "/signer.pem", tls=tls(API), gitRepositories=[], destinations=[],
                                 snapshotObjectRoot=BASE + "objects", restoreRoot=BASE + "restore"))
    worker = dict(tenantId=r.tenant, tls=tls(WORK, "worker-"), outputRoot=BASE + "objects",
                  renewal=dict(keyFiles=[WORK + "/renewal.pem"], policyVersions=["policy-v1"], profileVersions=["training:renewable:2"]))
    for name, data in (("api.json", canonical(config)), ("worker.json", canonical(worker)), ("jwks.json", r.jwt.path.read_bytes()),
                       ("product.pem", private_pem(r.product)), ("renewal.pem", private_pem(Ed25519PrivateKey.generate()))):
        r.put(home / name, data)
    dsn = folder/"restart.dsn"
    inside = make_conninfo(r.runtime,host="saintvision-postgres",port=5432)
    r.put(dsn,inside.encode())
    profile = dict(json.loads(Path("deploy/release/training-profile.example.json").read_bytes()), images=[linux.job_image])
    bindings = {s:dict(nodeId=node,profile=profile,resources={k:"res_"+s[-1]*25+d for k,d in (("cpu","0"),("memory","1"))})
                for s,node in linux.ids.items()}
    source = folder/"bindings.json"
    r.put(source,canonical(dict(tenant=r.tenant,epoch=r.epoch,bindings=bindings)))
    env = folder/"restart.env"
    settings=dict(SAINTVISION_DEV_CERT_DIR="/root",INV_RUNTIME_DSN=inside,INV_BUSINESS_DSN=inside,INV_RECOVERY_EPOCH=r.epoch,INV_RELEASE_COMPOSE_PROJECT="sv",
                  INV_MINIO_IMAGE=docker("inspect","-f","{{.Config.Image}}","saintvision-minio"),INV_POSTGRES_VOLUME="handover-db",
                  INV_MINIO_VOLUME="handover-store",INV_CONFIG_VOLUME="four-api",INV_WORKER_CONFIG_VOLUME="four-worker",INV_WEB_AUTH_CONFIG="/root/test.js")
    for name in ("postgres","minio"):
        items=json.loads(docker("inspect","-f","{{json .Config.Env}}","saintvision-"+name))
        settings.update(dict(x.split("=",1) for x in items if x.startswith(("POSTGRES_PASSWORD=","MINIO_ROOT_USER=","MINIO_ROOT_PASSWORD="))))
    if previous:settings.update(INV_CONFIG_VOLUME="old-api",INV_WORKER_CONFIG_VOLUME="old-worker")
    r.put(env,"".join(k+"="+shlex.quote(str(v))+"\n" for k,v in settings.items()).encode())
    gate = folder/"release_receipt.py"
    r.put(gate,SCRIPT.read_bytes())
    proof=r.tmp/"S12/receipt.json"
    values=dict(GATE="closed",REPO=Path.cwd(),APPROVED_SHA=sp.check_output(["git","rev-parse","HEAD"],text=True).strip(),PYTHON_BIN=sys.executable,
                PRIVATE=r.tmp,USE="renewed",APPROVAL=r.tmp/"final/founding.json",STATE=cycle.state,DIR=home,BINDINGS=source,
                DSN_FILE=dsn,IMAGE=docker("image","inspect","-f","{{.Id}}","founding-api:trial"),API_VOLUME="four-api",
                WORKER_VOLUME="four-worker",ENV_FILE=env,RECEIPT=proof,RECEIPT_SHA=sha(proof),NB193=gate,NB193_SHA=sha(gate),TENANT=r.tenant)
    if previous:
        values.update(API_VOLUME="old-api",WORKER_VOLUME="old-worker")
        paste("154",values,False)
        docker("stop",*WRITERS)
        docker("rm",*WRITERS)
        paste("155",values,False)
        return
    if old_live:values["GATE"]="drained"
    archive, = (cycle.state/"leaf-rotation-finalized").glob("*.departure.json")
    missing = archive.with_suffix(".missing")
    archive.rename(missing)
    try:
        paste("154",values,True)
    finally:
        missing.rename(archive)
    paste("154",values,False)
    docker("stop",*WRITERS)
    archive.rename(missing)
    try:
        paste("155",values,True)
    finally:
        missing.rename(archive)
    if old_live:
        import psycopg
        from inv.ids import new_id
        trial=new_id("run")
        with psycopg.connect(r.owner) as db:
            db.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)",(r.tenant,linux.project,trial))
            for state in ("validated","planned"):
                assert db.execute("UPDATE inv.runs SET state=%s,version=version+1 WHERE tenant_id=%s AND run_id=%s",
                                  (state,r.tenant,trial)).rowcount==1
        paste("155",values,"busy")
        docker("start",*WRITERS)
        heartbeat_check(linux,initial=True)
        print("RESTART_OLD_SERVERS_RECOVERED",flush=True)
        import time
        with psycopg.connect(r.owner,autocommit=True) as db:
            until=time.monotonic()+60
            while db.execute("SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id=%s",
                             (r.tenant,trial)).fetchone()!=("cancelled",):
                assert time.monotonic()<until,"old worker did not settle pending work"
                time.sleep(1)
            assert db.execute("""SELECT count(*) FROM inv.outbox WHERE tenant_id=%s AND run_id=%s
                AND event_type='inv.containment.run_cancelled' AND payload->>'reason'='kill_switch'""",
                (r.tenant,trial)).fetchone()==(1,)
        print("RESTART_OLD_WORKER_CANCELLED",flush=True)
        docker("stop",*WRITERS)
    else:
        docker("rm",*WRITERS)
    paste("155",values,False)
    heartbeat_check(linux,initial=True)
    print("RESTART_FOUR_READY",flush=True)

def heartbeat_check(linux, *, initial=False):
    # No verification or explicit probe here. Read DB while only the running observer is polling.
    import time
    import psycopg
    r=linux.r
    with psycopg.connect(r.owner,autocommit=True) as db:
        after=db.execute("SELECT clock_timestamp()").fetchone()[0]
        until=time.monotonic()+50
        while True:
            rows=db.execute("""SELECT n.node_id,n.status,n.heartbeat_at>%s
                FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
                WHERE n.tenant_id=%s AND c.enabled ORDER BY 1""",(after,r.tenant)).fetchall()
            from four_live import SLOTS
            assert len(rows)==4 and {row[0] for row in rows}=={linux.ids[slot] for slot in SLOTS}
            if all(status=="online" and (not initial or fresh) for _,status,fresh in rows):
                break
            if not initial or time.monotonic()>until:
                print("RESTART_HEALTH_FAIL",[(s,f) for _,s,f in rows],flush=True)
                raise RuntimeError("four live nodes not observed")
            time.sleep(1)
    print("RESTART_HEALTH", "new heartbeats" if initial else "online",len(rows),flush=True)
