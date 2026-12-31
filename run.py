import subprocess as sp, os, json, sys, hashlib, tempfile, pathlib, shutil
from pathlib import Path
R=Path.cwd()
B=R/'bin'
B.mkdir()
os.environ.update(PATH=str(B)+':'+os.environ['PATH'],OPERATOR='fixture',SOURCE_OID='42',TARGET_SERVICE='target',PGDATABASE='target',SOURCE_DSN='fixture',INV_RELEASE_BACKUP_RECEIPT='fixture',INV_RELEASE_ROLLBACK_MANIFEST='fixture')
def cmd(*a,**kw):
 return sp.check_output(a,stderr=sp.DEVNULL,**kw).decode().strip()
def put(p,s,mode=0o600):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(s);p.chmod(mode)
def stub(n,s):put(B/n,'#!/bin/bash\n'+s+'\n',0o755)
stub('docker','echo "docker $*" >> "$TRACE"; exit 0')
stub('systemctl','''case "$*" in
 *"$UNIT"*) if [ "$TIMER" = unavailable ]; then exit 1; fi; if [ "$TIMER" = empty ]; then exit 0; fi; echo "$TIMER";;
 *) echo inactive;;
esac''')
stub('curl','if [[ "$*" == *readyz* ]]; then exit "$READY"; fi\nexec /usr/bin/curl "$@"')
stub('python','''case "$*" in
 *--prepare-source-oid*) op=prepare;;
 *sync-reader*) op=sync;;
 *--expect*) op=check;;
 *) op=rebind;;
esac
echo "$op" >> "$TRACE"
if [ "$op" = "$FAIL" ]; then exit 7; fi
exit 0''')
stub('pg_restore','echo "restore" >> "$TRACE"; exec /usr/bin/pg_restore "$@"')
stub('pin','echo "OK"; while read -r q; do case "$q" in GETPIN*) echo "D fixture-only";; BYE*) exit;; esac; echo OK; done')
stub('gpg','''if [[ "$*" == *--quick-generate-key* ]]; then
echo generate >> "$TRACE"
echo "pinentry-program $(command -v pin)" > "$2/gpg-agent.conf"
if [[ "$GPG_TTY" != /dev/* ]]; then echo invalid-tty >> "$TRACE"; fi
fi
exec /usr/bin/gpg "$@"''')
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
issues=[]
def check(label,ok):
 print('CHECK',label,'PASS' if ok else 'FAIL',flush=True)
 if not ok:issues.append(label)
def run(key,label,stdin='',**env):
 script=R/(key+'.sh')
 r=sp.run(['script','-qec','bash '+str(script),'/dev/null'],input=stdin.encode(),env=dict(os.environ,TRACE=str(trace),TIMER='3',READY='0',FAIL='none')|env,stdout=sp.PIPE,stderr=sp.STDOUT,timeout=45)
 if r.returncode and ('good' in label or label.endswith('-key')): print('diagnostic', [k for k in ['not found','No such','permission','failed','error','invalid','agent','pinentry','denied','mount','not a tty','not available','not match','exists','terminal','lsof_code=','gpg:','certificate'] if k in r.stdout.decode(errors='replace')])
 calls=trace.read_text().splitlines() if trace.exists() else []
 trace.unlink(missing_ok=True)
 print(label,'exit',r.returncode,'calls',[c.split()[0] for c in calls],flush=True)
 return r.returncode,r.stdout.decode(errors='replace'),calls
def rejected(key,label,**env):
 rc,o,c=run(key,label,**env)
 check(label,rc!=0 and '_OK' not in o and not c)
def db(name):
 return cmd('psql','-XAt','-d',name,'-c',"select count(*) from pg_tables where tablename='sample'")
put(R/'services','[target]\ndbname=target\n[other]\ndbname=other\n')
os.environ['PGSERVICEFILE']=str(R/'services')
for n in ['target','other','source']:
 cmd('createdb',n)
