import os,sys,traceback,time,inspect,textwrap,shlex,subprocess as sp,re,json,hashlib
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4
import psycopg
import pg_founding_handover as h
import failed_upgrade as fu
driver=Path(os.environ['DRIVER'])
now=time.monotonic
start=last=now()
def log(*args):
    global last
    stamp=now()
    print(round(stamp-start,3),*args,'step',round(stamp-last,3),file=metrics,flush=True)
    last=stamp
metrics=os.fdopen(3,'w')
def fail(t,e,tb):
    log('FAIL',t.__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(tb)[-6:]],getattr(e,'sqlstate',None))
sys.excepthook=fail
assert os.getuid()==0 and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
os.umask(0o077)
exec(Path('tests/release_journey.py').read_text().split("command('python','tools/prepare_server_config.py'")[0])
root=tmp_path
env=os.environ
def put(p,v):
    with p.open('wb' if p.name.startswith('terminal-') else 'xb') as f:f.write(v)
def run(*args,env=None,stdin=None,reject=False):
    r=sp.run(args,input=stdin,capture_output=True,text=True,env=env)
    if bool(r.returncode)!=reject:
        log('command',Path(args[0]).name,r.returncode,re.findall(r'line \d+|STOP target \w+|STOP 01b \w+|[A-Za-z]+Error|ERROR:  [a-z]+|Stopped: \w+ \w+:\d+|[A-Z_]{6,}_OK',r.stdout+r.stderr)[-8:])
        raise RuntimeError()
    return r.stdout+r.stderr
jwt_fix.audience='sv-api'
jwt_fix.bundle['expiresAt']=int(time.time())+172800
(bundle/'jwks.json').write_text(json.dumps(jwt_fix.bundle))
api=json.loads(api_config_path.read_bytes())
api['identity'].update(audience=jwt_fix.audience,client_ids=['sv-portal'])
api['workspace']['profile']={k:v for k,v in profile_dict.items() if k in 'version images executables max_cpu_millis max_memory_bytes max_timeout_seconds allow_terminal'.split()}
api_config_path.write_text(json.dumps(api))
setup=inspect.getsource(fu.previous).split('    run(*compose, "stop"')[0].replace('del api["workspace"]','pass').replace('("jwks.json",','("sign.key","ca.pem","client.key","client.pem","jwks.json",').replace('("tenantId", "tls")','("tenantId", "tls","outputRoot")')
if env['CASE']=='later':
    setup=setup.replace('    pass\n','    del api["workspace"]\n').replace('"sign.key","ca.pem","client.key","client.pem",','')
ns=dict(vars(fu))
exec(setup,ns)
log('old-build')
def prev(*args,**kwargs):
    if 'tools/prepare_server_config.py' in args:
        args=[args[0],'-c','import sys;sys.path.insert(0,"tools");import prepare_server_config as t;t.prepare(sys.argv[2],sys.argv[4],sys.argv[1],worker_volume=sys.argv[3])',args[3],args[5],args[7],args[9]]
    r=sp.run(args,**kwargs,capture_output=True,text=True)
    if r.returncode:
        log('old-failure',re.findall(r'[A-Za-z]+Error|line [0-9]+|unhealthy|Permission denied|address already in use',r.stderr)[-10:])
        raise RuntimeError()
ns['run']=prev
ns['previous'](root,bundle,jwt_fix,owner_dsn,Path('/root/old74'))
log('old-verified')
def readapi():
    with httpx.Client(base_url='http://127.0.0.1:8080') as cl:
        hd=dict(Authorization='Bearer '+jwt_fix.token(claims={'client_id':'sv-portal'}))
        assert cl.get('/v1/session').status_code==401
        resp=cl.get('/v1/session',headers=hd)
        assert resp.status_code==200 and resp.json()['subjectId']==jwt_fix.subject('requester')
        projects=cl.get('/v1/projects',headers=hd)
        assert projects.status_code==200 and fu.PROJECT in projects.text
        return hd
readapi()
log('old-session')
with psycopg.connect(owner_dsn) as con:
    proj=new_id('prj')
    con.execute('insert into inv.projects values(%s,%s)',(tenant_id,proj))
    for _ in range(4):
        rid=new_id('run')
        con.execute('insert into inv.runs(tenant_id,project_id,run_id) values(%s,%s,%s)',(tenant_id,proj,rid))
    for status in ['validated','planned','awaiting_approval']:
        con.execute('update inv.runs set state=%s,version=version+1 where tenant_id=%s and run_id=%s',(status,tenant_id,rid))
for_target=dict(env,CONTROL_PLANE_ID=env['BACKEND'],INV_AUDIT_DSN=owner_dsn)
probe=(driver/'01b-step.sh').read_text().split("python -I -B - <<'PY'\n")[1].split('\nPY\n')[0]
def target(role=None,dsn=None):
    out=run(sys.executable,'-IB','-',stdin=probe,env=for_target if not role else dict(for_target,**{'INV_'+role+'_DSN':dsn}),reject=bool(role))
    if role:assert 'STOP target '+('migration' if role=='MIGRATION' else 'session') in out
