from termtest import *
import psycopg,uuid,shlex,datetime as dt
from pg_full_schema import upgrade
os.umask(0o077)
blocks.update(json.loads((here/'return.json').read_text()))
tmp=Path(tempfile.mkdtemp())
tools=Path(os.environ['RUNNER_TEMP'])
def check(*args):
    try:return sp.check_output(args,text=True,stderr=sp.PIPE).strip()
    except sp.CalledProcessError as e:
        for tag in ['not found','permission denied','manifest unknown','failed to resolve','no such file','unable to get image','no matching manifest','unauthorized','not running','rate limit','toomanyrequests']:
            if tag in e.stderr.lower(): print('fixture issue',tag)
        raise
def put(path,text):
    path.write_text(text)
    check('sudo','install','-Dm600','-o',str(os.getuid()),str(path),'/etc/saintvision/upload/previous.env')
settings={k:uuid.uuid4().hex for k in re.findall(r'\$\{(\w+):\?',(root/'docker-compose.prod.yml').read_text())}
settings.update(INV_RELEASE_COMPOSE_PROJECT='trial',INV_MINIO_IMAGE='docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629',INV_WEB_AUTH_CONFIG='/etc/hosts',SAINTVISION_DEV_CERT_DIR='/etc/ssl/certs')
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
    return run(c,864,tools,tools,tools,rc=rc)
def back(rc=0):
    return run(c,1007,tools,tools,tools,rc=rc)
def stop():
    run(c,779,root)
    assert not any(map(running,jobs)) and all(map(running,('postgres','minio')))
retained=[]
def intact():
    assert snap()==current and snap('trial_other')==other
    assert sql("select oid,datconnlimit from pg_database where datname like '%restore_stage_%'","postgres")==retained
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
run(c,848)
restored(rc=1)
intact()
print('verified wrong target refused')
export(SWAP_RECORD=tmp/'failed.json',TARGET_DB='saintvision',EXPECTED_RECOVERY_EPOCH=str(uuid.uuid4()))
failure=restored(rc=1)
assert 'CREATE DATABASE' in failure and 'RESTORE_NOT_CONFIRMED' in failure
retained=sql("select oid,datconnlimit from pg_database where datname like '%restore_stage_%'","postgres")
assert len(retained)==1 and retained[0][1]==0
intact()
print('verified failed stage preserved')
record=tmp/'record.json'
export(EXPECTED_RECOVERY_EPOCH=epoch)
run(c,836,tmp,'record')
run(c,872,rc=4,word='참고 조회만')
def inspect_pair(file,swapped):
    data=json.loads(file.read_bytes())
    result=run(c,872)
    assert 'systemIdentifier='+data['systemIdentifier'] in result and data['manifestSha256'] in result
    assert data['sourceOid']==str(current[0][0][0])
    left,right=data['sourceOid'],data['restoredOid']
    if swapped:
        assert 'oid='+left+' name='+data['preserved']+' limit=0' in result
        assert 'oid='+right+' name=saintvision limit=' in result
    else:
        assert 'oid='+left+' name=saintvision limit=47' in result
        assert ' name='+data['preserved']+' limit=' not in result
def altered(n,script):
    path=tools/('rollback-01b1-'+script+'.sh')
    raw=path.read_bytes()
    try:
        path.write_bytes(raw+b'\n')
        assert 'FAILED' in run(c,n,tools,tools,tools,rc=1)
    finally:path.write_bytes(raw)
altered(864,'swapback')
intact()
assert not record.exists()
print('verified single byte change refused before restore')

run(c,848)
out_restore=out=restored()
preserve,limit=re.search(r'ROLLBACK_RESTORE_OK target=saintvision preserved=(\w+) preservedOriginalConnectionLimit=(-?\d+)',out).groups()
assert preserve=='saintvision_preserved_proof' and limit=='47'
assert snap(preserve)[0]==[(current[0][0][0],0)] and snap(preserve)[1:]==current[1:]
sql("ALTER DATABASE saintvision CONNECTION LIMIT 47","postgres")
assert snap()[1:]==before[1:]
assert 'saintvision|1|0074_device_withdrawal|1|'+epoch in run(c,915)
for k in ('postgres','minio'):
    assert running(k)