cmd('psql','-d','source','-c','create table sample(i int)')
sid=cmd('psql','-XAt','-d','target','-c','select system_identifier from pg_control_system()')
assert sid.isdigit()
os.environ.update(EXPECTED_TARGET_DB='target',EXPECTED_TARGET_SYSTEM_ID=sid)
archive=R/'fixture.dump'
cmd('pg_dump','-Fc','-f',archive,'source')
for i in ('routine','field'):
 with tempfile.TemporaryDirectory(dir=R) as tmp:
  os.chdir(tmp);trace=Path('trace')
  for k in ['check','sync']:
   rc,o,c=run(i+k,i+k)
   check(i+k,not rc and c==[k])
  Path('linked').symlink_to(archive)
  rejected(i,'unset-'+i,TARGET_SERVICE='',VERIFIED_ARCHIVE=str(archive))
  for test,opts in [('prepare-error',dict(FAIL='prepare')),('missing',dict(VERIFIED_ARCHIVE='missing')),('wrong-target',dict(TARGET_SERVICE='other')),('wrong-system',dict(EXPECTED_TARGET_SYSTEM_ID=str(int(sid)+1))),('unreachable',dict(TARGET_SERVICE='no_such_fixture')),('link',dict(VERIFIED_ARCHIVE='linked')),('bad-archive',dict(VERIFIED_ARCHIVE='empty')),('good',{})]:
   put('empty','bad')
   rc,o,c=run(i,i+'-'+test,**(dict(VERIFIED_ARCHIVE=str(archive))|opts))
   if test=='good':ok=not rc and c==['prepare','restore','rebind'] and db('target')=='1'
   elif test=='bad-archive':ok=rc and c==['prepare','restore']
   elif test=='prepare-error':ok=rc and c==['prepare']
   else:ok=rc and not c
   check(i+'-'+test,ok and db('other')=='0' and (test=='good' or db('target')=='0'))
   for n in ['target','other']:cmd('psql','-d',n,'-c','drop table if exists sample')
  os.chdir(R)

trace=R/'trace'
put('deploy/release/fixture-services.sh','echo "$1" >> "$TRACE"; if [ "$1" = "$FAIL" ]; then exit 3; fi')
rejected('rollback','missing-env')
for var in ['INV_RELEASE_ROLLBACK_MANIFEST','INV_RELEASE_BACKUP_RECEIPT']:
 put('previous.env',var+'=\n')
 rejected('rollback','cleared-'+var)
put('previous.env','true')
for fail in ['config','rollback','none']:
 rc,o,c=run('rollback','rollback-'+fail,FAIL=fail)
 check('rollback-'+fail,c==['config','rollback','ps'][:{'config':1,'rollback':2,'none':3}[fail]] and (rc==0)==(fail=='none'))
rejected('stop','no-config',TLS_ENV_FILE='missing')
for unit in ['sv-upload-'+s+'.'+kind for s in ['maintain','writer'] for kind in ['timer','service']]:
 for t in ['unavailable','empty','active','activating','failed','inactive']:
  rc,o,c=run('stop',unit+t,TLS_ENV_FILE='previous.env',TIMER=t,UNIT=unit)
  check(unit+t,(not rc and len(c)==1) if t=='inactive' else rc and not c)
def cert(folder,cn):
 folder.mkdir()
 cmd('openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',folder/'key.pem','-out',folder/'fullchain.pem','-days','30','-subj','/CN='+cn,'-addext','subjectAltName=DNS:'+cn)
for name in ['missing-env-file','missing-cert','bad-pin','wrong-name','missing-key','missing-old','occupied','good']:
 with tempfile.TemporaryDirectory(dir=R) as tmp:
  cur,nxt,old=[Path(tmp)/s for s in ['active','next','old']]
  cert(cur,'fixture.invalid');cert(nxt,'wrong.invalid' if name=='wrong-name' else 'fixture.invalid')
  if name!='missing-old':old.mkdir()
  if name=='occupied':put(old/'fullchain.pem','keep')
  if name=='missing-cert':(nxt/'fullchain.pem').unlink()
  if name=='missing-key':(nxt/'key.pem').unlink()
  put('tls.env',f'INV_UPLOAD_TLS_DIR={cur}\nINV_UPLOAD_CA={nxt}/fullchain.pem\n')
  before=[digest(cur/f) for f in ['key.pem','fullchain.pem']]
  server=None
  if name=='good':
   server=sp.Popen(['openssl','s_server','-accept','127.0.0.1:9444','-cert',nxt/'fullchain.pem','-key',nxt/'key.pem','-www'],stdout=sp.DEVNULL,stderr=sp.DEVNULL)
  sh=R/'rotate-upload-tls.sh';src=sh.read_text()
  if name=='bad-pin':put(sh,src+'\n')
  try:rc,o,c=run('rotate',name,TLS_ENV_FILE='absent' if name=='missing-env-file' else 'tls.env',NEXT=str(nxt),OLD=str(old))
  finally:
   put(sh,src)
   if server:server.terminate();server.wait()
  if name=='good':ok=not rc and 'UPLOAD_TLS_ROTATE_OK' in o and all(digest(cur/f)==digest(nxt/f) and digest(old/f)==b for f,b in zip(['key.pem','fullchain.pem'],before))
  else:ok=rc and not c and not (old/'key.pem').exists() and before==[digest(cur/f) for f in ['key.pem','fullchain.pem']] and (name!='occupied' or (old/'fullchain.pem').read_text()=='keep')
  check(name,ok)
