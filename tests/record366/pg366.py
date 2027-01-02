import os,sys,subprocess,time,hashlib,re,json,shutil
from pathlib import Path
import psycopg,pexpect
assert os.geteuid()==0 and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
p=Path(__file__).resolve().parent
def h(f):return hashlib.sha256(f.read_bytes()).hexdigest()
os.umask(0o077)
home=Path('/root/test366')
home.mkdir()
tool=Path('/root/sv-tools/db-move/replace_guard.py')
tool.parent.mkdir(parents=True)
shutil.copyfile(p/'replace_guard.py',tool)
assert h(tool)=='b0b0813420a040d319ace2d0eae93eb5e96eaf2a5fb3e89a050a0b1722116e56'
word=os.urandom(18).hex()
box=subprocess.check_output(['docker','run','-d','-e','POSTGRES_PASSWORD','-e','POSTGRES_DB=sample','-p','127.0.0.1:25434:5432','postgres@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9'],env=dict(os.environ,POSTGRES_PASSWORD=word),text=True).strip()
for i in range(60):
 try:
  db=psycopg.connect(host='127.0.0.1',port=25434,user='postgres',dbname='sample',password=word,autocommit=True)
  break
 except psycopg.OperationalError:time.sleep(1)
assert db.info.port==25434 and db.execute('select inet_server_port()').fetchone()==(5432,)
sys.path.insert(0,str(p))
import replace_guard as rg
db.execute("""create schema inv; create table public.alembic_version(version_num text); insert into public.alembic_version values('0068_first_workspace_intent');
create table inv.nodes(tenant_id text,node_id text,status text,recovery_epoch text,heartbeat_at timestamp);
insert into inv.nodes values('tenant','node','online','epoch',now());""")
for name in rg.TABLES:
 db.execute('create table '+name+'(workload jsonb,snapshot bytea)')
db.execute("insert into public.workspaces values('{}',null)")
def fill(name,**kw):
 text=(p/name).read_text()
 for k,v in kw.items():
  text,n=re.subn("(?m)(?<![A-Za-z0-9_])"+k+"='<[^']+>'",k+"='"+v+"'",text)
  assert n==1
 return text
def run(nb,folder,**kw):
 script=home/'test.bash'
 script.write_text(fill('T0.1')+'\n'+fill('T1.1',PRIVATE=str(folder),REPO=str(p.parents[1]),APPROVED_SHA='825de23c349467ee959921bf426ded0194bdb7a8')+'\n'+fill(nb+'.1',**kw))
 proc=pexpect.spawn('/bin/bash',[str(script)],encoding='utf8',timeout=330)
 if nb=='323':
  proc.expect_exact('화면에 나오지 않음): ')
  proc.sendline(word)
 proc.expect(pexpect.EOF)
 msg=proc.before.replace('\r','')
 proc.close()
 assert word not in msg and 'Traceback' not in msg and '종료 코드 '+str(proc.exitstatus) in msg
 return proc.exitstatus,msg
r,msg=run('323',home,STEP='old',DB=box,DB_NAME='sample',OUT='none',PIN='none')
assert r==0 and 'MOVE_DB_OPEN old sample' in msg
print('MOVE_DB_OPEN_OK 25434 5432',flush=True)
dest=home/'space.json'
r,msg=run('366',home)
assert r and 'offline' in msg and not dest.exists()
db.execute("update inv.nodes set status='offline'")
r,msg=run('366',home)
assert r==0 and 'REPLACE_REVIEW '+h(dest) in msg and msg.count('REPLACE_COUNT ')==16 and 'REPLACE_COUNT public.workspaces 1' in msg
assert json.loads(dest.read_bytes())['nodeHistory'][0]==1
print('NB366_RECORD_OK',h(p/'366.1'),flush=True)
for folder in (home,home/'interrupted'):
 if folder!=home:
  folder.mkdir()
  (folder/'space.json').write_bytes(b'{')
 target=folder/'space.json'
 before=h(target)
 r,msg=run('366',folder)
 assert r and '이미 있습니다' in msg and h(target)==before
print('NB366_REFUSED online existing interrupted')