out=run(c,930,receipt)
assert json.loads(receipt.read_text())['backupCompletedAt'] in out
for k in ('postgres','minio'):
    stamp=check('docker','inspect','-f','{{.State.StartedAt}}','saintvision-'+k)
    assert stamp in out and dt.datetime.fromisoformat(stamp)<dt.datetime.fromisoformat(json.loads(receipt.read_text())['backupCompletedAt'])
export(EXPECTED_SWAP_RECORD_SHA256=re.search(r'ROLLBACK_RESTORE_OK .*swapRecordSha256=([0-9a-f]{64})',out_restore)[1])
inspect_pair(record,True)
with psycopg.connect(dsn,dbname='postgres') as locked:
    locked.execute("LOCK TABLE pg_catalog.pg_database IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    run(c,872,rc=3,word="DB 이름 잠금 1")
with psycopg.connect(dsn,dbname='postgres',application_name='pg_restore'):
    run(c,872,rc=3,word="끝나지 않은 접속 1")
export(PG_CONTAINER='missing-trial-db')
run(c,872,rc=3,word='남은 접속을 확인하지 못했습니다')
export(PG_CONTAINER='saintvision-postgres')
print("verified active transaction, busy client and query failure deferred")
run(c,836,tmp,'record',rc=2)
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
    r=run(c,1007,tools,tools,tools,rc=2)
    assert 'ROLLBACK_SWAPBACK_OK' not in r
    assert snap()==returned and snap(preserve)[1:]==current[1:] and snap('trial_other')==other
    assert record.read_bytes()==record_bytes
export(EXPECTED_SWAP_RECORD_SHA256='0'*64)
run(c,872,rc=4,word='참고 조회만')
refused()
export(EXPECTED_SWAP_RECORD_SHA256=record_sha,PRESERVE_DB='trial_other')
refused()
export(PRESERVE_DB=preserve,TARGET_DB='trial_other')
refused()
export(TARGET_DB='saintvision',ORIG_CONNLIMIT='4')
refused()
export(ORIG_CONNLIMIT=limit)
print('verified existing unrelated database and bad inputs refused')
run(c,997,'saintvision-postgres','saintvision',record,preserve,limit,record_sha)
altered(1007,'restore')
assert snap()==returned and snap(preserve)[1:]==current[1:]
print('verified single byte change refused before reverse')
# Hold one fixture session long enough to disconnect our own psql during the transaction.
import threading
with psycopg.connect(dsn,autocommit=True) as sleeper:
    pid=sleeper.info.backend_pid
    def interrupt():
        with psycopg.connect(dsn,dbname='postgres',autocommit=True) as watcher:
            for i in range(350):
                found=watcher.execute("select pid from pg_stat_activity where application_name='psql' and state='active' and query like 'SELECT coalesce(bool_and(pg_terminate_backend%' and datname='postgres'").fetchone()
                if found:
                    assert watcher.execute('select pg_terminate_backend(%s)',found).fetchone()[0]
                    interrupted.append(True)
                    return
                time.sleep(.01)
    interrupted=[]
    check('docker','exec','saintvision-postgres','sh','-c','kill -STOP "$1"','_',str(pid))
    thread=threading.Thread(target=interrupt,daemon=True)
    try:
        thread.start()
        back(rc=2)
    finally:
        check('docker','exec','saintvision-postgres','sh','-c','kill -CONT "$1"','_',str(pid))
        thread.join()
    assert interrupted
inspect_pair(record,True)
assert snap()==returned and snap(preserve)[1:]==current[1:]
print('verified disconnected transaction no rename')
assert 'ROLLBACK_SWAPBACK_OK' in back()
inspect_pair(record,False)
intact()
aborted='saintvision_aborted_restore_proof'
assert snap(aborted)[1:]==returned[1:] and snap(aborted)[0]==[(returned[0][0][0],0)]
export(ABORT_SUFFIX='repeat')
back(rc=3)
inspect_pair(record,False)
intact()
assert snap(aborted)[1:]==returned[1:]
print('verified swap repeat refused and all copies retained')
