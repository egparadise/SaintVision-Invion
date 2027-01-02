"""External rehearsal only. Supply private libpq service files, never a URL."""
import argparse, sys, os, runpy, json, hashlib, re, subprocess, stat
from pathlib import Path
import psycopg
from psycopg import sql
from sqlalchemy import create_engine
from alembic.migration import MigrationContext
from alembic.operations import Operations
import pc3_restore as pc
import restore_roles
OLD='0068_first_workspace_intent'
NEXT='0072_slo_reader'
BASE='0074_device_withdrawal'
HEAD='0091_single_operator_approval'
ROLE='inv_first_workspace_writer'
def need(ok,why):
 if not ok:raise ValueError(why)
def sha(b):return hashlib.sha256(b).hexdigest()
def encode(v):return json.dumps(v,sort_keys=True,separators=(',',':'),default=str).encode()
def pin(v):return sha(encode(v))
def durable(path,b):
 with path.open('xb') as f:
  f.write(b); f.flush(); os.fsync(f.fileno())
 if os.name=='posix':
  fd=os.open(path.parent,os.O_DIRECTORY)
  try:os.fsync(fd)
  finally:os.close(fd)
def one(c,q):return c.execute(q).fetchone()[0]
def revision(c):
 r=c.execute('select version_num from public.alembic_version').fetchall()
 need(len(r)==1,'head');return r[0][0]
def identity(c,online=False):
 need(one(c,"select current_user=session_user and current_user='postgres' and not pg_is_in_recovery() and current_setting('server_version_num')::int/10000=16"),'not dedicated PG16')
 need(online or not one(c,"select exists(select from pg_prepared_xacts) or exists(select from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() and backend_type='client backend')"),'other sessions')
 need(not one(c,"select exists(select from pg_db_role_setting) or exists(select from pg_largeobject_metadata) or exists(select from pg_subscription) or exists(select from pg_replication_slots)"),'unsupported dependencies')
 need(one(c,"select datconnlimit=-1 and dattablespace=(select oid from pg_tablespace where spcname='pg_default') from pg_database where datname=current_database()"),'db settings')
 return pin(c.execute("select system_identifier::text,current_database(),oid from pg_control_system(),pg_database where datname=current_database()").fetchone())
def system(c):return pin(one(c,'select system_identifier::text from pg_control_system()'))
def settings(c):
 c.execute("set local search_path=pg_catalog")
 c.execute("set local lock_timeout='5s'")
 c.execute("set local timezone='UTC'")
 c.execute("set local datestyle='ISO, YMD'")
 c.execute("set local extra_float_digits=3")
 c.execute("set local intervalstyle=postgres")
 need(one(c,"select current_setting('session_replication_role')='origin'"),'trigger settings')
def command(*args):
 return subprocess.run(args,check=True,capture_output=True,stdin=subprocess.DEVNULL).stdout
def dump(c,*args):
 return command('pg_dump','-w','--snapshot='+one(c,'select pg_export_snapshot()'),*args)
def schema(c):
 # Pin both clients to the same build. Only the random psql restrict key varies.
 s=dump(c,'--schema-only')
 s=re.sub(rb"(?m)^\\(?:un)?restrict [a-zA-Z0-9]+\r?$",b"",s)
 return sha(re.sub(rb'(?m)^-- Dumped from database version [^\n]+\n',b'',s,count=1))
