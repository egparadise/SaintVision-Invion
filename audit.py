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
put('approval.json','{}')
test(217,'ok',guard=lambda:Path('backup-approval.json').is_file())
put('backup-approval.json','keep')
test(217,'existing',False,lambda:Path('backup-approval.json').read_text()=='keep')
Path('approval.json').unlink()
test(217,'missing',False)
test(463,'missing',False)
put('inv-checkpoint-v1.enabled','')
put('progress.txt','0 0')
test(463,'ok',guard=lambda:Path('result.txt').read_text()=='500500' and len(list(Path('box').glob('*.ready')))==10)
put('profile.json','{"renewal":{"profileVersions":[]}}')
test(341,'bad',False)
put('profile.json','{"renewal":{"profileVersions":["training:renewable:2"]}}')
test(341,'ok')
pr=json.loads((R/'deploy/release/training-profile.example.json').read_text())
pr['images']=['sha256:'+'a'*64]
put('profile.json',json.dumps(dict(workspace=dict(profile=pr))))
os.environ['API_JSON']='profile.json'
v=test(353,'ok').stdout.decode().strip()
put('baseline',v)
test(346,'ok')
put('baseline','f'*64)
test(346,'bad-pin',False)
test(68,'ok')
put('profile.json','{}')
for n in [353,68]:test(n,'bad',False)
start()
run('openssl','genpkey','-algorithm','ED25519','-out','synthetic')
run('openssl','pkey','-in','synthetic','-pubout','-out','pub')
pin=hashlib.sha256(sp.check_output(['openssl','pkey','-in','synthetic','-pubout','-outform','DER'])).hexdigest()
cfg='/root/fixture-approval'
run('sudo','mkdir','-m','0700',cfg)
run('sudo','install','-m','0600','pub','/root/fixture.pub')
os.environ.update(NEW_CONFIG=cfg,APPROVAL_PUBLIC_KEY='/root/fixture.pub',VERIFIED_SPKI=pin)
test(578,'bad-pin',False,lambda:sp.call(['sudo','test','!','-e',cfg+'/transition-approval'])==0,env={'VERIFIED_SPKI':'0'*64},root=True)
test(578,'ok',guard=lambda:sp.call(['sudo','cmp','pub',cfg+'/transition-approval/operator.pub'])==0,root=True)
test(578,'existing',False,root=True)
start()
os.environ.update(GNUPGHOME=str(Path.cwd()/'gpg'),RECORD='record',APPROVED_SIGNER='fixture@example.invalid')
Path('gpg').mkdir(mode=0o700)
run('gpg','--batch','--passphrase','','--quick-generate-key','Fixture <fixture@example.invalid>','ed25519','sign','1d')
test(176,'missing',False)
put('record','synthetic')
test(176,'ok',guard=lambda:Path('record.sig').is_file())
run('gpg','--verify','record.sig','record')
start()
run('bash','-ec','mkdir image; cp --parents /bin/sleep $(ldd /bin/sleep | grep -oE "/[^ ]+") image; tar -C image -cf - . | docker import - fixture:test')
run('docker','save','-o','workload-image.tar','fixture:test')
for n in [431,47,'new0','new1']:
 for label,rev,d in [('ok','testsha',sha('workload-image.tar')),('bad-revision','bad',sha('workload-image.tar')),('bad-hash','testsha','bad')]:
  put('evidence.json',json.dumps(dict(tag='fixture:test',revision=rev,archive=d)))
  test(n,label,label=='ok')
for n in [436,54,'new1']:
 test(n,'ok')
 Path('workload-image.tar').rename('held')
 test(n,'missing',False)
 Path('held').rename('workload-image.tar')
