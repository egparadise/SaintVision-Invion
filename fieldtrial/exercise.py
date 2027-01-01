import sys, os, subprocess as sp, re, shutil, shlex, hashlib, json, uuid, pexpect, psycopg
from pathlib import Path
assert os.getenv("GITHUB_ACTIONS")=="true" and os.environ["GITHUB_REF"]=="refs/heads/ci/codex/field-blocks-0091"
os.umask(0o077)
p=Path.home()/"field"
p.mkdir()
src=p/"checkout"
d=Path("fieldtrial").resolve()
sha=os.environ["GITHUB_SHA"]
py=sys.executable
image=sp.check_output(["docker","image","inspect","-f","{{.Id}}","postgres:16"],text=True).strip()
def digest(file):return hashlib.sha256(Path(file).read_bytes()).hexdigest()
pins=dict(COMMIT=sha,TREE=sp.check_output(["git","rev-parse","HEAD^{tree}"],text=True).strip(),RELEASE_BRANCH="ci/codex/field-blocks-0091",PC3_RESTORE_SHA256=digest("tools/pc3_restore.py"),RECOVERY_DRILL_SHA256=digest("tools/recovery_drill.py"))
def fill(k,*args):
    it=iter(args)
    s=(d/(k+".sh")).read_text().replace("/opt/saintvision/venv/bin/python",py)
    for a,b in pins.items():s=s.replace("{{C19_"+a+"}}",b)
    s=re.sub(r"'<[^'\n]+>'",lambda m:shlex.quote(str(next(it))),s)
    assert not list(it)
    return s
bad=[]
def block(k,*args,target=None,root=False,negative=False):
    print("BLOCK",k)
    cmd=fill("T0")+"\n"+fill("T1",Path.cwd(),sha,p)+"\n"+fill(k,*args)
    argv=["bash","-c",cmd]
    if root:argv=["sudo",*argv]
    if target:
        proc=pexpect.spawn(argv[0],argv[1:],encoding="utf8",timeout=600)
        proc.logfile_read=sys.stdout
        if proc.expect([r"(\d{4}): ",pexpect.EOF])==0:
            proc.sendline(target+" "+proc.match.group(1))
            proc.expect(pexpect.EOF)
        proc.close()
        rc=proc.exitstatus
        out=""
    else:
        proc=sp.run(argv,text=True,stdout=sp.PIPE,env={a:b for a,b in os.environ.items() if k!="51a" or not a.startswith("PG")})
        rc,out=proc.returncode,proc.stdout
        print(out)
    print("RESULT",k,rc)
    if (rc==0)==negative:bad.append(k)
    return out
sf,pf=p/"service",p/"pass"
sf.write_text("[trial]\nhost=127.0.0.1\nport=55432\ndbname=saintvision\nuser=postgres\n")
pf.write_text("127.0.0.1:55432:*:postgres:fixture\n")
os.environ.update(PGSERVICEFILE=str(sf),PGPASSFILE=str(pf),PGSERVICE="trial")
svc=["trial",sf,pf]
block("134",src)
tenant,epoch=str(uuid.uuid4()),str(uuid.uuid4())
user="usr_"+"2"*26
owner="sv_transition_op"
def sql(q,args=()):
    with psycopg.connect("") as c:c.execute(q,args)
def upgrade(x):sp.run([py,"-m","alembic","upgrade",x],check=True)
def pair(n,label=""):
    b=p/(n+label)
    mode=["no-ledger"] if n=="55" else []
    a=[src,*svc,py,b,owner] if n=="51" else [*mode,*svc,"",src,py,b]
    out=block(n+"a",*a)
    pin=re.search(r'transferSha256[" :\t=]+([0-9a-f]{64})',out)
    if not pin:return
    pin=pin[1]
    copy=p/(n+label+"copy")
    shutil.copytree(b,copy)
    args=[src,py,copy,image,pin,owner] if n=="51" else [*mode,pin,image,py,"",src,copy]
    block(n+"b",p,sha,*args)
    return b,pin