def extras(c,source=False):
 roles=c.execute("""select rolname,rolinherit,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig from pg_roles where rolname !~ '^pg_' and rolname<>'postgres' order by rolname""").fetchall()
 groups={};logins=set()
 for n,inherit,login,*other in roles:
  need(other==[False]*5+[-1,None,None],'role flags')
  if login:
   need(source and inherit,'unexpected login');logins.add(n)
  else:groups[n]=inherit
 members=c.execute("""select m.rolname,g.rolname,a.admin_option,a.inherit_option,a.set_option from pg_auth_members a join pg_roles m on m.oid=member join pg_roles g on g.oid=roleid where m.rolname !~ '^pg_' or g.rolname !~ '^pg_'""").fetchall()
 need(len(members)==len(logins) and {x[0] for x in members}==logins and all(x[1] in ('inv_app','inv_kernel') and x[2:]==(False,True,True) for x in members),'membership')
 if logins:
  need(not c.execute("select 1 from pg_shdepend d join pg_roles r on r.oid=d.refobjid where d.refclassid='pg_authid'::regclass and r.rolname=any(%s) and d.dbid=(select oid from pg_database where datname=current_database())",(list(logins),)).fetchall(),'login dependencies')
 need(not one(c,"select exists(select from pg_shdepend where refclassid='pg_authid'::regclass and refobjid=(select oid from pg_roles where rolname='inv_first_workspace_writer') and dbid<>(select oid from pg_database where datname=current_database()))"),'shared writer')
 return groups
def catalog(c):
 q={
 'relation':"select c.oid::regclass::text,relkind,relrowsecurity,relforcerowsecurity,relowner::regrole::text from pg_class c where relkind in ('r','p','S','v','m','f') and relnamespace in (N)",
 'column':"select attrelid::regclass::text||'.'||attname,format_type(atttypid,atttypmod),attnotnull,pg_get_expr(adbin,adrelid),attidentity,attgenerated from pg_attribute join pg_class on attrelid=oid left join pg_attrdef on adrelid=attrelid and adnum=attnum where attnum>0 and not attisdropped and relkind in ('r','p','v','m','f') and relnamespace in (N)",
 'constraint':"select conrelid::regclass::text||'.'||conname,pg_get_constraintdef(oid),convalidated from pg_constraint where connamespace in (N)",
 'function':"select oid::regprocedure::text,encode(sha256(convert_to(pg_get_functiondef(oid),'UTF8')),'hex'),proowner::regrole::text,prosecdef from pg_proc where pronamespace in (N) and prokind in ('f','p')",
 'policy':"select schemaname||'.'||tablename||'.'||policyname,permissive,roles,cmd,qual,with_check from pg_policies",
 'role':"select rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls,rolconfig from pg_roles where rolname !~ '^pg_'",
 'membership':"select roleid::regrole::text,member::regrole::text,grantor::regrole::text,admin_option,inherit_option,set_option from pg_auth_members",
 'index':"select schemaname||'.'||indexname,indexdef from pg_indexes where schemaname not in ('pg_catalog','information_schema')",
 'trigger':"select tgrelid::regclass::text||'.'||tgname,pg_get_triggerdef(oid),tgenabled from pg_trigger where not tgisinternal",
 'view':"select oid::regclass::text,pg_get_viewdef(oid),reloptions from pg_class where relkind in ('v','m') and relnamespace in (N)"}
 for name,src,key,acl,cond in [('rel','pg_class','oid::regclass','relacl','relnamespace'),('col','pg_attribute',"attrelid::regclass::text||'.'||attname",'attacl','(select relnamespace from pg_class where oid=attrelid)'),('proc','pg_proc','oid::regprocedure','proacl','pronamespace'),('schema','pg_namespace','nspname','nspacl','oid')]:
  q['acl_'+name]=f"select {key}::text,grantor::regrole::text,case when grantee=0 then 'PUBLIC' else grantee::regrole::text end,privilege_type,is_grantable from {src},lateral aclexplode({acl}) where {cond} in (N)"
 return {k:sorted(json.dumps(r,ensure_ascii=False,default=str) for r in c.execute(sql.replace('(N)',"(select oid from pg_namespace where nspname !~ '^pg_' and nspname <> 'information_schema')"))) for k,sql in q.items()}

