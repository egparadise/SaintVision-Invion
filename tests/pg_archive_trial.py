import os, secrets, subprocess, sys, time, json, hashlib, uuid, signal, shutil
from pathlib import Path
import psycopg
os.umask(0o077)
pin=Path("tests/public_pg_pin").read_text().strip()
image="postgres@"+pin
def run(*cmd,ok=True,**kw):
    x=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**kw)
    assert (x.returncode==0)==ok, (str(cmd[0]),x.returncode)
    return x.stdout
def docker(*a,**kw):return run("/usr/bin/docker",*a,**kw)
install=[sys.executable,"-ISB","tests/install_pg16.py"]
wrong="sha256:"+"0"*64
run(*install,pin,wrong,"preview",ok=False)
run(*install,wrong,wrong,"preview",ok=False)
digest=run(*install,pin,pin,"preview").decode().split()[1]
run(*install,pin,pin,digest)
run(*install,pin,pin,digest,ok=False)
run("/usr/bin/pg_dump","--help",ok=False)
print("image absent, pin mismatch, approved install, duplicate refusal and argument filter passed",flush=True)
base=Path("/root/pgtrial")
base.mkdir()
pw=secrets.token_urlsafe(36)
secret=base/"secret"
secret.write_text(pw)
port="35472"
docker("run","--rm","-d","--pull=never","--name","pg-source","-p","127.0.0.1:"+port+":5432",
       "--mount","type=bind,src="+str(secret)+",dst=/run/secret,readonly","-e","POSTGRES_PASSWORD_FILE=/run/secret",
       "-e","POSTGRES_DB=saintvision",image)
def connect(database="saintvision"):
    return psycopg.connect(dbname=database,host="127.0.0.1",port=port,user="postgres",password=pw,autocommit=True)
for _ in range(60):
    try:
        c=connect()
        break
    except psycopg.Error: time.sleep(.5)
else: raise RuntimeError("database startup")
service=Path("/root/.pg_service.conf")
passwd=Path("/root/.pgpass")
assert not service.exists() and not passwd.exists()
service.write_text("[trial]\nhost=127.0.0.1\nport="+port+"\ndbname=saintvision\nuser=postgres\n")
passwd.write_text("127.0.0.1:"+port+":*:postgres:"+pw+"\n")
tenant,epoch,op=map(str,(uuid.uuid4(),uuid.uuid4(),uuid.uuid4()))
c.execute("""CREATE TABLE alembic_version(version_num text);
INSERT INTO alembic_version VALUES('0074_device_withdrawal');
CREATE SCHEMA inv; CREATE TABLE inv.control_epoch(singleton boolean,epoch text);
CREATE TABLE inv.nodes(tenant_id text,recovery_epoch text);
CREATE TABLE public.marker AS SELECT generate_series(1,5000) AS n;""")
c.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(epoch,))
c.execute("INSERT INTO inv.nodes VALUES(%s,%s)",(tenant,epoch))
files=["--service-file",str(service),"--pass-file",str(passwd)]
snap=[sys.executable,"tools/founding_snapshot.py","capture","--backup",str(base/"out"),
      "--service","trial","--tenant",tenant,"--epoch",epoch,*files]
passwd.chmod(0o644)
run(*snap,ok=False)
passwd.chmod(0o600)
run(*snap)
archive=(base/"out/snapshot.dump").read_bytes()
print("snapshot capture passed",flush=True)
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
key=base/"age"
run("age-keygen","-o",str(key))
recipient=run("age-keygen","-y",str(key)).decode().strip()
(base/"doc").write_bytes(raw)
(trust/"founding-backup.json").write_text(json.dumps(dict(slot="node3",service="trial",approval=str(base/"doc"),approvalSHA256=sha,recipient=recipient)))
backup=[sys.executable,"tools/node_founding_backup.py","send",sha,"node3","db"]
cipher=run(*backup)
second=run("age","-d","-i",str(key),input=cipher)
print("encrypted founding transfer passed",flush=True)
for db,payload in (("beforedb",archive),("afterdb",second)):
    c.execute("CREATE DATABASE "+db)
    restore=["/usr/lib/postgresql/16/bin/pg_restore","-w","--exit-on-error","-h","127.0.0.1","-p",port,"-U","postgres","-d",db]
    run(*restore,input=payload)
    with connect(db) as x:assert x.execute("SELECT count(*) FROM marker").fetchone()==(5000,)
    run(restore[0],"--file=/dev/null",input=payload[:len(payload)//2],ok=False)
print("both restored, truncation rejected",flush=True)
service.write_text(service.read_text().replace(port,"1"))
run(*backup,ok=False)
service.write_text(service.read_text().replace("port=1\n","port="+port+"\n"))
print("wrong connection rejected",flush=True)

def busy():
    return docker("ps","-q","--filter","label=sv.dump").decode().split()
with connect() as lock:
    lock.execute("BEGIN")
    lock.execute("LOCK TABLE marker IN ACCESS EXCLUSIVE MODE")
    for mode in ("timeout","kill"):
        proc=subprocess.Popen(backup,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        for _ in range(100):
            if busy() and c.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name='pg_dump' and wait_event_type='Lock'").fetchone()[0]: break
            time.sleep(.1)
        else: raise RuntimeError("blocked reader missing")
        meta=docker("inspect",busy()[0])
        assert pw.encode() not in meta
        info=json.loads(meta)[0]
        assert info["HostConfig"]["LogConfig"]["Type"]=="none" and info["Config"]["Cmd"][:4]==["timeout","-s","KILL","1800"]
        assert all(not m["RW"] and m["Destination"] in ("/run/pass","/run/service") for m in info["Mounts"])
        if mode=="timeout":
            try:proc.wait(timeout=.3)
            except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGTERM)
            else:raise AssertionError("missing timeout")
        else:os.killpg(proc.pid,signal.SIGKILL)
        assert proc.wait(timeout=5)!=0
        for _ in range(100):
            if not busy() and not c.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name='pg_dump'").fetchone()[0]: break
            time.sleep(.1)
        else:raise RuntimeError("residual reader")
        print(mode,"reader closed",flush=True)
    lock.execute("ROLLBACK")
print("all passed")
