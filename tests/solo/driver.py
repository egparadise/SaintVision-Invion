import os,sys,time,subprocess as sp,hashlib,json,secrets
from pathlib import Path
import psycopg
import move68 as m
from seed import seed
assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
p=Path(os.environ['PRIVATE'])
tool=Path(__file__).with_name('move68.py')
repo=Path.cwd()
old=Path(os.environ['OLD'])
def log(*x):print(*x,file=logfile,flush=True)
logfile=os.fdopen(os.dup(3),'w')
def run(*a,**kw):return sp.run(a,check=True,capture_output=True,**kw).stdout.decode().strip()
def docker(*a):return run('docker',*a)
def select(name,port,db):
 service=p/(name+'.ini')
 password=p/(name+'.pass')
 service.write_text(f'[solo]\nhost=127.0.0.1\nport={port}\ndbname={db}\nuser=postgres\n')
 password.write_text('127.0.0.1:'+str(port)+':'+db+':postgres:'+os.environ['POSTGRES_PASSWORD']+'\n')
 os.environ.update(PGSERVICE='solo',PGSERVICEFILE=str(service),PGPASSFILE=str(password))
 for i in range(90):
  try:
   with m.connect() as c:
    assert c.execute('select current_database()').fetchone()[0]==db
   return
  except psycopg.OperationalError:time.sleep(1)
 raise RuntimeError('db not ready')
def start(n,port,db,source=False):
 args=['--network','host','-e','POSTGRES_PASSWORD','-e','POSTGRES_DB='+db]
 if source:args+=['--restart','unless-stopped','-v','solo_sample:/sample','-e','PGDATA=/sample/sub']
 img='sample:source' if source or n=='cleanold' else 'postgres:16-alpine'
 docker('run','-d','--name',n,*args,img,'postgres','-c','listen_addresses=127.0.0.1','-p',str(port))
 select(n,port,db)
def up(root,v):
 env=dict(os.environ,INV_MIGRATION_DSN='postgresql+psycopg:///?service=solo',PYTHONPATH=str(root/'tools'))
 run(sys.executable,'-m','alembic','upgrade',v,cwd=root,env=env)
def ref():
 with m.connect() as c:
  m.settings(c);return m.ref(c)
def action(act,*args,bad=False):
 if act not in ('backup','empty'):args=(*args,'--target',target)
 cmd=[sys.executable,str(tool),act,str(p/'backup'),str(p/'ref.json'),m.pin(r),*args]
 if act!='backup':cmd+=['--manifest',manifest]
 res=sp.run(cmd,capture_output=True)
 if bad:
  assert res.returncode==1 and b'MOVE_STOP' in res.stderr
  return
 if res.returncode:
  log('STOP',act,res.stderr.decode()[-115:]);raise RuntimeError(act)
 if act=='base':return
 return res.stdout.decode().split()[-1]
def restore():
 global target
 target=pin=action('empty')
 action('restore','--confirm',pin)
 return action('check')
def compose(*args):
 run('docker','compose','--project-name',os.environ['INV_RELEASE_COMPOSE_PROJECT'],'-f','docker-compose.prod.yml',*args)
