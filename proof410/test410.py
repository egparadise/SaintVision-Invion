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

def test_timer_and_ids(tmp_path):
    from unittest.mock import patch
    import pytest
    sys.path.insert(0,str(Path('proof410').resolve()))
    import watch410 as g
    ids=['nod_'+str(i)*26 for i in range(6)]
    wanted=g.nodes(','.join(ids[:5]))
    assert g.same_set(wanted,[(i,) for i in reversed(ids[:5])])
    assert not g.same_set(wanted,[(i,) for i in ids[1:]])
    with pytest.raises(ValueError):g.nodes(','.join([ids[0]]*5))
    print('SUBSTITUTION_REFUSED')
    waiting=['SubState=waiting','ActiveState=active','LastTriggerUSecMonotonic=0']
    fired=waiting[:-1]+['LastTriggerUSecMonotonic=100']
    for case,values in [('ok',[waiting,waiting]),('early',[fired]),('query',[OSError()]),('race',[waiting,fired])]:
        d=tmp_path/case;d.mkdir()
        (d/'pause').write_text(json.dumps(dict(unit='test.timer',end='stop')))
        with patch.object(g,'timer',side_effect=values),patch.object(g,'state',return_value=dict(Status='exited',FinishedAt='stop',StartedAt='start')),patch.object(g,'resume') as resume,patch.object(g,'run',return_value='inactive'):
            if case=='ok':g.restart('cid','image',d)
            else:
                with pytest.raises(ValueError):g.restart('cid','image',d)
            resume.assert_called_once()
            assert (d/'manual').exists()==(case=='ok')
    print('TIMER_MOCK_OK 4')

WATCH_SOURCE='( start || exit\nWATCH=\'<pause 또는 resume 또는 fresh>\' TENANT=\'<조직 UUID>\'\nNODES=\'<정지 전 독립 확인한 다섯 노드 ID를 쉼표로 붙인 한 줄>\'\nSERVICE=sv_install\nunset "${!PG@}"; export PGSERVICEFILE=/run/sv-install-db/service.conf PGPASSFILE=/run/sv-install-db/pass\nOBSERVER=\'<S7에서 대조한 saintvision-observer 컨테이너 ID 전체>\' OBS_IMAGE=\'<승인 observer 이미지 sha256: 전체>\'\nwatch410() {\n  echo \'SCRIPT_DIGEST  /root/sv-tools/pitr410/watch410.py\' | sha256sum -c || return 2\n  INV_READINESS_DSN="service=$SERVICE" "$PYTHON_BIN" -IB /root/sv-tools/pitr410/watch410.py "$1" "$OBSERVER" "$OBS_IMAGE" "$TENANT" "${NODES:-none}"\n}\ncase "$WATCH" in\n pause|resume|fresh) watch410 "$WATCH" || exit 2 ;;\n *) exit 2 ;;\nesac\n)\n'

