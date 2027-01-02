"""Disposable GitHub-hosted PC3. Real PG16 and PTY, synthetic S3 inputs."""
from pathlib import Path
import os,sys,hashlib,json,subprocess,signal,io,re,contextlib
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
assert os.geteuid()==0 and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_REF"] =="refs/heads/ci/codex/s4-pg"
base=Path(__file__).resolve().parent
product=Path("/root/s4-product")
os.chdir(product)
os.umask(0o077)
private=Path("/root/s4-cut-only")
private.mkdir()
def digest(raw):return hashlib.sha256(raw).hexdigest()
def put(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=value if isinstance(value,bytes) else json.dumps(value).encode()
    with path.open("xb") as f:f.write(data)
    return digest(data)
def code(n):
    raw=(base/f"{n}.1").read_bytes()
    assert digest(raw)==json.loads((base/"pins.json").read_bytes())[f"{n}.1"]
    return raw.decode().split("<<'PY'\n")[1].split("\nPY\n")[0]
rev="825de23c349467ee959921bf426ded0194bdb7a8"
os.environ.update(PRIVATE=str(private),REPO=str(product),PYTHON_BIN=sys.executable,APPROVED_SHA=rev,INV_PROVISION_DSN="fixture")
sys.path.insert(0,str(product/"tools"))
import node_founding_backup, psycopg
tenant,op,person,epoch=[str(uuid4()) for _ in range(4)]
trust=Path("/etc/saintvision/node-transition-approval")
state=trust.parent/"founding-server"
uid="usr_"+"0"*26
args={k:"1"*64 for k in re.findall(r"^([A-Z0-9_]+)='<",(base/"296.1").read_text(),re.M)}
for name in ["NEW_ENV","OLD_API","SPACE_RECORD","CP_FILE","FROZEN_DIR","DIR","RECEIPT"]:args[name]=str(private/name)
args.update(MOVE_SYSTEM="88",MOVE_OID="99",TEMP_OPERATION=op,SCREEN_KEY_PIN="SHA256:"+"Z"*43,
 MANIFEST_SHA256=put(Path("/root/c19-inputs/candidate/candidate.json"),dict(sourceSha=rev,alembicVersion="0091_single_operator_approval",controlEpoch=epoch,services={n:dict(imageId="sha256:"+"1"*64) for n in ("control-plane","worker","observer")})),
 LISTEN_PIN=digest(json.dumps([["*:22",["sshd"]]]).encode()),
 OLD_API_PIN=put(private/"OLD_API",dict(identity=dict(tenant_id=tenant,issuer="https://example.invalid/login"))),
 INSTALL_PIN=put(trust/"issuance/bootstrap"/tenant/"installation.json",dict(epoch=epoch,systemIdentifier="88",tenant=tenant)),
 TEMP_PIN=put(trust/"founding"/op/"plan.json",dict(operation=op,tenant=tenant,epoch=epoch,requester=person)),
 HISTORY_PIN=put(trust.parent/"handover/history-issued/history.json",dict(history=[dict(request={"slot":"CP"},result="done")])),
 ENV_PIN="later",SPACE_PIN=put(private/"SPACE_RECORD",{}),CP_PIN=put(private/"CP_FILE",b"cp"),FROZEN_PIN=put(private/"FROZEN_DIR/manifest.json",{}))

import pexpect,secrets,time
sys.path.insert(0,str(base))
from preparation import render
def cmd(*a,**kw):
    return subprocess.run(a,capture_output=True,text=True,check=True,timeout=180,**kw).stdout.strip()
assert cmd("git","rev-parse","HEAD")==rev
word=secrets.token_hex(32)
env=dict(os.environ,POSTGRES_DB="saintvision",POSTGRES_PASSWORD=word)
box=cmd("docker","run","-d","--name","saintvision-postgres","-e","POSTGRES_PASSWORD","-e","POSTGRES_DB","-p","127.0.0.1:5432:5432","-v","s4data:/var/lib/postgresql/data","postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084",env=env)
for _ in range(60):
    if subprocess.run(["docker","exec",box,"pg_isready","-h","127.0.0.1","-U","postgres","-d","saintvision"],capture_output=True).returncode==0:break
    time.sleep(1)
else:raise SystemExit("PG readiness")
facts=private/"data-services.json"
pin=put(facts,dict(postgres=dict(volume="s4data",container=box,image=cmd("docker","inspect","-f","{{.Image}}",box)),project="fixture"))
args["ENV_PIN"]=put(private/"server.env",("INV_RELEASE_COMPOSE_PROJECT=fixture\nINV_POSTGRES_VOLUME=s4data\nPOSTGRES_PASSWORD="+word+"\n").encode())
args["NEW_ENV"]=str(private/"server.env")
header=(base/"T0.1").read_text()+"\n"+render((base/"T1.1").read_text(),REPO=product,PRIVATE=private,APPROVED_SHA=rev)+"\n"
def paste(n,marker,inputs=(),refusal=False,**values):
    source=(base/(str(n)+".1")).read_text()
    assert digest(source.encode())==json.loads((base/"pins.json").read_bytes())[str(n)+".1"]
    source=source.replace("{{C19_INSTALL_GUARDS_SHA256}}",digest(Path("tools/install_transition_guards.py").read_bytes()))
    path=private/("trial-"+str(uuid4()))
    put(path,(header+render(source,**values)).encode())
    print("RUN",n,flush=True)
    child=pexpect.spawn("/bin/bash",[str(path)],encoding="utf8",echo=False,timeout=150)
    text=""
    for prompt,answer in inputs:
        ix=child.expect([prompt,pexpect.EOF])
        text+=child.before
        if ix:break
        child.sendline(answer(child.match) if callable(answer) else answer)
    if not child.eof():
        child.expect(pexpect.EOF)
        text+=child.before
    child.close()
    if not (marker in text and (child.exitstatus!=0 if refusal else child.exitstatus==0)):
        print("REFUSAL_CLASS",n,child.exitstatus,re.findall("(?m)^STOP ([A-Za-z0-9_-]+)",text),flush=True)
        raise SystemExit(1)
    assert word not in text
    print("EXPECTED_REFUSAL" if refusal else "PASS",n,flush=True)
    return text
def access(step,ledger="none"):
    paste(256,"INSTALL_DB_"+("OPEN" if step=="open" else "CLOSED"),STEP=step,LEDGER=ledger,WHO="none",OUT=private,PIN=pin)
def migrate(v):
    url=(private/"migrate").read_text() if v=="0091" else "postgresql+psycopg://postgres@127.0.0.1:5432/saintvision?passfile=/run/sv-install-db/pass"
    cmd(sys.executable,"-B","-m","alembic","upgrade",v,env=dict(os.environ,INV_MIGRATION_DSN=url,INV_MIGRATION_CHECK_ROLES="1" if v=="0091" else "0"))
    print("MIGRATION_OK",v,flush=True)
access("open")
migrate("0074")
# Reuse the existing synthetic data fixture without the legacy-only logins.
seed={}
exec((base/"seed.py").read_text().split('  c.execute("create role prior_api')[0],seed)
with psycopg.connect("host=127.0.0.1 user=postgres dbname=saintvision passfile=/run/sv-install-db/pass") as db:
    seed["seed"](db,tenant,epoch,"nod_"+"1"*26)
    args["MOVE_SYSTEM"],args["MOVE_OID"]=db.execute("SELECT system_identifier::text,oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()").fetchone()
grant=trust/"issuance/bootstrap"/tenant/"installation.json"
grant.write_bytes(json.dumps(dict(epoch=epoch,systemIdentifier=args["MOVE_SYSTEM"],tenant=tenant)).encode())
args["INSTALL_PIN"]=digest(grant.read_bytes())
access("close")
(state/"public").mkdir(mode=0o700,parents=True)
for n in ("control-key.pem","signer-key.pem","signer.pub"):put(state/n,b"fixture")
paste(256,"ADMIN_DSN_PLACED",STEP="state",LEDGER="none",WHO="none",OUT=private,PIN=pin)
empty=dict(SERVICE="none",SERVICE_FILE="none",PASS_FILE="none")
common=dict(STATE=state,TENANT=tenant,EPOCH=epoch)
paste(180,"ADMIN_DSN 계정=postgres",STEP="read",OWNER="none",BEFORE="none",**common,**empty)
put(state/"operator.id",(uid+"\n").encode())
put(state/"requester.uuid",(person+"\n").encode())
access("open")
args["LISTEN_PIN"],=re.findall(r"LISTEN_PIN ([a-f0-9]{64})",paste(295,"LISTEN_PIN"))
for _ in range(2):paste(296,"CARD_READY",[("MAKE 입력: ","MAKE")],**args)
migrate("0091")
access("close")
access("open")
owner="trial_founding"
paste(138,"FOUNDING_TABLES_INSTALLED",[(r"번호 ([0-9]{4}): ",lambda m:"saintvision "+m[1])],SERVICE="sv_install",SERVICE_FILE="/run/sv-install-db/service.conf",PASS_FILE="/run/sv-install-db/pass",OWNER=owner)
card=digest((private/"candidate.card").read_bytes())
for n in (297,298,299):paste(n,"STOP CARD_PIN",refusal=True,CARD_PIN="0"*64)
for _ in range(2):
    paste(297,"TRANSITION_RIGHTS_OK",[("창설 표 계정 입력: ",owner)],CARD_PIN=card)
    paste(298,"TRANSITION_PROFILE_OK",CARD_PIN=card)
paste(180,"FOUNDING_LOGIN_OK",[(r"번호 ([0-9]{4}): ",lambda m:owner+" "+m[1])],STEP="swap",OWNER=owner,BEFORE=digest((state/"admin.dsn").read_bytes()),SERVICE="sv_install",SERVICE_FILE="/run/sv-install-db/service.conf",PASS_FILE="/run/sv-install-db/pass",**common)
paste(180,"FOUNDING_LOGIN_OK",STEP="check",OWNER=owner,BEFORE="none",**common,**empty)
access("close")
access("open",owner)
for name,content,reason in (("operator.id","usr_"+"1"*26,"account"),("requester.uuid",str(uuid4()),"requester")):
    f=state/name
    prior=f.read_bytes()
    f.write_bytes((content+"\n").encode())
    paste(299,"STOP "+reason,refusal=True,CARD_PIN=card)
    f.write_bytes(prior)
paste(299,"STOP cancel",[("사용자 번호 입력: ","decline")],True,CARD_PIN=card)
for i in range(2):
    out=paste(299,"OPERATOR_GRANTS_OK",[("사용자 번호 입력: ",uid)]*(3 if not i else 0),CARD_PIN=card)
    assert out.count("GRANT_OK ")==3
    assert out.count("CONTAINMENT_NEEDS_TWO_OTHER_APPROVERS")==2+i
    print("EXPECTED_WARNINGS",2+i)
access("close")
assert not Path("/run/sv-install-db").exists()
print("S4_REAL_PG_OK SYNTHETIC_INPUTS NB180_INCLUDED NO_NB229D")
