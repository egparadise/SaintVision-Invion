"""Disposable fixture, before old records are approved. The old API serves its own /readyz."""
import json,os,secrets,time
from pathlib import Path
from continuity import require

def start(c):
    from job_channels import hosted
    from db_stages import cmd,docker,pin,write
    from psycopg import sql
    hosted()
    old=c["legacy_repo"]
    require(cmd("git","-C",old,"rev-parse","HEAD")=="96afd799d49717fd40e4ddabd538d82accbe1958","legacy product")
    require("old_runs_pin" not in c and c["legacy_db"]==docker("inspect","-f","{{.Id}}","fixture-old-db"),"fixture only")
    require(c["old_api_pin"]==pin(c["old_api"]),"old config changed")
    doc=json.loads(c["old_api"].read_bytes())
    root=c["legacy_root"]
    kit=root/"config"
    kit.mkdir(mode=0o700)
    raw=root/"issuer.json"
    write(raw,cmd("curl","-fsS","--noproxy","*","--resolve","login.test:443:"+c["fixture_login_address"],"--cacert",c["login_ca"],c["issuer"]+"/protocol/openid-connect/certs"))
    cmd(c["python"],old/"tools/make_oidc_trust_bundle.py","--issuer",c["issuer"],"--jwks-file",raw,"--output",kit/"jwks.json")
    cmd("openssl","genpkey","-algorithm","ED25519","-out",kit/"signer.pem")
    cmd("openssl","req","-x509","-newkey","rsa:3072","-nodes","-days","3","-subj","/CN=trial-old","-keyout",kit/"tls-key.pem","-out",kit/"tls.pem")
    cfg="/run/saintvision/"
    doc["identity"]["jwks_file"]=cfg+"jwks.json"
    doc["workspace"].update(workingRoot="/working",snapshotObjectRoot="/objects",restoreRoot="/restore",
        resources={"cpu":"res_"+"1"*26,"memory":"res_"+"2"*26},
        profile=dict(version="old-1",images=["sha256:"+"a"*64],executables=["/usr/local/bin/python"]),
        policyVersion="old-1",signingKeyFile=cfg+"signer.pem",
        tls=dict(ca_file=cfg+"tls.pem",certificate_file=cfg+"tls.pem",key_file=cfg+"tls-key.pem"))
    content=json.dumps(doc)
    write(kit/"api.json",content)
    c["old_api"]=root/"active-api.json"
    write(c["old_api"],content)
    c["old_api_pin"]=pin(c["old_api"])
    for p in kit.iterdir():
        p.chmod(0o600)
        os.chown(p,65532,65532)
    os.chown(kit,65532,65532)
    mounts=["-v",str(kit)+":"+cfg.rstrip("/")+":ro"]
    for path in c["legacy_folders"]:
        require(path.parent==root and path.name in ("working","objects","restore") and not any(path.iterdir()),"legacy folders")
        os.chown(path,65532,65532)
        mounts+=["-v",str(path)+":/"+path.name]
    docker("build","-q","-t","trial-old-api","-f",old/"deploy/Dockerfile.backend",old)
    with c["connect"]["old"]() as db:
        require(db.execute("select current_database(),version_num from alembic_version").fetchall()==[("sample","0068_first_workspace_intent")],"legacy only")
        auth={}
        for role in ("prior_api","prior_biz"):
            auth[role]=secrets.token_hex(32)
            db.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role),sql.Literal(auth[role])))
    env=dict(os.environ,INV_RECOVERY_EPOCH=c["epoch"],INV_API_CONFIG=cfg+"api.json",
             INV_RUNTIME_DSN="host=127.0.0.1 port=25434 dbname=sample user=prior_api password="+auth["prior_api"],
             INV_BUSINESS_DSN="postgresql+psycopg://prior_biz:"+auth["prior_biz"]+"@127.0.0.1:25434/sample")
    box=docker("run","-d","--network","host","--restart","unless-stopped","--name","fixture-old-api",*mounts,
        "-e","INV_RUNTIME_DSN","-e","INV_BUSINESS_DSN","-e","INV_RECOVERY_EPOCH","-e","INV_API_CONFIG",
        "trial-old-api","uvicorn","saintvision.server:create_app","--factory","--no-proxy-headers","--no-access-log",
        "--host","127.0.0.1","--port","8080",env=env)
    c["old_ready"]="http://127.0.0.1:8080/readyz"
    for _ in range(60):
        require(docker("inspect","-f","{{.RestartCount}}",box)=="0","legacy restart")
        try: response=json.loads(cmd("curl","--noproxy","*","-fsS","--max-time","3",c["old_ready"]))
        except Exception:
            time.sleep(1)
            continue
        require(response.get("status")=="ready" and response.get("workspaceAdmission")=="configured","old readiness")
        return box
    raise RuntimeError("old API not ready")