cid=run('docker','run','-d','--restart=always','fixture:test','/bin/sleep','240')
os.environ['OLD_LOGIN_ID']=cid
test(844,'ok')
test(844,'short',False,env={'OLD_LOGIN_ID':cid[:12]})
test(852,'wrong-short',False,lambda:run('docker','inspect','-f','{{.State.Running}}',cid)=='true',env={'OLD_LOGIN_ID':cid[:12]})
run('docker','start',cid)
test(852,'ok')
run('docker','rename',cid,'fixture-container')
test(28,'ok')
run('docker','rm',cid)
test(28,'missing',False)
start()
test('extra8','ok')
put('initial.json','keep')
test('extra8','existing',False,lambda:Path('initial.json').read_text()=='keep')
test('extra19','ok')
test('extra19','existing',False)
test('extra21','ok')
test('extra46','missing',False)
put('fixture.conf','synthetic')
test('extra46','ok')
shim('docker','shift 2;exec sudo -u postgres "$@"')
test(547,'ok')
shim('docker','exit 4')
test(547,'missing',False)
start()
for name in ['docker','python','python3','systemctl','systemd-analyze','systemd-tmpfiles','journalctl','ssh','scp','certutil','psql','curl']:
 shim(name,'''n=$(basename "$0")
case "$*" in *--apply*) n=apply;; *--confirm*) n=confirm;; *verify-old*) n=old;; *verify-new*) n=new;; *reverse*) n=reverse;; *forward*) n=forward;; *" up "*) n=up;; *"config"*) n=config;; *"start "*) n=start;; esac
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
for n,fail,blocked in [('new2','preflight','up'),(238,'docker','python'),(245,'python','confirm'),(258,'python','apply'),(281,'python','apply'),(45,'preflight','up'),(11,'config','up'),(31,'config','up'),(263,'python3','sudo'),(271,'psql','python3'),(282,'old','forward')]:
 test(n,'ok',guard=no('reverse') if n==282 else lambda:True)
 test(n,'first-error',False,no(blocked),env={'FAIL':fail})
test(282,'new-error',False,no('reverse'),env={'FAIL':'new'})
put('pc2-counts.tmp','keep')
test(271,'existing',False,lambda:Path('pc2-counts.tmp').read_text()=='keep',env={'FAIL':'psql'})
for p in ['deployed','units-out','tmpfiles','units','cutover-backup','guard','conf','data','target']:Path(p).mkdir()
for f in ['maintain.sh','sv-upload-proof.conf','sv-upload-s.service','sv-upload-s.timer','guard-pulse.py','units/idp-guard-pulse.service','units/idp-guard-pulse.timer','units/idp-cutover-alarm.service','units/idp-cutover-alarm.timer','pulse.json']:put(f,'fixture')
os.environ.update(APPROVED_PULSE_CONFIG='pulse.json')
for n in [308,770,823]:
 if n==823:
  for f in ['cutover.py','cold.py','engine.py','launcher_probe.py','launch-inventory.py','writer_probe.py','timeline.py','witness-entry.sh']:put('cutover-backup/'+f,'new')
 test(n,'ok')
 test(n,'verify-error',False,no('start'),env={'FAIL':'systemd-analyze'})
p=Path('guard/guard-pulse.py');put(p,'keep')
test(770,'missing-config',False,lambda:p.read_text()=='keep',env={'APPROVED_PULSE_CONFIG':'absent'})
p=Path('target/cutover.py');put(p,'keep')
Path('cutover-backup/engine.py').unlink()
test(823,'partial',False,lambda:p.read_text()=='keep')
for f in ['field-hook.ps1','cutover-backup/target-fence.ps1','cutover-backup/target-additional.ps1']:put(f,'new')
ps="$Package=$PWD; $ReviewDir=$ApprovedServiceDirectory=New-Item -Force -Type Directory out; $ApprovedPackageParent=$PWD; $ApprovedPinnedHosts='pin'; $ApprovedSourceSshDestination='fixture';"
for n,f in [(800,'owner-alert.ps1'),(838,'target-fence.ps1')]:
 test(n,'ok',ps=ps)
 put('out/'+f,'keep')
 test(n,'existing',False,lambda:Path('out/'+f).read_text()=='keep',ps=ps)
test(440,'ok',ps=ps)
test(440,'bad-pin',False,no('ssh'),ps=ps)
test(440,'ssh-error',False,no('scp'),ps=ps,env={'FAIL':'ssh'})
test(102,'ok',ps=ps)
test(102,'first-error',False,ps=ps,env={'FAIL':'certutil'})
put('service.ps1','param($Action); Add-Content calls $Action; if ($Action -eq $env:FAIL) {throw "fixture"}')
for n in [63,67,191,204,210]:
 test(n,'ok',ps=ps,guard=no('Publish') if n==191 else lambda:True)
test(191,'first-error',False,no('Publish'),ps=ps,env={'FAIL':'Install'})
ps+='function Invoke-RestMethod {return @{issuer="fixture"}}; $ApprovedIssuer="fixture";'
test(881,'ok',ps=ps)
test(881,'wrong',False,ps=ps+'$ApprovedIssuer="other";')
print('FINISHED',len(bad))
sys.exit(bool(bad))
