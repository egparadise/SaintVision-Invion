"""Read-only 01b gate. No settings, credentials or database names on stdout."""
import hashlib, json, os, re, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlsplit

def need(ok, field):
    if not ok:
        raise SystemExit("STOP 01b " + field)

def sha(p):
    need(p.is_file() and not p.is_symlink(), "file")
    return hashlib.sha256(p.read_bytes()).hexdigest()

def config(home, origin, issuer):
    api, worker = [json.loads((home/name).read_bytes()) for name in ("api.json","worker.json")]
    identity=api["identity"]
    need(api.get("business") is True, "business")
    space=api.get("workspace")
    mode=os.environ["SPACE"]
    need((mode=="keep" and isinstance(space,dict) and space) or (mode=="later" and "workspace" not in api), "workspace")
    need(worker["renewal"]["keyFiles"] and worker["renewal"]["profileVersions"] and worker["renewal"]["policyVersions"],"worker renewal")
    need(identity["tenant_id"]==worker["tenantId"],"tenant")
    need(identity["audience"]=="sv-api" and isinstance(identity["client_ids"],list)
         and "sv-portal" in identity["client_ids"] and "sv-approval" not in identity["client_ids"],"login")
    need(issuer.startswith("https://") and issuer==identity["issuer"],"issuer")
    login=api["approvalLogin"]
    need(origin.startswith("https://") and urlsplit(origin).netloc and origin=="https://"+urlsplit(origin).netloc
         and origin==login["portalOrigin"] and isinstance(api["allowedOrigins"],list)
         and origin in api["allowedOrigins"],"portal")
    def key(name):
        p=Path(name)
        need(p.parent==Path("/run/saintvision"),"mount")
        file=home/p.name
        need(sha(file) and file.stat().st_size>0,"key")
        return file
    trust=json.loads(key(identity["jwks_file"]).read_bytes())
    need(trust["issuer"]==issuer and trust["keys"] and time.time()+3600<trust["expiresAt"]<=time.time()+604800,"JWKS")
    from cryptography.hazmat.primitives.serialization import load_pem_private_key, Encoding, PublicFormat
    def public(file):
        return load_pem_private_key(file.read_bytes(),None).public_key().public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)
    receipt=public(key(login["receiptKeyFile"]))
    for target in ([space,*space.get("destinations",[])] if space else []):
        need(receipt!=public(key(target["signingKeyFile"])),"separate signing keys")
        need(target["profile"]["version"] in worker["renewal"]["profileVersions"] and
             target["policyVersion"] in worker["renewal"]["policyVersions"],"worker")
    need(("objectStore" in (api.get("configurationReadiness") or {})) != ("outputRoot" in worker),"storage")

def previous(env):
    # Observe current mounts before stopping, and recheck the same source before migration.
    old=Path(env["OLD_ENV"])
    need(old.is_file() and not old.is_symlink() and old.stat().st_uid==os.geteuid() and old.stat().st_mode&0o777==0o600,"old env")
    text=old.read_text(encoding="utf8")
    mounts=[]
    for service,key,root in (("control-plane","INV_CONFIG_VOLUME","/run/saintvision"),("worker","INV_WORKER_CONFIG_VOLUME","/run/saintvision-worker")):
        data=json.loads(subprocess.check_output(["docker","inspect","--format","{{json .Mounts}}","saintvision-"+service],text=True))
        mounts.extend((service,m) for m in data)
        declared,=re.findall(r"(?m)^(?:export )?"+key+r"=(['\"]?)([a-z][a-z0-9_-]{2,90})\1[ \t]*$",text)
        need(len(re.findall(r"(?m)^\s*(?:export\s+)?"+key+"=",text))==1,"duplicate prior volume")
        mount,=[m for m in data if m["Destination"]==root]
        need(mount["Type"]=="volume" and mount["Name"]==declared[1],"prior volume "+service)
        if service=="control-plane": volume=declared[1]
    code="import json,pathlib; p=pathlib.Path('/old/api.json'); assert not p.is_symlink(); a=json.loads(p.read_bytes()); assert isinstance(a,dict); print('keep' if 'workspace' in a else 'later')"
    actual=subprocess.check_output(["docker","run","--rm","--pull=never","--read-only","--network","none","--user","65532:65532","--mount","type=volume,source="+volume+",target=/old,readonly,volume-nocopy","--entrypoint","python",env["CONTROL_PLANE_ID"],"-IBc",code],text=True,timeout=30).strip()
    need(actual==env["SPACE"] and actual in ("keep","later"),"S0 workspace")
    if actual=="later":
        for service,m in mounts:
            target=Path(m["Destination"])
            base=Path("/var/lib/saintvision")
            if target.is_relative_to(base) or base.is_relative_to(target):
                names=("objects",) if service=="worker" else ("working","objects","restore")
                need(m["Type"]=="bind" and m["Source"]==str(target) and target.parent==base and target.name in names,"unknown storage")
        for k in ("working","objects","restore"):
            path=Path("/var/lib/saintvision")/k
            need(not path.is_symlink() and not path.parent.is_symlink() and (not os.path.lexists(path) or (path.is_dir() and not any(path.iterdir()))),"existing workspace data")
        if env["S4_PHASE"]!="pins":
            import tarfile
            receipt=Path(env["RECEIPT"])
            entries=json.loads(receipt.read_bytes())["workspaceData"]
            for name in ("working","objects","restore"):
                file=receipt.parent/(name+".tar")
                need(entries[name]==dict(state="backed-up",archiveSha256=sha(file)),"archive receipt")
                with tarfile.open(file,"r:") as tar:
                    member,=tar.getmembers()
                    need(member.isdir() and member.name==name,"nonempty workspace archive")
    print("S0_WORKSPACE",actual)

