import os,subprocess as sp,tempfile,hashlib,json,shutil,sys
from pathlib import Path
R=Path.cwd()
bad=[]
def put(p,s,mode=0o600):
 p=Path(p);p.parent.mkdir(exist_ok=True,parents=True);p.write_text(s);p.chmod(mode)
def run(*args,**kw):return sp.check_output(args,stderr=sp.DEVNULL,**kw).decode().strip()
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def test(n,tag,good=True,guard=lambda:True,ps='',env={},root=False):
 b=(R/f'{n}.cmd').read_text()
 if n=='extra8':put('init.py',b);args=['python3','init.py','initial.json']
 elif n==463:put('demo.py',b);args=['python3','demo.py']
 elif ps:
  put('trial.ps1',ps+'\n'+b.replace('SYNTHETIC_PIN',sha('pin') if tag!='bad-pin' else '0'*64))
  args=['pwsh','-NoProfile','-File','trial.ps1']
 else:args=(['sudo','-E'] if root else [])+['bash','-c',b]
 r=sp.run(args,capture_output=True,timeout=40,env=dict(os.environ)|env)
 trace=Path('calls')
 calls=trace.read_text().splitlines() if trace.exists() else []
 passed=((r.returncode==0)==good and guard())
 print('AUDIT',n,tag,r.returncode,','.join(calls) or '-', 'PASS' if passed else 'FAIL')
 if not passed:bad.append((n,tag))
 trace.unlink(missing_ok=True)
 return r
def shim(name,s):
 put('bin/'+name,'#!/bin/bash\n'+s+'\n',0o755)
def no(t):return lambda:not Path('calls').exists() or t not in Path('calls').read_text()
def start():
 p=tempfile.mkdtemp();os.chdir(p);Path('tools').symlink_to(R/'tools')
 os.environ['PATH']=p+'/bin:'+old
old=os.environ['PATH']
start()
os.environ.update(PYTHONPATH=':'.join(str(R/p) for p in ['src','services/control-plane/src','tools']),SYN_DSN='dbname=fixture')
put('objects/sample','test')
test(751,'ok',guard=lambda:Path('before.json').exists())
test(755,'ok',guard=lambda:Path('objects-source.json').exists())
test(751,'existing',False)
test(755,'existing',False)
Path('before.json').unlink()
Path('objects-source.json').unlink()
test(751,'bad-source',False,lambda:not Path('before.json').exists(),env={'SYN_DSN':'dbname=absent'})
Path('objects').rename('held')
test(755,'missing',False,lambda:not Path('objects-source.json').exists())
test(759,'missing',False)
test(764,'missing',False)
for role in ['fixture_operator','absent_role']:
 if role=='fixture_operator':run('psql','-d','fixture','-c','create role fixture_operator')
 for n in ['b79','b101']:
  result=sp.run(['psql','-X','-1','-At','-v','ON_ERROR_STOP=1','-d','fixture','-v','operator='+role,'-f',str(R/(n+'.cmd'))],capture_output=True)
  ok=(result.returncode!=0 if role=='absent_role' else result.returncode==0 and (n=='b79' or result.stdout.decode().strip()==(R/'b114.cmd').read_text().strip()))
  print('AUDIT',n,role,result.returncode,'-', 'PASS' if ok else 'FAIL')
  if not ok:bad.append(n)
start()
run('bash','-ec','mkdir image; cp --parents /bin/sleep $(ldd /bin/sleep | grep -oE "/[^ ]+") image; tar -C image -cf - . | docker import - fixture:test')
run('docker','save','-o','workload-image.tar','fixture:test')
for n in [453,465,'b15','b29']:
 for label,rev,d in [('ok','testsha',sha('workload-image.tar')),('bad-revision','bad',sha('workload-image.tar')),('bad-hash','testsha','bad')]:
  put('evidence.json',json.dumps(dict(tag='fixture:test',revision=rev,archive=d)))
  test(n,label,label=='ok')
put('evidence.json',json.dumps(dict(tag='fixture:test',revision='testsha',archive=sha('workload-image.tar'))))
for n in [465,'b29']:
 test(n,'ok')
 Path('workload-image.tar').rename('held')
 test(n,'missing',False)
 Path('held').rename('workload-image.tar')
cid=run('docker','run','-d','--restart=always','fixture:test','/bin/sleep','240')
os.environ['OLD_LOGIN_ID']=cid

test(969,'ok')
for key,val in [('OLD_LOGIN_ID',cid[:12]),('EXPECTED_OLD_LOGIN_IMAGE','bad')]:
 test(982,key,False,lambda:run('docker','inspect','-f','{{.State.Running}}',cid)=='true',env={key:val})