def effective(c):
 # Evaluate inherited and owner rights as well as separately checking raw ACLs.
 ds={}
 for fn,rel,key,where,perms in [
 ('table','pg_class c','c.oid::regclass::text',"c.relkind in ('r','p','v','m','f')","SELECT INSERT UPDATE DELETE TRUNCATE REFERENCES TRIGGER"),
 ('column','pg_class c join pg_attribute a on a.attrelid=c.oid','c.oid::regclass::text||\'.\'||a.attname',"c.relkind in ('r','p','v','m','f') and a.attnum>0 and not a.attisdropped","SELECT INSERT UPDATE REFERENCES"),
 ('sequence','pg_class c','c.oid::regclass::text',"c.relkind='S'","SELECT USAGE UPDATE"),
 ('function','pg_proc c','c.oid::regprocedure::text','true','EXECUTE'),
 ('schema','pg_namespace c','c.nspname','true','USAGE CREATE')]:
  ns={'schema':'c.oid','function':'c.pronamespace'}.get(fn,'c.relnamespace')
  arg='a.attnum,' if fn=='column' else ''
  q=f"""select r.rolname,{key},p from {rel} cross join pg_roles r cross join unnest(%s::text[]) p
   where (not r.rolcanlogin or r.rolname='postgres') and r.rolname !~ '^pg_' and {where}
   and {ns} in (select oid from pg_namespace where nspname !~ '^pg_' and nspname<>'information_schema')
   and has_{fn}_privilege(r.oid,c.oid,{arg}p)"""
  ds[fn]=pin(sorted(c.execute(q,(perms.split(),)).fetchall()))
 return ds
def shape(c,source=False):
 d=catalog(c)
 del d['role'],d['membership']
 return dict(effective=effective(c),catalog={k:pin(v) for k,v in d.items()},groups=extras(c,source),props=pc.database_properties(c),acl=pc.db_acl(c),extensions=c.execute("select extname,extversion from pg_extension order by 1").fetchall())
def data(c,cols=None):
 inv=pc.inventory(c)
 inv['tables']=[t for t in inv['tables'] if t[:2]!=['public','alembic_version']]
 need(not one(c,'select exists(select from pg_largeobject_metadata)'),'large objects')
 if cols is None:
  cols=[[a,b,[r[0] for r in c.execute('select attname from pg_attribute where attrelid=%s::regclass and attnum>0 and not attisdropped order by attnum',(sql.Identifier(a,b).as_string(c),))]] for a,b,n in inv['tables']]
 rows=[]
 for a,b,names in cols:
  q=sql.SQL("""select encode(sha256(convert_to(row_to_json(x)::text,'UTF8')),'hex') as h from (select {} from only {}) x order by 1 """).format(sql.SQL(',').join(map(sql.Identifier,names)),sql.Identifier(a,b))

  h=hashlib.sha256();count=0
  with c.cursor(name='fingerprints') as cur:
   cur.execute(q)
   for row in cur:h.update(row[0].encode());count+=1
  rows.append([a,b,count,h.hexdigest()])
 return dict(columns=cols,rows=rows,sequences=inv['sequences'])
def match(got,expected,label):
 need(pin(got)==pin(expected),label)
def ref(c,source=False):
 return {'shape':shape(c,source),'schema':schema(c)}
def baseline(c,r,source=False):
 need(revision(c)==OLD,'source version')
 got=ref(c,source)
 match(got,r['native' if source else '68'],'source structure')
 match(r['native']['shape']['effective'],r['68']['shape']['effective'],'effective privileges')
 for k,v in r['native']['shape'].items():
  if k!='catalog':match(v,r['68']['shape'][k],'unapproved restore delta')
 for k,v in r['native']['shape']['catalog'].items():
  if k not in ('constraint','acl_rel'):match(v,r['68']['shape']['catalog'][k],'unapproved catalog delta')
 return data(c)
def remove(c):
 for tab in 'projects users project_members workspaces workloads runs'.split():c.execute('drop policy first_workspace_writer_tenant on public.'+tab)
 c.execute('drop function inv.append_first_workspace_intent(text,text,jsonb,text,text,text,bigint),inv.append_first_workspace_run(text,text,text,text,bigint,bigint,text,text)')
 for schema_name,table,col,priv in c.execute("""select table_schema,table_name,column_name,privilege_type from information_schema.column_privileges where grantee='inv_first_workspace_writer'""").fetchall():
  need(priv in ('INSERT','SELECT','UPDATE'),'privilege')
  c.execute(sql.SQL('revoke {}({}) on {} from inv_first_workspace_writer').format(sql.SQL(priv),sql.Identifier(col),sql.Identifier(schema_name,table)))
 c.execute('revoke usage on schema inv,public from inv_first_workspace_writer')
 c.execute('revoke select(version,node_id) on public.workspaces from inv_kernel')
 c.execute('revoke select(version) on public.workloads from inv_kernel')
 c.execute('drop role inv_first_workspace_writer')
