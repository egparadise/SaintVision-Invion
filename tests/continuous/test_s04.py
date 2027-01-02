import ast,sys,re,time,types,hashlib,tempfile,json
from pathlib import Path,PurePosixPath as P
from unittest.mock import patch
root=Path(__file__).resolve().parent
d=root/'out/tests/continuous'
base=root/'base/tests/continuous'
if (root/'pins.json').is_file():d=base=root
sys.path[:0]=[str(d),str(base)]
import continuity as link,bridge,s1_s4 as s,job_channels as ch
def read(name):
 return (d/name if (d/name).exists() else base/name).read_text('utf8')
def refused(fn):
 try:fn()
 except ValueError:return
 raise AssertionError('accepted')
parts={(n.split('.')[0],int(n.split('.')[1])):read(n) for n in json.loads(read('pins.json')) if re.fullmatch(r'\w+\.\d+',n)}
for n,h in zip(('214','267a','267b','268'),('7bccbd62','4d0085df','9c9c6090','caf920d4')):
 assert hashlib.sha256(parts[n,1].encode()).hexdigest().startswith(h)
ph=[]
c=dict(parts=parts,phase=ph.append,db_blocks={'T0':read('T0.1'),'T1':read('T1.1')},surrogates=[],users={'pc3':'trialcopy','pc4':'trialrestore'})
responses=iter([(4,'PREP_CAPACITY_UNMEASURED\nFAR_NEED=least:1000000000\n종료 코드 4'),(0,'OLD_DAILY=111\nFAR_NEED=full:2000000000\nPREP_CAPACITY_OK PC3\n종료 코드 0'),(0,'PREP_CAPACITY_OK PC4\n종료 코드 0'),(3,'통계 시작 2027-01-01 쌓인 WAL 0.12GiB\nWAL_STATS_SHORT 23.9시간 더 기다려야 합니다\n종료 코드 3')])
def prompt(pc,body,steps):
 if pc=='pc4':assert 'FAR_NEED=full:2000000000' in body
 return next(responses)
c.update(prompt=prompt,repo='/repo',private='/root/continuous',product=s.BASE,db_container='db')
bridge.capacity(c);bridge.moved(c)
assert c['wal_inputs']==('111','0.12')
for bad in (('0','0.12'),('111','0.1'),('111','1.2GiB')):refused(lambda:link.fields214(bad,'open',7,'none'))
pin='a'*64
since='2027-01-01T00:00:00Z'
for stage,mode,mark in [('S1','off','CAPACITY_PROVISIONAL_OK SINCE='+since+' 마지막 2027-01-08T00:00:00Z'),('open','on','CAPACITY_STILL_OK open'),('confirm','on','CAPACITY_CONFIRMED enough=true')]:
 def run(body,data):
  assert 'OLD_DAILY=111 MOVED=0.12' in body and 'STAGE='+stage in body
  return 0,'TRIAL_MODULE /var/lib/continuous-trial/tools/pitr_archive.py '+pin+f'\n단계 {stage} 상태 {mode} 통계 0.1시간 DB 디스크 1.00GiB WAL 디스크 2.00GiB 보관 실패 0건 WAL 디스크가 DB 디스크와 다름\n'+('' if stage=='confirm' else 'NULL_REASON 기준 백업이 아직 없음. 이것 하나뿐임\n')+mark
 def check():return link.provisional(parts['214',1],run,1,lambda:1,7,pin,c['wal_inputs'],None if stage=='S1' else since,stage=='open')
 assert check()==(since if stage=='S1' else True)
 mark+='\n'+mark
 refused(check)
