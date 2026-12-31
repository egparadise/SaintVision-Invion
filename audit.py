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
run('bash','-ec','mkdir image; cp --parents /bin/sleep $(ldd /bin/sleep | grep -oE "/[^ ]+") image; tar -C image -cf - . | docker import - fixture:test')
run('docker','save','-o','workload-image.tar','fixture:test')

iid=run('docker','image','inspect','fixture:test','--format','{{.Id}}')
for n in [465,29]:
 for mode in ['image','manifest','mismatch','absent','hash','revision','missing']:
  d=dict(tag='fixture:test',imageId=iid if mode!='manifest' else 'other',manifest=iid if mode=='manifest' else 'different',revision='testsha',archive=sha('workload-image.tar'))
  if mode=='mismatch':d['imageId']='wrong'
  if mode=='absent':del d['manifest']
  if mode=='hash':d['archive']='0'*64
  if mode=='revision':d['revision']='wrong'
  put('evidence.json',json.dumps(d))
  if mode=='missing':Path('workload-image.tar').rename('held')
  test(n,mode,mode in ('image','manifest'))
  if mode=='missing':Path('held').rename('workload-image.tar')
for n in [762,86]:
 for mode in ['missing','empty','link','nested-link','unreadable','ok']:
  start();p=Path('copy')
  if mode=='link':put('other/ok','data');p.symlink_to('other')
  elif mode!='missing':p.mkdir()
  if mode in ('nested-link','unreadable','ok'):put('copy/file','bytes')
  if mode=='nested-link':(p/'link').symlink_to('file')
  if mode=='unreadable':put('copy/hidden/file','hidden');(p/'hidden').chmod(0)
  test(n,mode,mode=='ok',lambda:Path('out.json').exists()==(mode=='ok'))
  if mode=='unreadable':(p/'hidden').chmod(0o700)
start()
p=Path('.work/ac11-accessibility/manual-session.json')
put(p,'keep')
test(94,'missing',False,lambda:p.read_text()=='keep',ps=' ')
Path('docs').symlink_to(R/'docs')
test(94,'existing',False,lambda:p.read_text()=='keep',ps=' ')
p.unlink()
test(94,'ok',guard=p.exists,ps=' ')
os.chdir(R)
import sys,runpy,tempfile,json,os
from pathlib import Path
from tempfile import TemporaryDirectory
m=runpy.run_path('tests/test_on_site_evidence.py')
tool=m['tool']
from tools.collect_release_verdict import unconfirmed
for mode in ('absent','empty','one-sided','nonempty'):
 with TemporaryDirectory() as temp:
  p=Path(temp)
  folder=m['Folder'](p)
  before=folder.judge()
  src=p/'copy'
  if mode!='absent':src.mkdir()
  if mode=='nonempty':(src/'test').write_text('synthetic')
  result=tool.main(['objects','--folder',str(src),'--out',str(p/'inventory')])
  obj=json.loads((p/'inventory').read_text())
  folder.raw['objectsSource']=obj
  if mode!='one-sided':folder.raw['objectsTarget']=obj
  after=folder.judge()
  held=unconfirmed({'items':before},after)
  print('INVENTORY',mode,result,len(obj['objects']),after[tool.OPERATIONAL]['status'],after[tool.RECOVERY]['status'],'verdict' in held)
  assert after[tool.OPERATIONAL]['status']==('PASS' if mode=='nonempty' else 'FAIL')
  if mode!='nonempty':assert 'verdict' in held and 'items.'+tool.OPERATIONAL+'.status' in held
  else:assert not unconfirmed({'items':after},after)

print('FINISHED',len(bad))
sys.exit(bool(bad))