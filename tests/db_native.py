import hashlib,json,os,secrets,subprocess,sys,time,uuid,pwd
from pathlib import Path
import psycopg
os.umask(0o077)
p=sys.executable
root=Path("/root/pgtrial")
root.mkdir()
pw=Path("/in/secret").read_text().strip()
stage="source"
def run(*args,ok=True,env=None,who=None,**kw):
    x=subprocess.run(args,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,user=who,**kw)
    if (x.returncode==0)!=ok:
        import re
        print(stage, "unexpected",x.returncode,re.findall(r"(?:[a-zA-Z][a-zA-Z0-9_]*(?:Error|Exception)|Stopped: \w+(?: \w+ \d+)?)",x.stderr.decode(errors='ignore'))[-3:],flush=True)
        raise RuntimeError(stage)
    return x.stdout
service=Path("/root/.pg_service.conf")
passwd=Path("/root/.pgpass")
service.write_text("[trial]\nhost=127.0.0.1\nport=35472\ndbname=saintvision\nuser=postgres\n")
passwd.write_text("127.0.0.1:*:*:postgres:"+pw+"\n")
tenant,epoch,op=map(str,(uuid.uuid4(),uuid.uuid4(),uuid.uuid4()))
c=psycopg.connect(service="trial",autocommit=True)
c.execute("""CREATE TABLE alembic_version(version_num text);
INSERT INTO alembic_version VALUES('0074_device_withdrawal');
CREATE SCHEMA inv; CREATE TABLE inv.control_epoch(singleton boolean,epoch text);
CREATE TABLE inv.nodes(tenant_id text,recovery_epoch text);
CREATE TABLE public.marker AS SELECT generate_series(1,5000) AS n;""")
c.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(epoch,))
c.execute("INSERT INTO inv.nodes VALUES(%s,%s)",(tenant,epoch))
files=["--service-file",str(service),"--pass-file",str(passwd)]
snap=[p,"tools/founding_snapshot.py","capture","--backup",str(root/"out"),
      "--service","trial","--tenant",tenant,"--epoch",epoch,*files]
stage="snapshot"
run(*snap,ok=False,who="nobody")
run(*snap)
archive=(root/"out/snapshot.dump").read_bytes()
print("snapshot capture and ordinary refusal passed",flush=True)
c.execute("""CREATE SCHEMA sv_transition;
CREATE TABLE sv_transition.operations(operation text,scope text,phase text,digest text,predecessor text);
CREATE TABLE sv_transition.fleet_foundings(operation text,scope text,approval bytea);
CREATE TABLE sv_transition.transition_closures(operation text,archive bytea);
CREATE TABLE inv.node_channels(node_id text,certificate_sha256 text,tenant_id text,
recovery_epoch text,enabled boolean,certificate_not_after timestamptz)""")
members={"node"+str(i):dict(id="nod_"+str(i)*26,leaf=str(i)*64,policy="0"*64) for i in range(1,6)}
raw=json.dumps(dict(purpose="saintvision/node-fleet-founding/v1",tenant=tenant,epoch=epoch,operation=op,
                    planDigest="1"*64,members=members),sort_keys=True,separators=(",",":")).encode()
sha=hashlib.sha256(raw).hexdigest()
scope=tenant+"/"+epoch
c.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,'complete',%s,NULL)",(op,scope,sha))
c.execute("INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,%s)",(op,scope,raw))
c.execute("INSERT INTO sv_transition.transition_closures VALUES(%s,%s)",(op,b"closed"))
for m in members.values():
    c.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,%s,true,now()+interval '1 day')",(m["id"],m["leaf"],tenant,epoch))
trust=Path("/etc/saintvision/node-transition-approval")
trust.mkdir(parents=True)
key=root/"age"
run("age-keygen","-o",str(key))
recipient=run("age-keygen","-y",str(key)).decode().strip()
(root/"doc").write_bytes(raw)
(trust/"founding-backup.json").write_text(json.dumps(dict(slot="node3",service="trial",approval=str(root/"doc"),approvalSHA256=sha,recipient=recipient)))
backup=[p,"tools/node_founding_backup.py","send",sha,"node3","db"]
stage="encrypted"
run(*backup,ok=False,who="nobody")
cipher=run(*backup)
second=run("age","-d","-i",str(key),input=cipher)
print("encrypted founding transfer passed",flush=True)

for db,payload in (("beforedb",archive),("afterdb",second)):
    c.execute("CREATE DATABASE "+db)
    Path("/out",db).write_bytes(payload)
c.close()
stage="migration"
fixture=Path("/tmp/account")
fixture.mkdir(mode=0o700)
sfile=fixture/"service"
sfile.write_text(service.read_text().replace("35472","35473").replace("saintvision","postgres"))
pf=fixture/"pass"
pf.write_text(passwd.read_text())
uid=pwd.getpwnam("nobody").pw_uid
for x in (sfile,pf,fixture):os.chown(x,uid,uid)
env=dict(os.environ,PGSERVICE="trial",PGPASSFILE=str(pf),PGSERVICEFILE=str(sfile),
         INV_MIGRATION_DSN="postgresql+psycopg://postgres@127.0.0.1:35473/postgres")
run(p,"-m","alembic","upgrade","0074_device_withdrawal",env=env,who="nobody")
for label,user,parent in (("ordinary","nobody",fixture),("owner",None,root)):
    stage="backup-"+label
    target=parent/"export"
    result=json.loads(run(p,"tools/pc3_restore.py","backup","--revision","0074_device_withdrawal",
                        "--directory",str(target),env=env,who=user))
    print(stage,"and restore_roles passed",flush=True)
    if user:
        import shutil
        shutil.copytree(target,"/out/transfer")
        Path("/out/pin").write_text(result["transferSha256"])

stage="transition"
run(p,"-m","alembic","upgrade","head",env=env,who="nobody")
with psycopg.connect(host="127.0.0.1",port=35473,user="postgres",dbname="postgres",autocommit=True) as con:
    con.execute("CREATE ROLE sv_transition_op LOGIN NOINHERIT")
    con.execute("GRANT CREATE ON DATABASE postgres TO sv_transition_op")
    con.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
    con.execute("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
for action in ("install","sync-reader"):
    run(p,"tools/install_transition_guards.py",action,"--ledger-owner","sv_transition_op",env=env,who="nobody")
roles=run("/usr/bin/pg_dumpall","--roles-only","--no-role-passwords","-l","postgres",env=env,who="nobody")
run("/usr/bin/psql","-X","-q","-v","ON_ERROR_STOP=1","-h","127.0.0.1","-p","35474","-U","postgres","-d","postgres",
    input=roles.replace(b"CREATE ROLE postgres;",b""))
for who in ("nobody",None):
    stage="drill-"+("ordinary" if who else "root")
    context=dict(env,INV_RECOVERY_SOURCE_DSN="service=trial",INV_RECOVERY_ADMIN_DSN="host=127.0.0.1 port=35474 user=postgres dbname=postgres")
    del context["PGSERVICE"]
    x=subprocess.run([p,"tools/recovery_drill.py","--json","--definer-profile","transition","--transition-operator","sv_transition_op"],env=context,user=who,capture_output=True)
    result=json.loads(x.stdout)
    print(stage,x.returncode,str(result.get("error","")).isidentifier() and str(result.get("error"))[:48], [k for k,v in result.items() if v is False],flush=True)
    assert x.returncode==0 and result["acceptance"]["passed"]
    print(stage,"passed",flush=True)