def trial():
 global r,manifest,target
 start('clean',25432,'sample')
 up(repo,'0067')
 base=ref()
 d=p/'base.dump'
 m.durable(d,m.command('pg_dump','-w','-Fc'))
 start('basecopy',25436,'sample')
 with m.connect() as c:m.restore_roles.prepare(c,base['shape']['groups'])
 with m.connect() as c:guard=m.target_guard(c,m.identity(c))
 m.guarded_restore(d,guard)
 r={'67':ref()}
 up(repo,'0072');r['72']=ref()
 start('cleanold',25433,'sample')
 up(old,'0068');r['native']=ref()
 d=p/'original.dump'
 m.durable(d,m.command('pg_dump','-w','-Fc'))
 start('oldcopy',25437,'sample')
 with m.connect() as c:m.restore_roles.prepare(c,r['native']['shape']['groups'])
 with m.connect() as c:guard=m.target_guard(c,m.identity(c))
 m.guarded_restore(d,guard)
 r['68']=ref()
 m.durable(p/'ref.json',m.encode(r))
 log('REFERENCE_OK')
 start('former',25434,'sample',True)
 up(old,'0068')
 with m.connect() as c:seed(c,os.environ['FIXTURE_TENANT'],os.environ['INV_RECOVERY_EPOCH'],os.environ['TRIAL_NODE'])
 for n in ('api','observer'):
  docker('run','-d','--name','former-'+n,'--network','host','--restart','unless-stopped','--entrypoint','sleep','sample:source','infinity')
 for n in ('former-api','former-observer','former'):
  docker('update','--restart=no',n)
 original={n:docker('inspect','-f','{{.Id}}',n) for n in ('former','former-api','former-observer')}
 t=time.monotonic()
 (p/'started').write_text(str(t))
 docker('stop','-t','2','former-api','former-observer')
 run(sys.executable,str(tool),'precheck',str(p/'backup'),str(p/'ref.json'),m.pin(r))
 with m.connect() as c:
  c.execute('alter table public.workloads add constraint probe_check check (version>=0)')
 # Exercise actual backup mode in an independent empty directory.
 rejected=sp.run([sys.executable,str(tool),'backup',str(p/'rejected'),str(p/'ref.json'),m.pin(r)],capture_output=True)
 assert rejected.returncode==1 and b'source structure' in rejected.stderr and not (p/'rejected/manifest.json').exists()
 with m.connect() as c:c.execute('alter table public.workloads drop constraint probe_check')
 manifest=action('backup')
 log('CONSISTENT_BACKUP_OK')
 start('independent',25435,'saintvision')
 restore()
 independent=target
 with m.connect() as c:wrong_guard=m.target_guard(c,independent)
 log('INDEPENDENT_RESTORE_OK')
 with m.connect() as c:c.execute('revoke select(version) on public.workloads from inv_kernel')
 action('check',bad=True)
 log('SOURCE_CONSTRAINT_AND_RESTORE_GRANT_REFUSED')
 docker('stop','former')
 compose('up','-d','postgres','minio')
 start('freshtrial',25438,'saintvision')
 with m.connect() as c:m.restore_roles.prepare(c,r['68']['shape']['groups'])
 try:m.guarded_restore(p/'backup/snapshot.dump',wrong_guard)
 except sp.CalledProcessError as exc:assert b'target changed' in exc.stderr
 else:raise AssertionError('wrong target')
 with m.connect() as c:
  assert m.extras(c)==r['68']['shape']['groups'] and m.pc.inventory(c)==dict(tables=[],sequences=[])
 log('RESTORE_TARGET_REFUSED_GROUPS_RETAINED')
 select('dst',5432,'saintvision')
 confirm=restore()
 intended=target
 assert intended!=independent
 target=independent
 action('check',bad=True)
 action('apply','--confirm',confirm,bad=True)
 target=intended
 log('WRONG_TARGET_REFUSED')
 action('apply','--confirm','0'*64,bad=True)
 assert action('check')==confirm
 log('CONFIRM_REFUSED_UNCHANGED')
 # Abrupt client death after 0072 SQL, before COMMIT. The server must roll back.
 child=sp.run([sys.executable,str(tool.with_name('interrupt.py')),str(p),confirm])
 assert child.returncode==66
 assert action('check')==confirm
 log('INTERRUPT_72_ROLLED_BACK')
 with m.connect() as c:c.execute('create table public.extra(i int)')
 action('check',bad=True)
 with m.connect() as c:c.execute('drop table public.extra')
 assert action('check')==confirm
 action('apply','--confirm',confirm)
 action('verify','--expect',m.NEXT)
 target=independent
 action('verify','--expect',m.NEXT,bad=True)
 target=intended
 log('FORWARD_OK')
 os.environ['INV_MIGRATION_DSN']='postgresql+psycopg:///?service=solo'
 target=independent
 action('base','--confirm','APPROVE_72_TO_74',bad=True)
 target=intended
 action('base','--confirm','APPROVE_72_TO_74')
 action('verify','--expect',m.BASE)
 with m.connect() as c:assert c.execute("select rolname from pg_roles where rolcanlogin").fetchall()==[('postgres',)]
 log('ONLY_INSTALLER_LOGIN')
 log('BASE_OK')
 if os.environ['CASE']=='rollback':
  up(repo,'0091')
  action('verify','--expect',m.HEAD)
  compose('stop','postgres','minio')
  assert docker('inspect','-f','{{.State.Running}}','saintvision-postgres')=='false'
  assert docker('inspect','-f','{{.State.Running}}','saintvision-minio')=='false'
  assert not set(docker('ps','-a','--format','{{.Names}}').splitlines()).intersection({'saintvision-worker','saintvision-control-plane','saintvision-observer'})
  for n,cid in original.items():assert docker('inspect','-f','{{.Id}} {{.State.Running}}',n)==cid+' false'
  docker('start','former')
  select('former',25434,'sample')
  with m.connect() as c:
   m.settings(c);m.match(m.baseline(c,r,True),json.loads((p/'backup/manifest.json').read_bytes())['data'],'original')
  docker('start','former-api','former-observer')
  for n in ('former-api','former-observer','former'):
   docker('update','--restart=unless-stopped',n)
   assert docker('inspect','-f','{{.Id}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}}',n)==original[n]+' true unless-stopped'
  log('ORIGINAL_68_RESTARTED',round(time.monotonic()-t,2))
if __name__=='__main__':
 try:trial()
 except BaseException as e:
  import traceback
  log('FAIL',type(e).__name__,[(Path(i.filename).name,i.lineno) for i in traceback.extract_tb(e.__traceback__)[-5:]])
  raise
