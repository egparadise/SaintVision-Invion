import hashlib,json,os,sys,re,subprocess,shlex,uuid,sysconfig
from pathlib import Path
import psycopg
assert os.geteuid()==0 and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
os.umask(0o077)
root=Path('/root/interrupt')
blocks=Path('tests/founding_blocks')
dbdir=Path('/root/sv-backup-db')
def run(*cmd,env=None,ok=True):
    r=subprocess.run(cmd,capture_output=True,env=env,timeout=600)
    if (r.returncode==0)!=ok: raise RuntimeError('command status')
    return r.stdout.decode()
original=run
def block(name,marker,ok=True,**fields):
    s=(blocks/'NB-T0.bash').read_text()+'\n'+(blocks/('NB-'+name+'.bash')).read_text()
    for k,v in fields.items():
        s,n=re.subn(k+"='<[^']+>'",lambda m:k+'='+shlex.quote(str(v)),s)
        assert n==1
    output=run('bash','-c',s,ok=ok)
    assert (marker in output)==ok
    print(name,'accepted' if ok else 'rejected',flush=True)
def phase(label): print('verified',label,flush=True)
cid=run('docker','inspect','--format','{{.Id}}','saintvision-postgres').strip()
img=run('docker','inspect','--format','{{.Image}}',cid).strip()
meta=root/'data-services.json'
meta.write_text(json.dumps(dict(project='sample',postgres=dict(container=cid,image=img,volume='trial-db'))))
pin=hashlib.sha256(meta.read_bytes()).hexdigest()
key=os.environ.pop('POSTGRES_PASSWORD')
(root/'server.env').write_text('INV_RELEASE_COMPOSE_PROJECT=sample\nINV_POSTGRES_VOLUME=trial-db\nPOSTGRES_PASSWORD='+key+'\n')
Path('/root/.pg_service.conf').write_text('[sv_backup]\nhost=127.0.0.1\nport=1\n')
Path('/root/.pgpass').write_text('')
def prep(step,ok=True):
    block('240a','BACKUP_FILES_READY',ok,OUT=root,PIN=pin,STEP=step)
root.chmod(0o755)
prep('create',False)
root.chmod(0o700)
prep('create')
dbdir.chmod(0o755)
prep('check',False)
dbdir.chmod(0o700)
prep('create',False)
prep('check')
service=dbdir/'service.conf'
passwd=dbdir/'pass'
env=dict(os.environ,PGSERVICEFILE=str(service),PGPASSFILE=str(passwd),PGSERVICE='sv_backup')
assert run('psql','-XAtw','-c','show transaction_read_only',env=env).strip()=='on'
run('psql','-XAtw','-v','ON_ERROR_STOP=1','-c','CREATE TABLE forbidden(a int)',env=env,ok=False)
phase('default read only')
p=sys.executable
if sys.argv[1]=='store':
    run(p,'tests/initial_store_trial.py')
    phase('receipt copy finish')
elif sys.argv[1]=='schema':
    dsn='postgresql+psycopg://postgres@127.0.0.1:5432/saintvision'
    admin=dict(os.environ,INV_MIGRATION_DSN=dsn,PGPASSFILE=str(passwd))
    for revision,extra in [('0074_device_withdrawal',[]),('0091_single_operator_approval',['--expect-renewal','no-ledger'])]:
        run(p,'-m','alembic','upgrade',revision,env=admin)
        phase('migration '+revision)
        if not extra:
            with psycopg.connect(host='127.0.0.1',dbname='saintvision',user='postgres',password=key) as c:
                c.execute('CREATE ROLE sv_runtime LOGIN; CREATE ROLE sv_business LOGIN; GRANT inv_kernel TO sv_runtime; GRANT inv_app TO sv_business')
            block('191b','BACKUP_SNAPSHOT_OK_0074')
        d=root/revision
        result=json.loads(run(p,'tools/pc3_restore.py','backup','--directory',d,'--revision',revision,*extra,env=env))
        phase('full backup '+revision)
        run(p,'tools/pc3_restore.py','restore','--directory',d,'--image',img,'--manifest-sha256',result['transferSha256'],*extra)
        phase('isolated restore '+revision)
else:
    import secrets,pwd
    tenant,epoch,op=map(str,(uuid.uuid4(),uuid.uuid4(),uuid.uuid4()))
    c=psycopg.connect(host='127.0.0.1',user='postgres',dbname='saintvision',password=key,autocommit=True)
    os.environ.update(PGSERVICEFILE=str(service),PGPASSFILE=str(passwd))
    stage='capture'
    def run(*cmd,ok=True,who=None,input=None):
        r=subprocess.run(cmd,capture_output=True,user=who,input=input,timeout=180)
        assert (r.returncode==0)==ok
        return r.stdout
    c.execute("""CREATE TABLE alembic_version(version_num text);
    INSERT INTO alembic_version VALUES('0074_device_withdrawal');
    CREATE SCHEMA inv; CREATE TABLE inv.control_epoch(singleton boolean,epoch text);
    CREATE TABLE inv.nodes(tenant_id text,recovery_epoch text);
    CREATE TABLE public.marker AS SELECT generate_series(1,5000) AS n;""")
    c.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(epoch,))
    c.execute("INSERT INTO inv.nodes VALUES(%s,%s)",(tenant,epoch))
    files=["--service-file",str(service),"--pass-file",str(passwd)]
    snap=[p,"tools/founding_snapshot.py","capture","--backup",str(root/"out"),
          "--service","sv_backup","--tenant",tenant,"--epoch",epoch,*files]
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
    (trust/"founding-backup.json").write_text(json.dumps(dict(slot="node3",service="sv_backup",approval=str(root/"doc"),approvalSHA256=sha,recipient=recipient)))
    backup=[p,"tools/node_founding_backup.py","send",sha,"node3","db"]
    stage="encrypted"
    run(*backup,ok=False,who="nobody")
    cipher=run(*backup)
    second=run("age","-d","-i",str(key),input=cipher)
    print("encrypted founding transfer passed",flush=True)
    c.execute("UPDATE alembic_version SET version_num='0091_single_operator_approval'; CREATE ROLE inv_app; CREATE ROLE inv_kernel; CREATE ROLE sv_runtime; CREATE ROLE sv_business; GRANT inv_app TO sv_business; GRANT inv_kernel TO sv_runtime")
    run=original
    block('191','BACKUP_HOST_OK node3 S12',SLOT='node3')
    c.close()
block('240b','BACKUP_FILES_REMOVED',CONFIRM='REMOVE')
assert not dbdir.exists()
prep('create')
passwd.unlink()
prep('check',False)
block('240b','BACKUP_FILES_REMOVED',CONFIRM='REMOVE')
phase('interrupted copy recovery')
