"""Root-only single-host release receipt. Only after a verified writer freeze."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess as sp
import sys
import time
from urllib.parse import quote

ROOT = Path("/var/lib/saintvision")
TREES = ("working", "objects", "restore")
MC = "sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
LIMIT = 120


def require(ok, label):
    if not ok:
        raise SystemExit(label)


def run(*args, out=sp.PIPE, timeout=90, data=None):
    p = sp.run(args, input=data, stdout=out, stderr=sp.DEVNULL, timeout=timeout, check=True)
    return p.stdout


def docker(*args, **kw):
    return run("docker", *args, **kw).decode().strip()


def inspect(name):
    return json.loads(docker("container", "inspect", name))[0]


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def private(d):
    require(d.is_absolute() and d.resolve(strict=True) == d and d.is_dir()
            and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in (d,*d.parents))
            and stat.S_IMODE(d.stat().st_mode)==0o700, "private folder")


def protected(path, pin):
    require(path.is_absolute() and path.resolve(strict=True) == path
            and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in path.parents),
            "unsafe receipt path")
    st = path.lstat()
    require(st.st_mode == (stat.S_IFREG | 0o600) and st.st_uid == 0 and st.st_nlink == 1
            and st.st_size <= 2**20, "unsafe receipt input")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == pin, "receipt input differs")
    return data


def fields(raw, wanted):
    import shlex
    result = {}
    for line in raw.decode().splitlines():
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Z0-9_]+)=(.*)", line)
        if match and match[1] in wanted:
            require(match[1] not in result, "duplicate receipt input")
            result[match[1]], = shlex.split(match[2])
    require(set(result) == set(wanted) and all(result.values()), "missing receipt input")
    return result


def old_runs(pin):
    here = Path(__file__).resolve().parent
    t0 = protected(here/"NB-T0.bash", "4a4ddeb737e6fe3e617aba7573f936932b5dcad3e5838b330410f941992fd4d6")
    block = protected(here/"NB-158.bash", "bd4643723ef9aa378d7fd462688bfe4a6ce2903b7fc6324b48d703723f31e3dd")
    when = "stop"
    answers = dict(STEP="check", WHEN=when, PG="saintvision-postgres", DB="saintvision")
    text, count = re.subn(r"(?m)^(STEP|WHEN|PG|DB)='<[^'\n]+>'$",
                          lambda m: m[1]+"="+answers[m[1]], block.decode())
    require(count == 4, "NB158 inputs")
    checked = sp.run(["/bin/bash", "-c", t0.decode()+"\n"+text], capture_output=True, timeout=100)
    ok = re.findall(rb"(?m)^OLD_RUNS_SAME (\w+) ([0-9a-f]{12}) ([0-9a-f]{64})$", checked.stdout)
    require(checked.returncode == 0 and len(ok) == 1 and ok[0][0] == when.encode()
            and ok[0][2] == pin.encode(), "NB158 differs")
    return ok[0][1].decode()


def api_evidence(names):
    env = os.environ
    require(not os.path.lexists("/var/lib/saintvision-old-runs/s7-started"), "worker phase entered")
    require(not {"saintvision-worker","saintvision-observer","control-plane-approval-only"}.intersection(names),
            "later service exists")
    card = fields(protected(Path(env["API_CARD"]), env["API_CARD_SHA"]),
                  "NEW_ENV APPROVED_SHA MOVE_SYSTEM MOVE_OID MOVE_TENANT INSTALL_PIN CONTROL_PLANE_ID OLD_RUNS_PIN".split())
    require(card["NEW_ENV"] == env["API_ENV"] and card["APPROVED_SHA"] == env["APPROVED_SHA"], "different installation")
    cfg = fields(protected(Path(env["API_ENV"]), env["API_ENV_SHA"]),
                 "INV_RECOVERY_EPOCH INV_POSTGRES_VOLUME INV_MINIO_VOLUME".split())
    require(all(cfg[k] == env[k] for k in cfg), "different data environment")
    api = inspect("saintvision-control-plane")
    require(api["Id"] == env["API_CONTAINER"] and api["Image"] == card["CONTROL_PLANE_ID"]
            and api["State"]["Status"] == "exited", "different or active API")
    events = docker("events","--since",api["Created"],"--until",str(int(time.time())+1),
                    "--filter","type=container","--filter","event=create","--format","{{.Actor.Attributes.name}}")
    require(not {"saintvision-worker","saintvision-observer"}.intersection(events.splitlines()), "later service created")
    tenant = card["MOVE_TENANT"]
    require(re.fullmatch("[0-9a-f-]{36}",tenant), "tenant")
    home = Path("/etc/saintvision/node-transition-approval/issuance/bootstrap")/tenant
    grant = json.loads(protected(home/"installation.json", card["INSTALL_PIN"]))
    scope = dict(tenant=tenant, database="saintvision", systemIdentifier=card["MOVE_SYSTEM"], epoch=cfg["INV_RECOVERY_EPOCH"])
    require(all(grant[k] == v for k,v in scope.items()), "installation scope")
    statement = """SELECT json_build_array(current_database(), d.oid::text, system_identifier::text,
        (SELECT epoch::text FROM inv.control_epoch WHERE singleton),
        (SELECT tenant_id::text FROM inv.tenant_controls),
        (SELECT kill_switch FROM inv.tenant_controls),
        (SELECT version_num FROM public.alembic_version))
        FROM pg_control_system(), pg_database d WHERE d.datname=current_database() AND NOT pg_is_in_recovery()"""
    direct = json.loads(docker("exec","-e","PGOPTIONS=-c default_transaction_read_only=on","saintvision-postgres",
                               "psql","-XAtw","-v","ON_ERROR_STOP=1","-U","postgres","-d","saintvision","-c",statement))
    source = json.loads(run("/usr/bin/psql","-XAtw","-v","ON_ERROR_STOP=1","service=sv_backup","-c",statement))
    require(source == direct and type(direct[5]) is bool and direct == ["saintvision",card["MOVE_OID"],
            card["MOVE_SYSTEM"],cfg["INV_RECOVERY_EPOCH"],tenant,direct[5],"0091_single_operator_approval"], "database identity")
    identity = old_runs(card["OLD_RUNS_PIN"])
    return dict(card=env["API_CARD_SHA"], environment=env["API_ENV_SHA"], api=api["Id"],
                oldRuns=card["OLD_RUNS_PIN"], identity=identity, closed=direct[5])


def api_files(d, meta):
    expected = {"control.dump", "minio.tar", *(t+".tar" for t in TREES)}
    require(set(meta["hashes"]) == expected, "incomplete API inventory")
    for name in expected | {"release.tar.age","set.json"}:
        st = (d/name).lstat()
        require(st.st_mode == (stat.S_IFREG | 0o600) and st.st_uid == 0 and st.st_size > 0
                and st.st_nlink == 1, "unsafe API archive")
    require(all(sha(d/f) == h for f,h in meta["hashes"].items()), "backup changed")


def verify_api(d, pin):
    r = json.loads(protected(d/"receipt.json", pin))
    require(r["stage"] == "S4" and r.get("mode") == "S4-api", "S4-api only")
    meta = json.loads(protected(d/"set.json", r["setSha256"]))
    api_files(d, meta)
    require(meta["stage"] == "S4-api" and meta["sourceSha"] == os.environ["APPROVED_SHA"]
            and sha(d/"release.tar.age") == r["encryptedSha256"], "backup changed")
    require(snapshot("S4-api") == meta["state"], "stale API receipt")
    approve(d)
    print("S4_API_RECEIPT_ACCEPTED")


def snapshot(stage):
    writers = {}
    names = docker("ps","-a","--format","{{.Names}}").splitlines()
    servers = ("saintvision-control-plane", "saintvision-worker", "saintvision-observer")
    new_store = stage == "S4-new"
    if new_store:
        require(set(servers).isdisjoint(names), "unexpected application service")
        require("control-plane-approval-only" not in names, "unexpected approval service")
        require(ROOT.resolve(strict=True) == ROOT and ROOT.is_dir()
                and (ROOT.stat().st_uid, ROOT.stat().st_gid, stat.S_IMODE(ROOT.stat().st_mode)) == (0, 0, 0o711),
                "new workspace root")
        for tree in TREES:
            path = ROOT/tree
            require(path.resolve(strict=True) == path and path.is_dir()
                    and (path.stat().st_uid, path.stat().st_gid, stat.S_IMODE(path.stat().st_mode)) == (65532, 65532, 0o700)
                    and not any(path.iterdir()), "new workspace not empty or invalid")
        writers["beforeServers"] = True
    if stage == "S4-api":
        writers["apiEvidence"] = api_evidence(names)
    for name in (() if new_store else servers[:1] if stage=="S4-api" else (*servers, "control-plane-approval-only")):
        if name not in names and (name == "control-plane-approval-only" or (stage=="S4" and name=="saintvision-observer")):
            continue
        require(name in names, "missing application service")
        c = inspect(name)
        st=c["State"]
        allowed={"exited","created"} if stage=="S4" else {"exited"}
        require(st["Status"] in allowed and not any(st[k] for k in ("Running","Paused","Restarting","Pid","Dead")),"writer not stopped")
        writers[name] = [c["Id"],st["Status"],st["StartedAt"],st["FinishedAt"]]
    for service, dest, var in (("minio","/data","INV_MINIO_VOLUME"),
                               ("postgres","/var/lib/postgresql/data","INV_POSTGRES_VOLUME")):
        c = inspect("saintvision-"+service)
        m, = [x for x in c["Mounts"] if x["Destination"]==dest]
        require(c["State"]["Status"]=="running" and not c["State"]["Paused"]
                and m["Type"]=="volume" and m["Name"]==os.environ[var] and m["RW"],"data service")
        writers[service] = [c["Id"],c["State"]["StartedAt"]]
        if service=="minio":
            vol, = json.loads(docker("volume","inspect",m["Name"]))
            require(vol["Driver"]=="local" and not vol["Options"] and vol["Scope"]=="local"
                    and c["Config"]["Cmd"] in (["server","/data"],["server","/data","--console-address",":9001"])
                    and len(c["Mounts"])==1 and c["Image"]==docker("image","inspect","-f","{{.Id}}",os.environ["INV_MINIO_IMAGE"])
                    and docker("ps","-q","--no-trunc","--filter","volume="+m["Name"])==c["Id"],"single local MinIO only")
    return writers


def client(cid, *args, output=sp.PIPE):
    url = "http://{}:{}@127.0.0.1:9000\n".format(*(quote(os.environ["MINIO_ROOT_"+k],safe="") for k in ("USER","PASSWORD")))
    image = os.environ["NB_MC"]
    require(image in ("docker.io/coollabsio/minio@"+MC,"mirror.gcr.io/coollabsio/minio@"+MC),"audit image")
    return run("docker","run","--rm","--pull=never","-i","--network","container:"+cid,
               "--entrypoint","/bin/sh",image,"-ec",
               'read -r MC_HOST_local; export MC_HOST_local; exec mc "$@"',"sh",*args,
               data=url.encode(),out=output,timeout=600)


def listing(cid, *args):
    rows = [json.loads(line) for line in client(cid,"--json","ls",*args).splitlines()]
    require(all(r["status"]=="success" for r in rows),"listing failed")
    return rows


def inventory(cid,d):
    entries = {}
    for b in listing(cid,"local/"):
        prefix = b["key"].rstrip("/")+"/"
        require(re.fullmatch("[a-z0-9][a-z0-9.-]+/",prefix),"bucket name")
        entries[prefix] = None
        require(not listing(cid,"--recursive","--incomplete","local/"+prefix),"multipart pending")
        for row in listing(cid,"--recursive","local/"+prefix):
            key = prefix+row["key"]
            require(row["type"]=="file" and key not in entries and all(x not in ("",".","..") for x in key.split("/")),"object key")
            with (d/"object.tmp").open("xb") as stream:
                client(cid,"cat","local/"+key,output=stream)
            require((d/"object.tmp").stat().st_size==row["size"],"size")
            entries[key] = sha(d/"object.tmp")
            (d/"object.tmp").unlink()
    return entries


def healthy(cid):
    for _ in range(30):
        try:
            listing(cid,"local/")
            return
        except sp.CalledProcessError:
            time.sleep(1)
    raise SystemExit("MinIO unavailable")


def recover(d):
    cid,started = json.loads((d/"freeze.json").read_bytes())["minio"]
    c=inspect("saintvision-minio")
    require([c["Id"],c["State"]["StartedAt"]]==[cid,started],"identity changed")
    if c["State"]["Paused"]:
        docker("unpause",cid,timeout=15)
    require(not inspect(cid)["State"]["Paused"],"still paused")
    healthy(cid)
    require(inspect(cid)["State"]["StartedAt"]==started,"restarted during recovery")
    print("MINIO_RESPONDING",flush=True)


def freeze(d, state, stage):
    cid = state["minio"][0]
    volume = os.environ["INV_MINIO_VOLUME"]
    base = Path(docker("volume","inspect","-f","{{.Mountpoint}}",volume))
    require(base.is_absolute() and base.resolve(strict=True)==base and base.name=="_data","local path")
    size = int(run("du","-sb",base).split()[0])
    require(size>0,"empty volume")
    require(shutil.disk_usage(d).free>size*3+2**30 and shutil.disk_usage(base).free>size*2+2**30,"insufficient space")
    (d/"freeze.json").write_text(json.dumps(state))
    require(not any(x.is_symlink() or not (x.is_file() or x.is_dir()) for x in base.rglob("*")), "unsupported volume entry")
    print("FREEZE_RECORD",d/"freeze.json",flush=True)
    require(all(not p.is_mount() for p in base.rglob("*") if p.is_dir()),"nested mount")
    original=inventory(cid,d)
    require(snapshot(stage)==state,"state changed")
    start=time.monotonic()
    # Independent process survives terminal loss, even if the parent is killed.
    watchdog = sp.Popen(["/bin/sh","-c",'sleep "$1"; if [ ! -f "$2/resumed" ]; then touch "$2/timeout"; docker unpause "$3"; fi',
                         "guard",str(LIMIT),str(d),cid],start_new_session=True,stdin=sp.DEVNULL,
                        stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    try:
        docker("pause",cid,timeout=10)
        require(inspect(cid)["State"]["Paused"],"pause refused")
        run("tar","--numeric-owner","-C",base,"-cf",d/"minio.tar",".",timeout=LIMIT-12)
        require(inspect(cid)["State"]["Paused"],"unexpected unpause")
    finally:
        recover(d)
        (d/"resumed").touch()
        if watchdog.poll() is None:
            os.killpg(watchdog.pid,signal.SIGTERM)
            watchdog.wait()
    require(time.monotonic()-start<LIMIT and not (d/"timeout").exists() and snapshot(stage)==state,"pause deadline or restart")
    return original


def restore(d, state, original):
    start=time.monotonic()
    mid=state["minio"][0]
    name="nb193-"+secrets.token_hex(12)
    print("ISOLATED_VOLUME",name,flush=True)
    require(docker("volume","create",name)==name,"new volume")
    trial=None
    try:
        pg=inspect(state["postgres"][0])["Image"]
        with (d/"minio.tar").open("rb") as stream:
            sp.run(["docker","run","--rm","-i","--network","none","--pull=never","--entrypoint","tar",
                    "--mount","type=volume,src="+name+",dst=/backup,volume-nocopy",pg,
                    "--numeric-owner","-C","/backup","-xf","-"],stdin=stream,check=True,timeout=900)
        trial=docker("run","--network","none","--pull=never","-d","--name",name,
                     "-e","MINIO_ROOT_USER","-e","MINIO_ROOT_PASSWORD",
                     "--mount","type=volume,src="+name+",dst=/data,volume-nocopy",
                     inspect(mid)["Image"],"server","/data")
        require(inspect(trial)["HostConfig"]["NetworkMode"]=="none","isolated only")
        healthy(trial)
        require(inventory(trial,d)==original==inventory(mid,d),"objects differ")
    finally:
        if trial:
            docker("rm","-fv",trial)
        docker("volume","rm",name)
    print("MINIO_RESTORE_OK",sum(v is not None for v in original.values()),
          hashlib.sha256(json.dumps(original,sort_keys=True).encode()).hexdigest(),round(time.monotonic()-start,3),flush=True)

def make(d,stage,service,recipient):
    require(stage in ("S4-new","S4-api","S4","S12") and re.fullmatch("[A-Za-z0-9_-]+",service)
            and re.fullmatch("age1[a-z0-9]{58}",recipient),"inputs")
    require(not any(d.iterdir()),"new folder only")
    require(stage != "S4-api" or service == "sv_backup", "backup service")
    state=snapshot(stage)
    require(run("/usr/bin/psql","-XAtw","service="+service,"-c","SELECT current_database()").strip()==b"saintvision","DB")
    run("/usr/bin/pg_dump","--no-password","-Fc","--dbname=service="+service,"-f",d/"control.dump",timeout=1800)
    run("/usr/bin/pg_restore","-l",d/"control.dump",out=sp.DEVNULL)
    for tree in TREES:
        src=ROOT/tree
        require(src.resolve(strict=True)==src and src.is_dir() and src.stat().st_uid==65532
                and stat.S_IMODE(src.stat().st_mode)==0o700,"workspace")
        run("tar","--numeric-owner","-C",ROOT,"-cf",d/(tree+".tar"),tree,timeout=1800)
    original=freeze(d,state,stage)
    restore(d,state,original)
    files=["control.dump","minio.tar",*(t+".tar" for t in TREES)]
    meta=dict(stage=stage,state=state,hashes={f:sha(d/f) for f in files},sourceSha=os.environ["APPROVED_SHA"])
    (d/"set.json").write_text(json.dumps(meta,sort_keys=True))
    with sp.Popen(["tar","-C",d,"-cf","-","set.json",*files],stdout=sp.PIPE) as pipe:
        sp.run(["/usr/bin/age","-r",recipient,"-o",d/"release.tar.age"],stdin=pipe.stdout,check=True,timeout=3600)
        require(pipe.wait()==0,"encryption")
    (d/"release.tar.age").chmod(0o600)
    require(snapshot(stage)==state,"freeze no longer valid")
    print("COPY_TO_CUSTODIAN",d/"release.tar.age",sha(d/"release.tar.age"),"SET",sha(d/"set.json"))


def approve(d):
    env=dict(os.environ,INV_RELEASE_EXECUTE="1",INV_RELEASE_SOURCE_SHA=os.environ["APPROVED_SHA"],
             INV_RELEASE_APPROVED_SHA=os.environ["APPROVED_SHA"],INV_RELEASE_BACKUP_RECEIPT=str(d/"receipt.json"),
             INV_WORKSPACE_BACKUP_DIR=str(d))
    sp.run([sys.executable,"-I",Path(env["REPO"])/"tools/recover_pc3_data.py","--approve","up"],env=env,check=True)


def finish(d,stage,expected,remote):
    require(sha(d/"set.json")==expected and sha(d/"release.tar.age")==remote,"custody mismatch")
    meta=json.loads((d/"set.json").read_bytes())
    require(meta["sourceSha"]==os.environ["APPROVED_SHA"] and meta["stage"]==stage and stage in ("S4-new","S4-api","S4","S12"),"stage")
    if stage == "S4-api":
        api_files(d, meta)
    for f,h in meta["hashes"].items():
        require(sha(d/f)==h,"backup changed")
    require(snapshot(stage)==meta["state"],"freeze changed")
    receipt=dict(schemaVersion="role-release-backup:1",status="completed",stage="S4" if stage in ("S4-new","S4-api") else stage,
                 setSha256=expected,encryptedSha256=remote,sourceSha=meta["sourceSha"],database="saintvision",
                 postgresVolume=os.environ["INV_POSTGRES_VOLUME"],minioVolume=os.environ["INV_MINIO_VOLUME"],
                 workspaceData={t:dict(state="backed-up",archiveSha256=meta["hashes"][t+".tar"]) for t in TREES},
                 backupCompletedAt=dt.datetime.now(dt.timezone.utc).isoformat())
    if stage == "S4-api":
        receipt["mode"] = stage
    with (d/"receipt.json").open("x") as stream:
        json.dump(receipt,stream,sort_keys=True)
    approve(d)
    print("RELEASE_RECEIPT_OK",receipt["stage"],d/"receipt.json",sha(d/"receipt.json"))


def gate(d,pin):
    for name in ["receipt.json","set.json","release.tar.age","control.dump","minio.tar",*(t+".tar" for t in TREES)]:
        st=(d/name).lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_size and not st.st_mode&0o077,"missing or unsafe backup")
    require(sha(d/"receipt.json")==pin,"receipt pin")
    approve(d)
    r=json.loads((d/"receipt.json").read_bytes())
    require(r["stage"]=="S12" and sha(d/"set.json")==r["setSha256"] and sha(d/"release.tar.age")==r["encryptedSha256"],"S12 only")
    meta=json.loads((d/"set.json").read_bytes())
    require(meta["stage"]=="S12" and all(sha(d/f)==h for f,h in meta["hashes"].items()),"backup changed")
    print("S12_RECEIPT_ACCEPTED")


if __name__=="__main__":
    require(os.geteuid()==0,"root only")
    os.umask(0o077)
    action,path,*arguments=sys.argv[1:]
    folder=Path(path)
    private(folder)
    def interrupt(*_):
        raise SystemExit("interrupted")
    for sig in (signal.SIGHUP,signal.SIGTERM):
        signal.signal(sig,interrupt)
    try:
        {"copy":make,"recover":recover,"finish":finish,"gate":gate,"verify":verify_api}[action](folder,*arguments)
    except Exception as exc:
        sys.exit("release backup stopped: "+type(exc).__name__)
