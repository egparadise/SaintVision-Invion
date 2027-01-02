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
            if cmd[0]==sys.executable:print(json.loads(p.stdout or b'{}').get('error','refused'))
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
    with psycopg.connect(dsn) as c:c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,%s,'after')",(str(uuid.uuid4()),'after-'+tenant))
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
    target=tmp_path/'target'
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
    print('PITR_SNAPSHOTS_OK',flush=True)
    env=dict(os.environ,INV_RECOVERY_SOURCE_DSN=dsn,INV_RECOVERY_ADMIN_DSN=os.environ['INV_TEST_ADMIN_DSN'],INV_RECOVERY_CONTAINER_DSN=make_conninfo(dsn,host='127.0.0.1',port=5432))
    r=json.loads(run(sys.executable,'tools/recovery_drill.py','--docker','sv410src','--tenant',tenant,'--user',user,'--json',env=env))
    assert r['acceptance']['passed'] and r['drillId']
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT outcome,met_targets FROM public.recovery_drills WHERE drill_id=%s",(r['drillId'],)).fetchone()==('passed',True)
    print('DRILL_RECORD_OK',flush=True)