test(982,'ok')
run('docker','rm',cid)
start()
for name in ['docker','python','python3','systemctl','systemd-analyze','systemd-tmpfiles','journalctl','ssh','scp','certutil','psql','curl']:
 shim(name,'''n=$(basename "$0")
case "$*" in *" backup "*) n=backup;; *" restore "*) n=restore;; *--apply*) n=apply;; *--confirm*) n=confirm;; *verify-old*) n=old;; *verify-new*) n=new;; *reverse*) n=reverse;; *forward*) n=forward;; *" up "*) n=up;; *"config"*) n=config;; *"start "*) n=start;; esac
echo "$n" >> calls
if [ "$FAIL" = "$n" ];then exit 8;fi
exit 0''')
shim('sudo','if [[ "$1" = -u ]];then shift 2;fi;exec "$@"')
shim('install','''echo install >> calls
args=()
while (($#)); do case "$1" in -o|-g) shift 2;; *) args+=("$1");shift;; esac;done
exec /usr/bin/install "${args[@]}"''')
put('deploy/release/pc3-services.sh','echo "$1" >> calls; if [[ "$1" = "$FAIL" ]];then exit 1;fi')
for f in ['current.env','tls.env','pin']:put(f,'true')

os.environ.update(CONFIG='fixture',PIN='fixture',SCHEMA='fixture',READ_ONLY_SERVICE='fixture')
put('field-supplement/pc2-counts.sql','fixture');put('pc3.counts','fixture')
for n,fail,blocked in [(238,'docker','python'),(250,'python','confirm'),(254,'confirm','python'),(269,'python','apply'),(273,'apply','python'),(297,'python','apply'),(305,'apply','other'),(611,'backup','restore'),(615,'restore','backup'),(283,'psql','python3'),(304,'python3','forward'),(313,'old','forward'),(324,'reverse','forward')]:
 test(n,'ok')
 put('pc2-counts.tmp','keep')
 test(n,'first-error',False,lambda:no(blocked)() and Path('pc2-counts.tmp').read_text()=='keep',env={'FAIL':fail})
test(313,'new-error',False,no('reverse'),env={'FAIL':'new'})
for p in ['deployed','units-out','tmpfiles','units','cutover-backup','guard','conf','data','target']:Path(p).mkdir()
for f in ['maintain.sh','sv-upload-proof.conf','sv-upload-s.service','sv-upload-s.timer','guard-pulse.py','units/idp-guard-pulse.service','units/idp-guard-pulse.timer','units/idp-cutover-alarm.service','units/idp-cutover-alarm.timer','pulse.json']:put(f,'fixture')
os.environ.update(APPROVED_PULSE_CONFIG='pulse.json')
for n in [833,911]:
 if n==911:
  for f in ['cutover.py','cold.py','engine.py','launcher_probe.py','launch-inventory.py','writer_probe.py','timeline.py','witness-entry.sh']:put('cutover-backup/'+f,'new')

 test(n,'verify-error',False,no('install'),env={'FAIL':'systemd-analyze'})
 if n==833:test(n,'missing',False,no('install'),env={'APPROVED_PULSE_CONFIG':'absent'})
 else:
  Path('cutover-backup/engine.py').unlink()
  test(n,'partial',False,no('install'))
  put('cutover-backup/engine.py','new')
 test(n,'ok')
 test(n,'existing',False,no('install'))
for f in ['field-hook.ps1','cutover-backup/target-fence.ps1','cutover-backup/target-additional.ps1']:put(f,'new')
ps="$Package=$PWD; $ReviewDir=$ApprovedServiceDirectory=New-Item -Force -Type Directory out; $ApprovedPackageParent=$PWD; $ApprovedPinnedHosts='pin'; $ApprovedSourceSshDestination='fixture';"
for n,f in [(879,'owner-alert.ps1'),(952,'target-fence.ps1')]:
 test(n,'ok',ps=ps)
 put('out/'+f,'keep')
 test(n,'existing',False,lambda:Path('out/'+f).read_text()=='keep',ps=ps)
put('service.ps1','param($Action); Add-Content calls $Action; if ($Action -eq $env:FAIL) {throw "fixture"}')

for n in [200,209,'r193']:
 test(n,'ok',ps=ps)
 test(n,'denied',False,ps=ps,env={'FAIL':'VerifyRestore' if n==200 else ('Publish' if n==209 else 'Install')})
for n in ['b51']:
 test(n,'ok')
 test(n,'bad',False,no('up'),env={'FAIL':'preflight'})
for n in ['b455','b466','b492','b503']:
 test(n,'ok')
 test(n,'bad',False,env={'FAIL':'python'})
for n in ['r724','r730','r738']:
 test(n,'ok')
 test(n,'bad',False,env={'FAIL':'python3'})
shim('systemd-run','exit "$STATUS"')
for st in ['0','1']:test('r718',st,st=='0',env={'STATUS':st})
shim('unshare','exit "$STATUS"')

start()
put('crls.py','import sys,os;sys.exit(int(os.environ["VALIDATE"]))')
os.environ.update(SITE2=Path('a').resolve().as_uri(),SITE5=Path('b').resolve().as_uri(),BASELINE='fixture',ROOT='fixture',ISSUING='fixture',VALIDATE='0')
for f in ['sv-https-root-g2.crl','sv-https-issuing-g2.crl','sv-https-crls-g2.pem']:
 for name in ['a','b']:put(name+'/'+f,'fixture')
test('r603','ok')
test('r603','verification',False,env={'VALIDATE':'1'})
put('b/'+f,'different')
test('r603','different',False)
print('FINISHED',len(bad))
sys.exit(bool(bad))
