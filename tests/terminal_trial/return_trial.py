from termtest import *
import psycopg,uuid,shlex,datetime as dt
from pg_full_schema import upgrade
os.umask(0o077)
blocks.update(json.loads((here/'return.json').read_text()))
tmp=Path(tempfile.mkdtemp())
tools=Path(os.environ['RUNNER_TEMP'])
def check(*args):
    return sp.check_output(args,text=True,stderr=sp.PIPE).strip()
def put(path,text):
    path.write_text(text)
    check('sudo','install','-Dm600','-o',str(os.getuid()),str(path),'/etc/saintvision/upload/previous.env')
settings={k:uuid.uuid4().hex for k in re.findall(r'\$\{(\w+):\?',(root/'docker-compose.prod.yml').read_text())}
settings.update(INV_RELEASE_COMPOSE_PROJECT='trial',INV_MINIO_IMAGE='minio/minio:latest',INV_WEB_AUTH_CONFIG='/etc/hosts',SAINTVISION_DEV_CERT_DIR='/etc/ssl/certs')
put(tmp/'previous.env',''.join(k+'='+v+'\n' for k,v in settings.items()))
jobs=('control-plane','worker','observer')
compose={k:dict(image='postgres:16',entrypoint=['sleep','infinity'],container_name='saintvision-'+k) for k in jobs}
compose['postgres']=dict(image='postgres:16',container_name='saintvision-postgres',ports=['127.0.0.1:55432:5432'],environment=dict(POSTGRES_HOST_AUTH_METHOD='trust',POSTGRES_DB='saintvision'))
compose['minio']=dict(image=settings['INV_MINIO_IMAGE'],container_name='saintvision-minio',command=['server','/data'],environment={k:v for k,v in settings.items() if k.startswith('MINIO_')})
fixture=tmp/'compose.json'
fixture.write_text(json.dumps(dict(services=compose)))
check('docker','compose','-p','trial','-f',fixture,'up','-d')
def running(service):
    return check('docker','inspect','-f','{{.State.Running}}','saintvision-'+service)=='true'
dsn='postgresql://postgres@127.0.0.1:55432/saintvision'
for i in range(60):
    try:
        with psycopg.connect(dsn):break
    except psycopg.Error:time.sleep(1)
def sql(q,name='saintvision'):
    with psycopg.connect(dsn,dbname=name,autocommit=True) as conn:
        cur=conn.execute(q)
        if cur.description:return cur.fetchall()
def snap(name='saintvision'):
    return (sql("select oid,datconnlimit from pg_database where datname=current_database()",name),sql("select * from public.original_marker order by 1",name),sql("select version_num from public.alembic_version",name),sql("select epoch::text from inv.control_epoch",name))
upgrade(dsn,'0074_device_withdrawal')
sql("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,gen_random_uuid()) ON CONFLICT(singleton) DO NOTHING")
sql("CREATE TABLE public.original_marker(k int primary key, marker text)")
sql("INSERT INTO public.original_marker VALUES(1,'trial-before')")
sql("ALTER DATABASE saintvision CONNECTION LIMIT 47")
before=snap()
epoch=before[3][0][0]
service=tmp/'service'
service.write_text('[trial]\nhost=127.0.0.1\nport=55432\ndbname=saintvision\nuser=postgres\n')
source=tmp/'original'
info=json.loads(sp.check_output([sys.executable,'tools/pc3_restore.py','backup','--directory',source,'--revision','0074_device_withdrawal'],env=dict(os.environ,PGSERVICE='trial',PGSERVICEFILE=str(service))))
pin=info['transferSha256']
receipt=tmp/'synthetic-receipt.json'
receipt.write_text(json.dumps(dict(backupCompletedAt=dt.datetime.now(dt.timezone.utc).isoformat())))
upgrade(dsn)
sql("INSERT INTO public.original_marker VALUES(2,'trial-after')")
current=snap()
assert current[0]==before[0] and current[2]!=before[2]
sql("CREATE DATABASE trial_other TEMPLATE saintvision","postgres")
sql("INSERT INTO public.original_marker VALUES(3,'trial-other')","trial_other")
other=snap('trial_other')
assert all(map(running,(*jobs,'postgres','minio')))
c=shell()
c.timeout=240
def export(**kwargs):
    c.sendline("export "+' '.join(k+'='+shlex.quote(str(v)) for k,v in kwargs.items()))
    c.expect_exact(prompt)
def restored(*,rc=0):
    return run(c,845,tools,tools,rc=rc)
def back(rc=0):
    return run(c,933,tools,tools,rc=rc)
def stop():
    run(c,779,root)
    assert not any(map(running,jobs)) and all(map(running,('postgres','minio')))