s.capacity_diagnostics(ph.append,0,'WAL 보관 + 기준 백업 디스크 실제 여유 234.12GiB 필요 22.02GiB')
assert 'NB-214-wal-base-free234p12-need22p02' in ph
s.Path=P
top=P('/mnt/trial-wal-far/archive')
c.update(archive_account=('127.0.0.1',top,'runner','trialrestore'))
host='sv-archive@127.0.0.1'
assert '/archive/wal' in s.archive_render(c,'90b',FAR_HOST=host,FAR_WAL=top/'wal',SEEN='/view',CONFIG='/config')
assert 'usedb record' in s.archive_render(c,'82b',FAR_HOST=host,FAR=top/'base',SEEN='/view',MAP='/map',SHA256=pin,NAME='name',BACKUP='id',TENANT='tenant',ACTOR='actor',KEEP='/keep')
work=P('/home/trialrestore/saintvision-share/pc4-check.12345678')
box=P('/home/trialcopy/sv-pc4-copy/S4-'+'a'*16)
assert ch.allowed(c,'pc3-user',box/'snapshot.dump','pc4-user',work/'copy/snapshot.dump')
assert not ch.allowed(c,'pc3-user',box/'extra','pc4-user',work/'copy/extra')
assert ch.allowed(c,'pc4-user',work/'pc4-restore.json','pc3-user',box.with_suffix('.pc4-restore.json'))
folder=P('/root/continuous/release.12345678')
store=P('/root')/folder.name
fake=types.SimpleNamespace(pin=lambda path:pin)
with patch.dict(sys.modules,db_stages=fake),patch.object(s,'remote',return_value=''):
 def send(pc,body,steps):
  if pc=='pc3':return 0,'RELEASE_SENT '+str(top)+'/release/release-'+pin[:16]+'.tar.age\n종료 코드 0'
  assert 'FROM='+str(top)+'/release/release-' in body and 'STORE='+str(store) in body
  return 0,(pin+'  '+str(store)+'/release.tar.age\n')*count+'종료 코드 0'
 c['prompt']=send
 def hand():return s.archive_receipt(c,folder,pin,store,'/identity')
 count=1
 assert hand()
 count=2
 refused(hand)
def fn(name):
 tree=ast.parse(read('db_stages.py'))
 return next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
def noop(*a):pass
job=types.SimpleNamespace(check_live=lambda c:1,verify_files=noop)
for reject in ('receipt','negative','certificate','capacity',None):
 events=[]
 def stop(n):
  events.append(n)
  if n==reject:raise ValueError(n)
  return True
 def pre(c,text):
  assert 'start_attempted' not in c
  stop('certificate');stop('capacity')
 env=dict(safe=noop,job=job,block=lambda *a:'NEW_CONFIG_FILES',require=link.require,preopen=pre,phase=lambda *a:stop('started'),healthy=noop,absent=noop,stamp=lambda a:'api now',start_worker=noop,start_observer=noop,time=time,log=noop)
 exec(compile(ast.Module([fn('start')],type_ignores=[]),'db_stages.py','exec'),env)
 ctx=dict(config_inputs={},move_live=1,approved=(1,),old_api='',env_file='',origin='',cp_cert='',fields={'CP_PIN':pin},config_dir='',db_started=0,receipt193=lambda c:stop('receipt'),negative=lambda c:stop('negative'))
 if reject:
  refused(lambda:env['start'](ctx))
  assert 'start_attempted' not in ctx and events[-1]==reject
 else:
  assert env['start'](ctx)==(1,) and ctx['start_attempted'] and events==['receipt','negative','certificate','capacity','started']
from datetime import datetime,timezone,timedelta
with tempfile.TemporaryDirectory() as tmp:
 path=Path(tmp)/'server-cert.pem'
 path.write_bytes(b'synthetic sample')
 now=datetime.now(timezone.utc)
 cert=types.SimpleNamespace(not_valid_before_utc=now-timedelta(hours=1))
 ctx=dict(config_dir=path.parent,cp_cert=path,fields={'CP_PIN':pin},phase=ph.append,wal_compare=lambda opening:opening)
 env=dict(require=link.require,pin=lambda p:pin,re=re)
 exec(compile(ast.Module([fn('preopen')],type_ignores=[]),'db_stages.py','exec'),env)
 crypto=types.SimpleNamespace(x509=types.SimpleNamespace(load_pem_x509_certificates=lambda blob:[cert]))
 with patch.dict(sys.modules,cryptography=crypto):
  for hours in (47,49):
   cert.not_valid_after_utc=now+timedelta(hours=hours)
   text='서버 인증서 끝: '+cert.not_valid_after_utc.isoformat()+' 로그인 공개키 끝: X\n'
   if hours==47:refused(lambda:env['preopen'](ctx,text))
   else:env['preopen'](ctx,text)
   refused(lambda:env['preopen'](ctx,text*2))
   refused(lambda:env['preopen'](ctx,''))
assert parts['259b',1].count("sure 'PC4에 기록 보관만")==1
pat,send=s.transition_prompt('sv-archive')[0]
assert send(pat.search("  대상: sv-archive\n  사유: 기록 보관\n대상 이름과 번호를 한 칸 띄어 적으세요. 번호 1234: "))=="sv-archive 1234"
assert not pat.search("  대상: wrong\n  사유: 기록 보관\n대상 이름과 번호를 한 칸 띄어 적으세요. 번호 1234: ")
print('S04_FIXTURE_OK capacity transfer archive start certificate')