def locked(c):
 for a,b,n in pc.inventory(c)['tables']:
  c.execute(sql.SQL('lock table only {} in share row exclusive mode nowait').format(sql.Identifier(a,b)))
def inspect(c,r,m):
 target=identity(c)
 need(system(c)!=m['origin'] and one(c,"select current_database()='saintvision'"),'wrong target')
 got=baseline(c,r);match(got,m['data'],'row or sequence mismatch')
 return pin([target,pin(r),pin(m),got])
def forward(c,conn,r,m,confirm):
 need(sha(Path("migrations/versions/0072_slo_reader.py").read_bytes())=="dcce1188b0fe39d4e5ce9416124f480ef2e8112c59e28602df7a922e3c929807","0072 pin")
 locked(c)
 need(confirm==inspect(c,r,m),'confirmation')
 remove(c)
 match(shape(c),r['67']['shape'],'base structure')
 c.execute("set local search_path=public")
 with Operations.context(MigrationContext.configure(conn)):
  runpy.run_path('migrations/versions/0072_slo_reader.py')['upgrade']()
 settings(c)
 match(shape(c),r['72']['shape'],'destination structure')
 match(data(c,m['data']['columns']),m['data'],'changed rows')
 need(c.execute('update public.alembic_version set version_num=%s where version_num=%s',(NEXT,OLD)).rowcount==1,'head write')
def connect():
 return psycopg.connect('',autocommit=False)
def private(path,folder=False):
 need(path.is_absolute() and path.resolve()==path,'path')
 for p in (path,*path.parents):
  s=p.lstat()
  need(s.st_uid in (0,os.geteuid()) and not s.st_mode&0o022 and not stat.S_ISLNK(s.st_mode),'unsafe path')
 s=path.lstat()
 need((stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode) and s.st_nlink==1) and s.st_uid==os.geteuid() and not s.st_mode&0o077,'unsafe input')
def target_guard(c,approved):
 need(approved==identity(c),'target pin')
 cluster,db,oid=c.execute("select system_identifier::text,current_database(),oid from pg_control_system(),pg_database where datname=current_database()").fetchone()
 return sql.SQL("""do $guard$begin if not exists(select from pg_control_system(),pg_database where system_identifier::text={} and datname=current_database() and datname={} and oid={} and current_user='postgres' and not pg_is_in_recovery()) then raise exception 'target changed'; end if; end;$guard$;
""").format(sql.Literal(cluster),sql.Literal(db),sql.Literal(oid)).as_bytes(c)
def guarded_restore(arc,guard):
 script=command('pg_restore','--exit-on-error','--file=-',str(arc))
 subprocess.run(['psql','-X','-w','-q','-v','ON_ERROR_STOP=1','--single-transaction','-f','-'],
                input=guard+script+b'\n'+guard,capture_output=True,check=True)