for prefix in ['guide','book']:
 with tempfile.TemporaryDirectory(dir=R) as tmp:
  os.chdir(tmp);trace=Path(tmp)/'trace'
  os.environ['LAB']=tmp
  root=Path('program');key=Path('usb/gpg-r7');s=Path('incoming')
  m=root/'manifest';f=s/'bundle/watch.py'
  put(f,'fixture\n');manifest=digest(f)+'  watch.py\n'
  pin=hashlib.sha256(manifest.encode()).hexdigest()
  for suffix in ['place','pre','key','import']:
   p=R/(prefix+suffix+'.sh')
   put(p,p.read_text().replace('SYNTHETIC_PIN',pin))
  for test in ['occupied','bad-hash','no-manifest','missing','good']:
   shutil.rmtree(root,ignore_errors=True)
   put(s/'manifest','wrong' if test=='bad-hash' else manifest)
   if test=='no-manifest':(s/'manifest').unlink()
   if test=='occupied':put(m,'keep')
   if test=='missing':f.unlink()
   else:put(f,'fixture\n')
   rc,o,c=run(prefix+'place',prefix+test)
   dest=root/'bundle/watch.py'
   if test=='good':ok=not rc and dest.read_text()=='fixture\n' and '배치_OK' in o
   else:ok=rc and not dest.exists() and '_OK' not in o and (test!='occupied' or m.read_text()=='keep')
   check(prefix+'-'+test,ok)
  Path('backup').mkdir()
  for test in ['ready-error','checksum','good']:
   put(dest,'bad' if test=='checksum' else 'fixture\n')
   rc,o,c=run(prefix+'pre',prefix+test,READY='22' if test=='ready-error' else '0')
   check(prefix+'-pre-'+test,(not rc and '사전확인_OK' in o) if test=='good' else rc and not c and '_OK' not in o)
  Path('usb').mkdir()
  rc,o,c=run(prefix+'key',prefix+'-unmounted')
  check(prefix+'-unmounted',rc and not c and not key.exists())
  cmd('sudo','mount','-t','tmpfs','-o',f'uid={os.getuid()},mode=0700','tmpfs','usb')
  try:
   rc,o,c=run(prefix+'key',prefix+'-key')
   check(prefix+'-tty','invalid-tty' not in c)
   check(prefix+'-key',not rc and '공개키_OK' in o and Path('public-r7.asc').stat().st_size>0)
   if not rc:
    shutil.copy('public-r7.asc',root)
    ids=[l.split(':')[9] for l in cmd('/usr/bin/gpg','--homedir',key,'--with-colons','--with-subkey-fingerprint','--list-keys').splitlines() if l.startswith('fpr:')]
    for test in ['mismatch','good']:
     rc,o,c=run(prefix+'import',prefix+test,('\n'.join(ids) if test=='good' else 'wrong\nwrong')+'\n')
     check(prefix+'-import-'+test,(not rc and '암호화_OK' in o and (root/'drill-r7/fixture.gpg').stat().st_size>0) if test=='good' else rc and not (root/'drill-r7').exists())
     cmd('gpgconf','--homedir',root/'public-r7','--kill','all')
     shutil.rmtree(root/'public-r7')
  finally:
   sp.run(['gpgconf','--homedir',key,'--kill','all'],stderr=sp.DEVNULL)
   cmd('sudo','umount','usb')
  os.chdir(R)
print('ISSUES',issues)
sys.exit(bool(issues))