target()
other=owner_dsn.rsplit('/',1)[0]+'/postgres'
target('MIGRATION',other)
target('AUDIT',other)
database=h.conninfo_to_dict(owner_dsn)['dbname']
run('docker','run','--rm','-d','--name','s4-other','--network',env['INV_RELEASE_COMPOSE_PROJECT']+'_saintvision-net','-e','POSTGRES_PASSWORD','-e','POSTGRES_DB','-p','127.0.0.1:5433:5432','postgres:16-alpine',env=dict(env,POSTGRES_DB=database))
for i in range(60):
    if not sp.call(['docker','exec','s4-other','pg_isready','-h','127.0.0.1','-U','postgres']):break
    time.sleep(1)
target('MIGRATION',owner_dsn.replace(':5432/',':5433/'))
target('AUDIT',owner_dsn.replace(':5432/',':5433/'))
target('RUNTIME',owner_dsn.replace('127.0.0.1','s4-other'))
target('BUSINESS',owner_dsn.replace('127.0.0.1','s4-other'))
run('docker','rm','-f','s4-other')
log('targets-verified')
old=Path('/etc/saintvision/upload/previous.env')
old.parent.mkdir(parents=True)
settings={k:v for k,v in env.items() if k.startswith(('INV_','MINIO_ROOT_','POSTGRES_PASSWORD','SAINTVISION_')) and not k.startswith(('INV_RELEASE_BACKUP','INV_MIGRATION','INV_RELEASE_EXECUTE','INV_RELEASE_APPROVED','INV_RELEASE_SOURCE'))}
settings.update(INV_CONFIG_VOLUME='prior_api',INV_WORKER_CONFIG_VOLUME='prior_worker',INV_ROLLBACK_CONFIG_VOLUME='prior_api',INV_ROLLBACK_WORKER_CONFIG_VOLUME='prior_worker',INV_ROLLBACK_LOCAL_MODELS='0',INV_LOCAL_MODELS='0')
def render(v):return ''.join(k+'='+shlex.quote(str(x))+'\n' for k,x in v.items()).encode()
put(old,render(settings))
live=root/'login/admin.dsn'
live.parent.mkdir()
put(live,(runtime_dsn+'\n').encode())
ns=dict(vars(h))
src=inspect.getsource(h.Handover.block).replace('else "none",\n            SERVICE=', 'else self.after if step=="restore" else "none",\n            SERVICE=').replace('if installer else []','if installer or step=="restore" else []').replace('{"install":','{"restore":"ADMIN_DSN_RESTORED","install":')
exec(textwrap.dedent(src),ns)
exec(textwrap.dedent(inspect.getsource(h.Handover.install)).replace('upgrade(self.r.owner, HEAD)','pass'),ns)
class Driver(h.Handover):
    block=ns['block']
    install=ns['install']
a=Driver(NS(tmp=root,tenant=tenant_id,epoch=epoch_id,owner=owner_dsn,put=put),NS(dsn=live))
log('read-login')
def block(n,**v):
    values=dict(REPO=Path.cwd(),PYTHON_BIN=sys.executable,APPROVED_SHA=env['PRODUCT'],PRIVATE=root)
    values.update(v)
    s=''.join((driver/'founding_blocks'/('NB-'+key+'.bash')).read_text() for key in ['T0','T1',n])
    s=re.sub(r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),s)
    s=s.replace('S4DB',database)
    s=s.replace('{{C19_PC3_RESTORE_SHA256}}',h.sha(Path('tools/pc3_restore.py')))
    args=[Path('/root/restore'),sys.executable,values.get('BACKUP')] if n=='54a' else [Path('/root/restore'),values.get('BACKUP')] if n=='54b' else []
    for item in args:s=re.sub(r"'<[^']+>'",shlex.quote(str(item)),s,count=1)
    f=root/('field-'+n+uuid4().hex)
    put(f,s.encode())
    out=run('bash',f,env=h.clean())
    log('NB-'+n)
    return out
log('pre-stop')
start=last=now()
assert 'WRITERS_STOPPED_OK' in block('135',STEP='stop',MIGRATED='no',CONFIRMED='YES')
backup=root/'backup'
block('54a',SERVICE='trial',SERVICE_FILE=a.service,PASS_FILE=a.password,OWNER='',BACKUP=backup)
copy=root/'copy'
shutil.copytree(backup,copy)
pin=h.sha(backup/'manifest.json')
block('54b',OWNER='',PIN=pin,IMAGE=env['INV_POSTGRES_IMAGE_ID'],TOOL_PYTHON=sys.executable,BACKUP=copy)
result,=root.glob('out.*/restore-result.json')
assert json.loads(result.read_bytes())['manifestSha256']==pin
block('12e')
log('backup-ok')
