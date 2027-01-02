"""Build only synthetic reference fingerprints in a disposable, offline-from-production lab."""
import os,sys,subprocess as sp,json,hashlib
from pathlib import Path
import move68 as m
assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
os.umask(0o077)
p=Path('/root/reference');p.mkdir()
pw=Path('/in/secret').read_text().strip()
def select(port):
 ini=p/f'{port}.ini';ini.write_text(f'[move]\nhost=127.0.0.1\nport={port}\ndbname=saintvision\nuser=postgres\n')
 auth=p/f'{port}.pass';auth.write_text(f'127.0.0.1:{port}:saintvision:postgres:{pw}\n')
 os.environ.update(PGSERVICE='move',PGSERVICEFILE=str(ini),PGPASSFILE=str(auth))
 with m.connect() as c:
  assert not m.extras(c) and m.pc.inventory(c)==dict(tables=[],sequences=[])
  print('FRESH',port,c.info.server_version,flush=True)
def up(root,rev):
 env=dict(os.environ,INV_MIGRATION_DSN='postgresql+psycopg:///?service=move',PYTHONPATH=root+'/tools:'+root+'/src')
 s=sp.run([sys.executable,'-B','-m','alembic','upgrade',rev],env=env,cwd=root,capture_output=True)
 if s.returncode:print('UPGRADE_STOP',rev,s.stderr.decode(errors='replace').splitlines()[-1][:90]);raise RuntimeError(rev)
def read(rev):
 with m.connect() as c:
  c.execute('set transaction isolation level repeatable read read only');m.settings(c)
  assert m.revision(c)==rev
  return m.ref(c)
def copy(port,rev):
 d=p/(rev+'.dump')
 with m.connect() as c:
  c.execute('set transaction isolation level repeatable read read only');m.settings(c)
  clean=m.ref(c);m.durable(d,m.dump(c,'-Fc'))
 select(port)
 with m.connect() as c:
  guard=m.target_guard(c,m.identity(c))
  m.restore_roles.prepare(c,clean['shape']['groups'])
 m.guarded_restore(d,guard)
 return read(rev)
select(35161);up('/legacy','0068')
r={'native':read(m.OLD),'68':copy(35162,m.OLD)}
with m.connect() as c:m.settings(c);m.baseline(c,r)
select(35163);up('/src','0067')
r['67']=copy(35164,'0067_audit_reader_revoke')
up('/src','0072');r['72']=read(m.NEXT)
m.durable(Path('/out/ref.json'),m.encode(r))
print('REFERENCE_OK',m.pin(r),m.pin(r['native']),m.pin(r['68']))
