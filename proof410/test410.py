"""Ephemeral CI fixture, never run with site data."""
import datetime as dt,gzip,hashlib,json,os,subprocess as sp,sys,time,uuid
from pathlib import Path
import psycopg
from psycopg.conninfo import conninfo_to_dict,make_conninfo
from saintvision.ids import new_id
sys.path.insert(0,str(Path('tools').resolve()))
import on_site_evidence as oe

def test_pitr(postgres,tmp_path):
    assert os.getenv('GITHUB_ACTIONS')=='true'
    dsn=postgres.owner
    db=conninfo_to_dict(dsn)['dbname']
    assert db.startswith('inv_test_')
    tenant=str(uuid.uuid4());user=new_id('user')
    def run(*cmd,inp=None,env=None):
        p=sp.run(cmd,input=inp,capture_output=True,env=env,timeout=240)
        if p.returncode:
            if cmd[0]=='sudo':print(p.stdout.decode()[:100])
            if cmd[0]==sys.executable:
                report=json.loads(p.stdout or b'{}')
                print(report.get('error','refused'),[k for k,v in report.items() if v is False])
            raise AssertionError('command failed '+str(p.returncode))
        return p.stdout
    def source(*args):return run('docker','exec','sv410src',*args)
    def snapshot(name):
        f=tmp_path/name
        run(sys.executable,'tools/on_site_evidence.py','snapshot','--dsn-env','SOURCE','--out',f,env=dict(os.environ,SOURCE=dsn))
        return json.loads(f.read_bytes())
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'training')",(tenant,'fixture-'+tenant))
        c.execute("INSERT INTO public.users(user_id,tenant_id,external_subject,display_name) VALUES (%s,%s,%s,'operator')",(user,tenant,'test-'+tenant))
    import install_transition_guards as guards
    from psycopg import sql
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute("CREATE ROLE training_operator NOLOGIN NOINHERIT")
        c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO training_operator").format(sql.Identifier(db)))
        guards.install(c,'training_operator')
    print('TRANSITION_OK',flush=True)
    sys.path.insert(0,str(Path('proof410').resolve()))
    import watch410 as guard,sysconfig
    epoch=str(uuid.uuid4())
    with psycopg.connect(dsn) as c:
        c.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES (%s,'training') ON CONFLICT DO NOTHING",(tenant,))
        node='nod_'+'0'*26
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES (%s,%s,'offline',%s)",(tenant,node,epoch))
        c.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled) VALUES (%s,%s,%s,1,'https://fixture.invalid',%s,now()+interval '1 day',true)",(tenant,node,epoch,'0'*64))
    def probes():
        with psycopg.connect(dsn) as c:return c.execute('SELECT count(*) FROM inv.node_probes').fetchone()[0]
    def grew(old):
        for _ in range(100):
            if probes()>old and guard.state(cid,oid)['Health']['Status']=='healthy':return
            time.sleep(.1)
        raise AssertionError('missing new probe')
    cid=run('docker','run','-d','--name','saintvision-observer','--network','host','--health-cmd',"python -c 'import os,time;assert time.time()-os.stat(\"/tmp/probe\").st_mtime<3'",'--health-interval','1s','-v',str(Path.cwd())+':/work:ro','-w','/work','-v',sysconfig.get_paths()['purelib']+':/deps:ro','-e','PYTHONPATH=/work/src:/work/services/control-plane/src:/deps','-e','FIXTURE','-e','EPOCH','-e','TRAINING','-e','DATABASE','python:3.12-bookworm','python','-B','proof410/probe410.py',env=dict(os.environ,FIXTURE=dsn,EPOCH=epoch,TRAINING=tenant,DATABASE=db)).decode().strip()
    oid=run('docker','inspect','-f','{{.Image}}',cid).decode().strip()
    grew(0)
    try:guard.quiet(cid,oid,dsn)
    except ValueError:pass
    else:raise AssertionError()
    print('ACTIVE_REFUSED',flush=True)
    guard.pause(cid,oid,dsn)
    try:raise InterruptedError()
    except InterruptedError:pass
    finally:
        old=probes();guard.resume(cid,oid);grew(old)
    print('INTERRUPT_RESUMED',flush=True)
    guard.pause(cid,oid,dsn)
    key=tmp_path/'key'
    run('age-keygen','-o',key)
    recipient=run('age-keygen','-y',key).decode().strip()
    def encrypt(data):return run('age','-r',recipient,inp=data)
    source('pg_basebackup','-U','postgres','-D','/tmp/b','-X','stream','-c','fast','--manifest-checksums=SHA256')
    base=tmp_path/'base.age'
    base.write_bytes(encrypt(source('tar','-cf','-','-C','/tmp/b','.')))
    sha=hashlib.sha256(base.read_bytes()).hexdigest()
    # Recent committed change, then the chosen recovery point, then one distinct CI-only change.
    with psycopg.connect(dsn) as c:c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'before')",(str(uuid.uuid4()),'before-'+tenant))
    before=snapshot('before')
    with psycopg.connect(dsn) as c:goal=c.execute('SELECT clock_timestamp()').fetchone()[0]
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from saintvision.services.projects import create_project
    from saintvision.db.session import tenant_scope
    with Session(create_engine('postgresql+psycopg://',connect_args=conninfo_to_dict(dsn))) as session,session.begin(),tenant_scope(session,uuid.UUID(tenant)):
        create_project(session,tenant_id=uuid.UUID(tenant),code='pitr-drill-example',display_name='PITR training only',created_by_user_id=user,now=dt.datetime.now(dt.timezone.utc))
    after=snapshot('after')
    with psycopg.connect(dsn) as c:seg=c.execute('SELECT pg_walfile_name(pg_switch_wal())').fetchone()[0]
    for _ in range(60):
        names=source('ls','/tmp/w').decode().split()
        if seg in names:break
        time.sleep(1)
    assert seg in names
    wal=tmp_path/'wal';wal.mkdir()
    for n in names:
        if len(n)==24:(wal/(n+'.gz.age')).write_bytes(encrypt(gzip.compress(source('cat','/tmp/w/'+n))))
    ram=Path('/dev/shm')/uuid.uuid4().hex;ram.mkdir(mode=0o700)
    image=run('docker','inspect','-f','{{.Image}}','sv410src').decode().strip()
    root=tmp_path/'private';root.mkdir(mode=0o700)
    run('sudo','chown','root:root',root)
    target=root/'target.json'
    run('sudo','chown','root:root',ram,key)
    cmd=['sudo',sys.executable,'-B','proof410/restore410.py',Path.cwd(),base,sha,wal,key,goal.isoformat(),image,db,target,ram]
    print('ARCHIVE_OK',flush=True)
    run(*cmd)
    shot=json.loads(run('sudo','cat',target))
    still=snapshot('still')
    site=oe.Site(dsn,tenant)
    for x in (before,after,shot,still):oe._whole_database(x,site.tables())
    for k in ['counts','content','privileges','authorisation']:
        assert before[k]==shot[k] and after[k]==still[k]
    assert before['counts']!=after['counts'] and shot['timeline']>before['timeline']
    replay=dt.datetime.fromisoformat(shot['lastReplayAt'])
    assert replay<=goal and (dt.datetime.fromisoformat(after['takenAt'])-replay).total_seconds()<=900
    assert before['archiving'] and not shot['inRecovery']
    sys.path.insert(0,str(Path('proof410').resolve()))
    import measure410
    shots=dict(before=before,after=after,target=shot,still=still)
    assert measure410.verify(shots,goal.isoformat())[0]<=900
    for wrong in (dict(shots,target=after),dict(shots,still=before),dict(shots,after=before)):
        try:measure410.verify(wrong,goal.isoformat())
        except ValueError:continue
        raise AssertionError('bad snapshot accepted')
    bad=cmd.copy();bad[6]='0'*64
    assert sp.run(bad,capture_output=True).returncode==2
    print('PITR_SNAPSHOTS_OK REFUSALS_OK',flush=True)
    local=target
    folder=tmp_path/'release';folder.mkdir()
    run('sudo','useradd','--system','--no-create-home','sv-archive')
    run('sudo','chown','sv-archive',folder)
    pin=hashlib.sha256(run('sudo','cat',local)).hexdigest()
    send=['sudo',sys.executable,'proof410/return410.py','put',tmp_path,local,pin,'none']
    run(*send)
    assert sp.run(send,capture_output=True).returncode==2
    send[3]='clear'
    assert sp.run(send[:-2]+['0'*64,'none'],capture_output=True).returncode==2
    run(*send)
    assert not list(folder.iterdir()) and run('sudo','cat',local)==run('sudo','cat',target)
    drop=Path(run('mktemp','-d','/tmp/sv410-XXXXXXXX').decode().strip())/'target.json'
    drop.write_bytes(run('sudo','cat',local));drop.chmod(0o600)
    accept=root/'received';run('sudo','mkdir','-m','700',accept)
    take=['sudo',sys.executable,'proof410/return410.py','take',tmp_path,accept/'target.json',pin,drop]
    run(*take)
    assert sp.run(take,capture_output=True).returncode==2
    run(sys.executable,'proof410/return410.py','drop',tmp_path,drop,pin,'none')
    assert not drop.exists() and run('sudo','cat',accept/'target.json')==run('sudo','cat',local)
    print('RETURN_COPY_OK',flush=True)
    assert after['counts']['public.projects']==before['counts']['public.projects']+1
    admin=make_conninfo(os.environ['INV_TEST_ADMIN_DSN'],port=55482)
    roles=source('pg_dumpall','-U','postgres','--roles-only','--no-role-passwords','-l',db)
    run('docker','exec','-i','sv410logical','psql','-X','-q','-v','ON_ERROR_STOP=1','-U','postgres','-d','postgres',inp=roles.replace(b'CREATE ROLE postgres;',b''))
    env=dict(os.environ,INV_RECOVERY_SOURCE_DSN=dsn,INV_RECOVERY_ADMIN_DSN=admin)
    cmd=[sys.executable,'tools/recovery_drill.py','--definer-profile','transition','--transition-operator','training_operator','--json']
    old=probes();guard.resume(cid,oid);grew(old)
    bad=sp.run([*cmd,'--tenant',tenant,'--user',user],env=env,capture_output=True,timeout=240)
    report=json.loads(bad.stdout)
    assert bad.returncode==1 and 'inv.node_probes' in report['tablesWithDifferentCounts']
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT outcome,met_targets FROM public.recovery_drills WHERE drill_id=%s",(report['drillId'],)).fetchone()==('failed',False)
    print('ACTIVE_DRILL_FAILED_RECORD_OK',flush=True)
    guard.pause(cid,oid,dsn)
    first=json.loads(run(*cmd,env=env))
    assert first['transitionRebound'] and first['acceptance']['passed'] and not first.get('drillId')
    print('DRILL_PREVIEW_OK',flush=True)
    guard.quiet(cid,oid,dsn)
    r=json.loads(run(*cmd,'--tenant',tenant,'--user',user,env=env))
    assert r['acceptance']['passed'] and r['drillId']
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT outcome,met_targets FROM public.recovery_drills WHERE drill_id=%s",(r['drillId'],)).fetchone()==('passed',True)
    print('DRILL_RECORD_OK',flush=True)
    old=probes();guard.resume(cid,oid);grew(old)
    print('HEALTHY_AFTER_RESTART',flush=True)
    print('SAME_CONTAINER_NEW_PROBE_OK',flush=True)