def run(a):
 os.umask(0o077)
 for k in list(os.environ):
  if k.startswith('PG') and k not in ('PGSERVICE','PGSERVICEFILE','PGPASSFILE'):del os.environ[k]
 need(os.environ.get('PGSERVICE'),'private service')
 for k in ('PGSERVICEFILE','PGPASSFILE'):
  f=Path(os.environ[k]);private(f);s=f.lstat()
  need(f.is_absolute() and stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid() and not s.st_mode&0o077,'private service files')
 private(a.reference);private(a.directory.parent,True)
 r=json.loads(a.reference.read_bytes());need(pin(r)==a.refpin,'reference pin')
 path=a.directory;arc=path/'snapshot.dump';meta=path/'manifest.json'
 if a.action=='precheck':
  with connect() as c:
   c.execute('set transaction isolation level repeatable read read only');settings(c)
   identity(c,online=True);baseline(c,r,True)
   print('SOURCE_68_OK')
  return
 if a.action=='backup':
  path.mkdir(mode=0o700)
  with connect() as c:
   c.execute('set transaction isolation level repeatable read read only');settings(c)
   identity(c);d=baseline(c,r,True)
   durable(arc,dump(c,'-Fc'))
   m=dict(origin=system(c),data=d,archive=sha(arc.read_bytes()),ref=a.refpin)
   durable(meta,encode(m));print('BACKUP_68',pin(m))
  return
 private(path,True);private(meta);private(arc)
 m=json.loads(meta.read_bytes());need(pin(m)==a.manifest and m['ref']==a.refpin,'manifest pin')
 if a.action=='base':
  from sqlalchemy import event,Engine
  from alembic import command as alembic
  from alembic.config import Config
  need(a.confirm=='APPROVE_72_TO_74','confirmation')
  seen=[]
  def guard(conn,rev):
   c=conn.connection.driver_connection
   target_guard(c,a.target)
   need(revision(c)==rev,'destination')
   seen.append(rev)
  @event.listens_for(Engine,'begin')
  def beginning(conn):guard(conn,NEXT)
  @event.listens_for(Engine,'commit')
  def committing(conn):guard(conn,BASE)
  alembic.upgrade(Config('alembic.ini'),BASE)
  need(seen==[NEXT,BASE],'migration connection')
  return
 if a.action=='restore':
  need(sha(arc.read_bytes())==m['archive'],'archive pin')
  with connect() as c:
   settings(c);target=identity(c)
   need(system(c)!=m['origin'] and one(c,"select current_database()='saintvision'") and not extras(c) and pc.inventory(c)==dict(tables=[],sequences=[]),'nonempty or original')
   need(target==a.confirm==a.target,'target confirmation')
   guard=target_guard(c,a.target)
   restore_roles.prepare(c,r['68']['shape']['groups'])
  guarded_restore(arc,guard)
 if a.action=='apply':
  from sqlalchemy.pool import NullPool
  engine=create_engine('postgresql+psycopg://',creator=connect,poolclass=NullPool)
  with engine.begin() as conn:
   c=conn.connection.driver_connection
   settings(c);target_guard(c,a.target);forward(c,conn,r,m,a.confirm)
   target_guard(c,a.target)
  with connect() as c:
   settings(c);target_guard(c,a.target);need(revision(c)==NEXT,'destination')
  print('FORWARD_72_OK')
  return
 with connect() as c:
  c.execute('set transaction isolation level repeatable read read only');settings(c)
  if a.action!='empty':target_guard(c,a.target)
  if a.action=='empty':
   need(system(c)!=m['origin'] and one(c,"select current_database()='saintvision'") and not extras(c) and pc.inventory(c)==dict(tables=[],sequences=[]),'not fresh')
   print('EMPTY_TARGET',identity(c))
  elif a.action=='verify':
   need(a.expect in (NEXT,BASE,HEAD) and revision(c)==a.expect and system(c)!=m['origin'],'destination')
   got=data(c,m['data']['columns']);match(got['rows'],m['data']['rows'],'row changes')
   need(all(s in got['sequences'] for s in m['data']['sequences']),'sequence changes')
   print('ORIGINAL_ROWS_OK',revision(c))
  else:print('RESTORED_68' if a.action=='restore' else 'CHECK_68',inspect(c,r,m))
if __name__=='__main__':
 p=argparse.ArgumentParser()
 p.add_argument('action',choices=['base','precheck','backup','restore','empty','check','apply','verify'])
 p.add_argument('directory',type=Path)
 p.add_argument('reference',type=Path)
 p.add_argument('refpin')
 p.add_argument('--target');p.add_argument('--expect');p.add_argument('--manifest');p.add_argument('--confirm')
 try:run(p.parse_args())
 except Exception as e:
  print('MOVE_STOP',type(e).__name__,str(e) if type(e)==ValueError and str(e) in ('other sessions','target pin','source structure','effective privileges','changed rows','confirmation','row or sequence mismatch','base structure','destination structure') else '',file=sys.stderr);sys.exit(1)