upgrade("0074_device_withdrawal")
sql("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
sql("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
sql("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'trial','Trial')",(tenant,))
sql("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,'test','Test')",(tenant,user))
sql("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(tenant,"nod_"+"8"*26,epoch))
with psycopg.connect("") as db:
    db.execute("CREATE TABLE public.field_payload(id bigint primary key, payload bytea not null)")
    with db.cursor().copy("COPY public.field_payload FROM STDIN (FORMAT binary)") as cp:
        cp.set_types(["int8","bytea"])
        for i in range(3020):
            cp.write_row((i,os.urandom(7000)))
    print("source bytes",db.execute("select pg_database_size(current_database())").fetchone())
rc=sp.run(["sudo","env","PYTHONDONTWRITEBYTECODE=1","PYTHONPATH="+os.environ["PYTHONPATH"],"PATH="+os.environ["PATH"],"GIT_CONFIG_COUNT=1","GIT_CONFIG_KEY_0=safe.directory","GIT_CONFIG_VALUE_0="+str(Path.cwd()),"GIT_OPTIONAL_LOCKS=0","GITHUB_ACTIONS=true",py,"-Bu","tests/pg_founding_snapshot.py"]).returncode
if rc:bad.append("snapshot")
pair("54")
upgrade("head")
pair("55")
sql("CREATE ROLE sv_transition_op LOGIN NOINHERIT")
sql("GRANT CREATE ON DATABASE saintvision TO sv_transition_op")
sp.run([py,"tools/install_transition_guards.py","install","--ledger-owner",owner],check=True)
from uuid import uuid4
sys.path.insert(0,"tests")
import single_operator_db as fixture
def h(n):return str(n)*64
with psycopg.connect("") as db:
    db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(tenant,"nod_"+"9"*26,epoch))
    actor, person, kill, req = (str(uuid4()) for _ in range(4))
    assert fixture.enable_single(db, tenant, actor, person) == 1
    db.execute(
        """INSERT INTO inv.containment_approvals(tenant_id,approval_id,key,requester_id,requester_person_id,
        operation,expected_version,gate_version,recovery_epoch,reason_code,content_digest,request_hash,expires_at)
        VALUES(%s,%s,%s,%s,%s,'kill',0,0,%s,'incident',%s,%s,now()+interval '5 minutes')""",
        (tenant, kill, kill, actor, person, epoch, h(1), h(2)),
    )
    ticket = db.execute(
        "SELECT request_id FROM inv.open_single_request(%s,'containment',%s)", (tenant, kill)
    ).fetchone()[0]
    db.execute(
        "SELECT * FROM inv.decide_single_request(%s,%s,'protective',%s,%s,NULL,NULL,NULL,NULL)",
        (tenant, ticket, h(1), actor),
    )
    db.execute("UPDATE inv.containment_approvals SET status='approved' WHERE approval_id=%s", (kill,))
    db.execute(
        """INSERT INTO inv.containment_requests
        (tenant_id,operation,key,request_id,subject_id,reason_code,request_hash,response)
        VALUES(%s,'kill',%s,%s,%s,'incident',%s,jsonb_build_object('approvalId',%s::text))""",
        (tenant, req, req, actor, h(2), kill),
    )
    db.execute(
        "UPDATE inv.containment_approvals SET status='consumed',consumed_request_id=%s WHERE approval_id=%s",
        (req, kill),
    )
    db.execute(
        "UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s", (tenant,)
    )


sql("CREATE ROLE field_runtime LOGIN IN ROLE inv_app")
for n in ["control-plane","worker","observer"]:
    sp.run(["docker","run","--name","saintvision-"+n,image,"true"],check=True)
sp.run(["docker","run","-d","--name","saintvision-minio",image,"sleep","3600"],check=True)
trust=Path("/etc/saintvision/node-transition-approval")
sp.run(["sudo",py,"-B","fieldtrial/writer.py","disposable","setup"],check=True)
out=block("136b",tenant,trust,trust/"out",root=True)
if "136b" not in bad:
    sp.run(["sudo",py,"-B","fieldtrial/writer.py","disposable","sign"],check=True)
    block("136d",tenant,epoch,trust/"out",re.search(r"capture OK ([0-9a-f]{64})",out)[1],root=True)
import node_fleet_founding as fleet
from node_founding_approval import PURPOSE
op=str(uuid4())
def parameters(pair):
    return [*svc,owner,epoch,op,*pair,d/"begin_rollback.py",py,src]
s8=pair("51","early")
assert s8
block("137a",*parameters(s8),negative=True)
with psycopg.connect("") as db:
    fixture.tenant_scope(db,tenant)
    rows=fleet.snapshot(db,tenant)
    common=dict(tenant=tenant,epoch=epoch,operation=op,approvalMode="single-operator",approvalModeVersion=1)
    plan=fleet.canonical(dict(common,purpose="issue"))
    doc=dict(common,purpose=PURPOSE,legacy=fleet.pins(rows),predecessor=None,members={},
             planDigest=hashlib.sha256(plan).hexdigest(),caDigest=h(1),controlCertificate=h(2),
             controlSpki=h(3),signerSpki=h(4),backupDigest=h(5),restoreReceiptDigest=h(6),
             provenanceDigest=h(7),searchDigest=h(8))
    raw=fleet.canonical(doc)
    for purpose,body in [("leaf-issuance",plan),("founding-begin",raw)]:
        request,checksum=db.execute("SELECT request_id,sha256 FROM inv.register_single_document(%s,%s,%s,%s)",(tenant,purpose,op,body)).fetchone()
        fixture.pass_wait(db,tenant,request)
        fixture.approve_single(db,tenant,request)
        if purpose=="leaf-issuance":
            db.execute("SELECT * FROM inv.consume_single_document(%s,%s,%s,%s,%s)",(tenant,purpose,op,checksum,checksum))
result=pair("51")
assert result
params=parameters(result)
block("137a",*params)
block("137b",*params,target="saintvision",negative=True)
with psycopg.connect("") as db:
    fixture.tenant_scope(db,tenant)
    db.execute("SELECT * FROM inv.consume_single_document(%s,%s,%s,%s,%s)",(tenant,"founding-begin",op,checksum,op))
    db.execute("SELECT set_config('sv.transition_operation',%s,true)",(op,))
    fleet.begin(db,doc,raw,b"{}",rows)
block("137a",*params,negative=True)
block("137b",*parameters(s8),target="saintvision",negative=True)
block("137b",*params,target="saintvision")
def check_begin(n):
    with psycopg.connect("") as db:
        assert db.execute("SELECT count(*) FROM sv_transition.fleet_foundings").fetchone()==(n,)
        assert db.execute("SELECT count(*) FROM inv.single_uses WHERE ref=%s",("founding-begin/"+op,)).fetchone()==(n,)
check_begin(0)
row=json.loads(next(p.glob("*/begin-rollback.json")).read_text())
block("137c",row["preserved"],row["preservedConnectionLimit"],d/"rollback-01b1-swapback.sh",target=row["preserved"])
check_begin(1)
print("rollback checked: original prepared and consumption restored")
block("58",*svc,owner,image,tenant,user,src,target="saintvision")
print("failed",bad)
assert not bad