def test_watch_shell():
    import re,threading
    assert os.environ['GITHUB_ACTIONS']=='true'
    def run(*args,inp=None):
        return sp.run(args,input=inp,stdout=sp.PIPE,check=True,timeout=90).stdout.decode().strip()
    admin=make_conninfo(os.environ['INV_TEST_ADMIN_DSN'],port=55482)
    with psycopg.connect(admin,autocommit=True) as c:c.execute('CREATE DATABASE saintvision')
    dsn=make_conninfo(admin,dbname='saintvision')
    tenant=str(uuid.uuid4())
    ids=['nod_'+str(i)*26 for i in range(5)]
    with psycopg.connect(dsn,autocommit=True) as c:
        c.execute("""CREATE SCHEMA inv;
        CREATE TABLE inv.runs(state text); INSERT INTO inv.runs VALUES ('running');
        CREATE TABLE inv.execution_deliveries(phase text);
        CREATE TABLE inv.resource_leases(released_at timestamptz);
        CREATE TABLE inv.build_execution_intents(status text);
        CREATE TABLE inv.nodes(tenant_id uuid,node_id text,status text,heartbeat_at timestamptz,recovery_epoch int);
        CREATE TABLE inv.node_channels(tenant_id uuid,node_id text,enabled boolean,recovery_epoch int);
        CREATE TABLE inv.node_probes(tenant_id uuid,node_id text,issued_at timestamptz,consumed_at timestamptz)""")
        for node in ids:
            c.execute("INSERT INTO inv.nodes VALUES(%s,%s,'online',now(),1)",(tenant,node))
            c.execute("INSERT INTO inv.node_channels VALUES(%s,%s,true,1)",(tenant,node))
    run('sudo','install','-D','-m','600','proof410/watch410.py','/root/sv-tools/pitr410/watch410.py')
    run('sudo','mkdir','-m','700','/run/sv-install-db')
    for f,data in [('service.conf','[sv_install]\nhost=127.0.0.1\nport=55482\nuser=postgres\ndbname=saintvision\n'),('pass','127.0.0.1:55482:saintvision:postgres:'+os.environ['POSTGRES_PASSWORD']+'\n')]:
        run('sudo','install','-m','600','/dev/stdin','/run/sv-install-db/'+f,inp=data.encode())
    raw=WATCH_SOURCE.replace('SCRIPT_DIGEST',hashlib.sha256(Path('proof410/watch410.py').read_bytes()).hexdigest())
    run('docker','rm','-f','saintvision-observer')
    cid=run('docker','run','-d','--network','none','--name','saintvision-observer','python:3.12-bookworm','python','-c','import signal,sys,time;signal.signal(signal.SIGTERM,lambda *a:sys.exit(0));time.sleep(600)')
    image=run('docker','inspect','-f','{{.Image}}',cid)
    def watch(mode,ok=True):
        values=iter([mode,tenant,','.join(ids),cid,image])
        body=re.sub(r"'<[^']+>'",lambda m:"'"+next(values)+"'",raw)
        body='start(){ set -euo pipefail; }\nPYTHON_BIN='+sys.executable+'\n'+body
        r=sp.run(['sudo','bash'],input=body.encode(),capture_output=True,timeout=100)
        out=r.stdout.decode()
        print(mode,r.returncode,[x for x in out.split() if x.isupper() or x in ('ValueError','CalledProcessError','OperationalError','ModuleNotFoundError')],flush=True)
        assert (r.returncode==0)==ok
        return out
    def running():return run('docker','inspect','-f','{{.State.Status}}',cid)=='running'
    assert 'STOP_OBSERVER_GUARD' in watch('pause',False) and running()
    print('ACTIVE_RUN_REFUSED')
    with psycopg.connect(dsn,autocommit=True) as c:c.execute("UPDATE inv.runs SET state='succeeded'")
    def quiet(ok):
        env='export PGSERVICEFILE=/run/sv-install-db/service.conf PGPASSFILE=/run/sv-install-db/pass INV_READINESS_DSN=service=sv_install\n'
        args=[sys.executable,'-IB','/root/sv-tools/pitr410/watch410.py','quiet',cid,image,tenant,'none']
        proc=sp.run(['sudo','bash'],input=(env+' '.join(args)).encode(),capture_output=True,timeout=70)
        assert proc.returncode==(0 if ok else 2)
        assert (b'OBSERVER_STOPPED_COUNTS_STABLE' in proc.stdout)==ok
        print('QUIET_MAIN_OK' if ok else 'QUIET_MAIN_EARLY_REFUSED',flush=True)
    def timer():
        out=watch('pause')
        unit=out.split('PAUSE_GUARDED ')[1].split()[1]
        assert not running() and run('systemctl','is-active',unit)=='active'
        assert '2h' in run('systemctl','show',unit,'-p','TimersMonotonic')
        return unit
    unit=timer()
    quiet(True)
    assert 'MANUAL_RESTART_VERIFIED' in watch('resume') and running()
    assert sp.run(['systemctl','is-active','--quiet',unit]).returncode!=0
    done=threading.Event()
    def pulses():
        with psycopg.connect(dsn,autocommit=True) as c:
            while not done.is_set():
                c.execute('UPDATE inv.nodes SET heartbeat_at=clock_timestamp()')
                c.execute("INSERT INTO inv.node_probes SELECT tenant_id,node_id,now(),now() FROM inv.nodes ORDER BY node_id LIMIT %s",(limit,))
                done.wait(.3)
    limit=4
    thread=threading.Thread(target=pulses,daemon=True);thread.start()
    try:
        assert 'STOP_OBSERVER_GUARD' in watch('fresh',False)
        limit=5
        assert 'OBSERVER_RETURNED' in watch('fresh')
    finally:done.set();thread.join()
    print('FOUR_REFUSED_FIVE_RETURNED')
    unit=timer()
    run('sudo','systemctl','start',unit.removesuffix('.timer')+'.service')
    quiet(False)
    assert running() and 'MANUAL_RESTART_VERIFIED' not in watch('resume',False)
    print('REAL_TIMER_STARTED_SAME_ID_EARLY_REFUSED')