def gate():
    env=os.environ
    def read(*cmd):
        return subprocess.check_output(cmd,text=True,stderr=subprocess.DEVNULL).strip()
    revision=env["APPROVED_SHA"]
    need(re.fullmatch("[0-9a-f]{40}",revision) and read("git","rev-parse","HEAD")==revision,"commit")
    need(not read("git","status","--porcelain","--untracked-files=all"),"checkout")
    migration,=Path("migrations/versions").glob("0091*.py")
    need(sha(migration)=="43c39fbd173f007c14b9603d5840d2ac05f3b95977f813a20f3a5facc8433306","revision")
    sys.path.insert(0,str(Path.cwd()/"tools"))
    import role_release_manifest as r
    path=Path(env["CANDIDATE"])
    need(sha(path)==env["MANIFEST_SHA256"],"manifest")
    m=r._manifest(path)
    project=env["INV_RELEASE_COMPOSE_PROJECT"]
    need(set(m["services"])==r.CANDIDATE and m["sourceSha"]==revision and
         m["controlEpoch"]==env["INV_RECOVERY_EPOCH"] and m["composeProject"]==project and
         m["alembicVersion"]=="0091_single_operator_approval","candidate-five")
    for name,s in m["services"].items():
        tag={"minio":env["INV_MINIO_IMAGE"],"postgres":"postgres:16-alpine"}.get(name,project+"-"+name)
        need(read("docker","image","inspect","--format","{{.Id}}",tag)==s["imageId"],name)
        if name in r.PRODUCT:
            need(env[name.upper().replace("-","_")+"_ID"]==s["imageId"] and
                 read("docker","image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',tag)==revision,name+" revision")
    need(m["services"]["minio"]["repoDigest"]==env["INV_MINIO_IMAGE"],"minio")
    for entry in m["configFiles"].values():
        need(sha(Path(entry["path"]))==entry["sha256"],"config pin")
    if env["S4_PHASE"] in ("pins","ready","upgrade","start"): previous(env)
    if sys.argv[1]=="ready":
        config(Path(env["DIR"]),env["ORIGIN"],env["ISSUER"])
        from sqlalchemy.engine import make_url
        a,b=[make_url(env["INV_"+key+"_DSN"]) for key in ("RUNTIME","BUSINESS")]
        need(a.username and b.username and a.username!=b.username and b.drivername=="postgresql+psycopg"
             and (a.host,a.port,a.database,a.query)==(b.host,b.port,b.database,b.query),"database separation")
    else:
        need(sys.argv[1]=="pins","phase")
    print("01B_CHECK_OK",sys.argv[1])
if __name__=="__main__":
    try:
        gate()
    except Exception as exc:
        raise SystemExit("STOP 01b "+type(exc).__name__) from None