def intact():
    assert snap()==current and snap('trial_other')==other
    assert not sql("select oid from pg_database where datname like '%restore_stage_%'","postgres")
    assert hashlib.sha256((source/'manifest.json').read_bytes()).hexdigest()==pin
    assert hashlib.sha256((source/'snapshot.dump').read_bytes()).hexdigest()==json.loads((source/'manifest.json').read_bytes())['archiveSha256']
units=('sv-alarm-check','sv-upload-maintain','sv-upload-writer')
for key in units:
    for ext,content in [('service','[Service]\nExecStart=/usr/bin/sleep infinity\n'),('timer','[Timer]\nOnActiveSec=1h\n[Install]\nWantedBy=timers.target\n')]:
        file=tmp/(key+'.'+ext)
        file.write_text(content)
        check('sudo','install','-m644',file,'/etc/systemd/system/'+file.name)
check('sudo','systemctl','daemon-reload')
for key in units:
    check('sudo','systemctl','enable','--now',key+'.timer')
    check('sudo','systemctl','start',key+'.service')
    for ext in ('.timer','.service'):check('systemctl','is-active',key+ext)
stop()
for key in units:
    for ext in ('.timer','.service'):
        assert sp.run(['systemctl','is-active',key+ext],capture_output=True,text=True).stdout.strip()=='inactive'
    assert sp.run(['systemctl','is-enabled',key+'.timer'],capture_output=True,text=True).stdout.strip()=='disabled'
print('verified stopped timers and services')
export(SWAP_RECORD=tmp/'wrong.json',BACKUP_DIR=source,EXPECTED_MANIFEST_SHA256=pin,EXPECTED_RECOVERY_EPOCH=epoch,PRESERVE_SUFFIX='proof',TARGET_DB='trial_other')
run(c,829)
restored(rc=1)
intact()
print('verified wrong target refused')
export(SWAP_RECORD=tmp/'failed.json',TARGET_DB='saintvision',EXPECTED_RECOVERY_EPOCH=str(uuid.uuid4()))
assert 'CREATE DATABASE' in restored(rc=1)
intact()
print('verified failed stage preserved')
record=tmp/'record.json'
export(SWAP_RECORD=record,EXPECTED_RECOVERY_EPOCH=epoch)
run(c,829)
out_restore=out=restored()
preserve,limit=re.search(r'ROLLBACK_RESTORE_OK target=saintvision preserved=(\w+) preservedOriginalConnectionLimit=(-?\d+)',out).groups()
assert preserve=='saintvision_preserved_proof' and limit=='47'
assert snap(preserve)[0]==[(current[0][0][0],0)] and snap(preserve)[1:]==current[1:]
sql("ALTER DATABASE saintvision CONNECTION LIMIT 47","postgres")
assert snap()[1:]==before[1:]
assert 'saintvision|1|0074_device_withdrawal|1|'+epoch in run(c,853)
for k in ('postgres','minio'):
    assert running(k)
out=run(c,868,receipt)
assert json.loads(receipt.read_text())['backupCompletedAt'] in out
for k in ('postgres','minio'):
    stamp=check('docker','inspect','-f','{{.State.StartedAt}}','saintvision-'+k)
    assert stamp in out and dt.datetime.fromisoformat(stamp)<dt.datetime.fromisoformat(json.loads(receipt.read_text())['backupCompletedAt'])
returned=snap()
record_bytes=record.read_bytes()
record_sha=hashlib.sha256(record_bytes).hexdigest()
assert 'swapRecordSha256='+record_sha in out_restore
assert record.stat().st_mode&0o777==0o600
restored(rc=2)
assert record.read_bytes()==record_bytes
assert snap()==returned and snap(preserve)[1:]==current[1:]
print('verified restore repeat refused')
stop()
export(PRESERVE_DB=preserve,ORIG_CONNLIMIT=limit,ABORT_SUFFIX='proof')
def refused():
    r=run(c,933,tools,tools,rc=2)
    assert 'ROLLBACK_SWAPBACK_OK' not in r
    assert snap()==returned and snap(preserve)[1:]==current[1:] and snap('trial_other')==other
    assert record.read_bytes()==record_bytes
export(EXPECTED_SWAP_RECORD_SHA256='0'*64)
refused()
export(EXPECTED_SWAP_RECORD_SHA256=record_sha,PRESERVE_DB='trial_other')
refused()
export(PRESERVE_DB=preserve,TARGET_DB='trial_other')
refused()
export(TARGET_DB='saintvision',ORIG_CONNLIMIT='4')
refused()
export(ORIG_CONNLIMIT=limit)
print('verified existing unrelated database and bad inputs refused')
assert 'ROLLBACK_SWAPBACK_OK' in back()
intact()
aborted='saintvision_aborted_restore_proof'
assert snap(aborted)[1:]==returned[1:] and snap(aborted)[0]==[(returned[0][0][0],0)]
export(ABORT_SUFFIX='repeat')
back(rc=3)
intact()
assert snap(aborted)[1:]==returned[1:]
print('verified swap repeat refused and all copies retained')
