"""Exercise the real grant, plan, issue and guard against a disposable 0074 database."""
import os,sys,subprocess as sp,shutil,json,secrets,traceback
from types import SimpleNamespace as NS
from datetime import datetime,timezone
from pathlib import Path
from uuid import uuid4
from importlib import import_module
import pexpect,psycopg
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
import founding_prepare as fp
from tests.test_founding_prepare import results
from tests.test_founding_issuance import ca,new_key,leaf,name,R3
sys.path.insert(0,str(R3))
import bootstrap_ca
from node_bootstrap_exchange import acknowledge
from node_bootstrap_issuance import pin
from node_transition_approval import TRUST,digest
from node_issuance_authority import append
can=fp.canonical
assert os.geteuid()==0 and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
os.umask(0o077)
def now():return datetime.now(timezone.utc).replace(microsecond=0)
def terminal(argv,prompts):
 child=pexpect.spawn(sys.executable,['-B',*map(str,argv)],encoding='utf8',echo=False,timeout=45)
 try:
  for prompt,answer in prompts:
   child.expect_exact(prompt);child.sendline(answer)
  child.expect(pexpect.EOF)
 finally:child.close(force=True)
 assert child.exitstatus==0,'terminal '+str(argv[0])
def trial():
 private=Path(os.environ['PRIVATE'])/'s3';private.mkdir()
 tenant=os.environ['FIXTURE_TENANT'];epoch=os.environ['INV_RECOVERY_EPOCH']
 dsn=os.environ['INV_MIGRATION_DSN'].replace('+psycopg','')
 with psycopg.connect(dsn) as db:
  assert set(db.execute("select rolname from pg_roles where rolcanlogin").fetchall())=={('postgres',),('sv_runtime',),('sv_business',)}
 print('S3_SERVICE_LOGINS',file=os.fdopen(3,'w',closefd=False),flush=True)
 dfile=private/'dsn';append(dfile,dsn.encode())
 public=private/'public';public.mkdir()
 TRUST.mkdir(parents=True)
 witness=private/'witness'
 original=private/'original';original.mkdir()
 args=results(original,NS(now=now(),plan=dict(tenant=tenant,epoch=epoch)))
 fp.evidence(args)
 requester,issuer_word,transfer_word=json.load(sys.stdin)
 keys={k:new_key() for k in ['bootstrap','transfer','root','issuer']}
 for role,word in [('issuer',issuer_word),('transfer',transfer_word)]:
  append(private/(role+'.pk8'),keys[role].private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(word.encode())))
 for key,k in keys.items():
  for suffix,raw in [('.pub',k.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)),('.spki-sha256',pin(k.public_key()).encode())]:
   n=key+suffix;append(public/n,raw)
   if key in ('root','issuer'):
    (public/key).mkdir(exist_ok=True);append(public/key/n,raw)
   for base in [TRUST,witness]:
    (base/'issuance').mkdir(parents=True,exist_ok=True);append(base/'issuance'/n,raw)
 pwd=secrets.token_hex(28);keyfile=private/'key'
 append(keyfile,keys['bootstrap'].private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(pwd.encode())))
 layout=private/'layout';append(layout,can(['--client-ca','/config/client-ca.pem','--tls-cert','/config/node-cert.pem','--tls-key','/config/node-key.pem','--peer-policy','/state/peer-policy.json']))
 for i,slot in enumerate(fp.ROLES):
  state=private/slot if i else Path('/etc/saintvision/founding-server')
  fp.local_identity(NS(command='node' if i else 'server',slot=slot,out=state,ip=('198.51.100.'+str(10+i) if i in (1,2,4,5) else '192.0.2.'+str(i+1)),port=8010+i,executable=Path('/root/node-observed')/('inv-node' if i else 'control'),layout=Path('/root/node-observed/argv.json'),local=public if i in (2,3,5) else None))
  for path in (state/'public').iterdir():
   if (public/path.name).exists():assert (public/path.name).read_bytes()==path.read_bytes()
   else:shutil.copyfile(path,public/path.name)
 retired=new_key();old=leaf.pem(ca(retired,retired,now(),True))
 for k,data in [('chain.pem',old),('devices.pem',old),('signer.pub',new_key().public_key().public_bytes_raw())]:
  append(public/('old-'+k),data);append(original/('ca.pem' if k=='chain.pem' else k),data)
 prep='tools/founding_prepare.py'
 common=['--public',public,'--dsn-file',dfile,'--evidence',args.out]
 ins=private/'installation';grant=ins/'installation.json'
 terminal([prep,'installation',*common,'--out',ins],[('Confirm '+s+' SHA256: ',fp.bundle(public,s)) for s in sorted(fp.SLOTS)])
 def sign(action,raw,out,*extra):
  terminal(['contracts/proposed/fleet5-node-ca-founding/sign_issuance.py',action,'--plan',raw,'--reviewed-sha256',digest(raw.read_bytes()),'--key',keyfile,'--output',out,*extra],[('Key passphrase: ',pwd)])
 print('INSTALLATION_OK',file=os.fdopen(3,'w',closefd=False),flush=True)
 sign('installation',grant,ins/'installation.sig')
 for base in (witness,TRUST):
  home=base/'issuance/bootstrap'/tenant;home.mkdir(parents=True)
  for n in ('installation.json','installation.sig','installation.sha256'):
   shutil.copyfile(ins/n,home/n)
  shutil.copyfile(public/'bootstrap.spki-sha256',home/'bootstrap.spki-sha256')
 # Only transport is local. Both sides execute product reservation and acknowledgment.
 fp.exchange.exchange=lambda home,packet:acknowledge(witness,tenant,packet,keys['bootstrap'])
 root=bootstrap_ca.issue_ca(TRUST,tenant,keys['root'],now())
 csr=x509.CertificateSigningRequestBuilder().subject_name(name('SaintVision node issuer')).sign(keys['issuer'],None)
 issuer=bootstrap_ca.issue_ca(TRUST,tenant,keys['root'],now(),root=root,csr=csr)
 chain=leaf.pem(issuer)+leaf.pem(root);append(public/'chain.pem',chain)
 def history(n):
  d=private/n
  sp.run([sys.executable,'-B',prep,'history','--installation',grant,'--out',d],check=True)
  return d/'history.json'
 prior=history('prior');shutil.copyfile(prior,public/'history.json')
 tmp=private/'temporary'
 sp.run([sys.executable,'-B',prep,'plan','--temporary','--requester',requester,*common,'--out',tmp],check=True)
 raw=(tmp/'plan.json').read_bytes();op=json.loads(raw)['operation']
 ph=TRUST/'founding'/op;ph.parent.mkdir();shutil.copytree(tmp,ph)
 sign('control',ph/'plan.json',ph/'plan-signatures.json','--installation',grant)
 print('TEMP_SIGNED_OK',file=os.fdopen(3,'w',closefd=False),flush=True)
 cp=private/'CP.pem'
 append(cp,leaf.issue_checked(keys['issuer'],'CP',(public/'CP.csr').read_bytes(),chain,raw,(ph/'plan-signatures.json').read_bytes(),TRUST,now(),initial_01b=True))
 h=history('after')
 env=dict(os.environ,MOVE_TENANT=tenant,TEMP_OPERATION=op,INSTALL_PIN=digest(grant.read_bytes()),TEMP_PIN=digest(raw),HISTORY_FILE=str(h),HISTORY_PIN=digest(h.read_bytes()),CP_FILE=str(cp),CP_PIN=digest(cp.read_bytes()),CP_SECONDS='172800',INSTALL_SECONDS='0',CP_COUNT='1')
 def gate(ok=False,reason=None,**changes):
  r=sp.run([sys.executable,'-IB',str(Path(__file__).with_name('before91.py'))],env=dict(env,**changes),capture_output=True)
  if ok:assert r.returncode==0 and b'S3_BEFORE_91_OK' in r.stdout,r.stderr[-70:]
  else:
   assert r.returncode!=0 and b'S3_BEFORE_91_STOP' in r.stderr
   if reason:assert ('S3_BEFORE_91_STOP '+reason).encode() in r.stderr
 gate(True)
 for path in (home/'installation.json',ph/'plan.json',h,cp):
  alt=path.with_suffix('.saved');path.rename(alt);gate();alt.rename(path)
 gate(CP_SECONDS='259200',reason='ValueError');gate(CP_COUNT='2',reason='ValueError');gate(HISTORY_FILE=str(prior),HISTORY_PIN=digest(prior.read_bytes()))
 with psycopg.connect(dsn,autocommit=True) as c:c.execute('create database othercopy template saintvision')
 from psycopg.conninfo import make_conninfo
 other=make_conninfo(dsn,dbname='othercopy')
 if os.environ.get('PGSERVICE')=='move':
  auth=Path(os.environ['PGPASSFILE'])
  record=auth.read_text()
  assert record.count(':saintvision:')==1
  auth.write_text(record+record.replace(':saintvision:',':othercopy:'))
 with psycopg.connect(other) as c:
  assert c.execute('select current_database(),version_num from public.alembic_version').fetchall()==[('othercopy','0074_device_withdrawal')]
  assert c.execute('select epoch::text from inv.control_epoch where singleton').fetchall()==[(epoch,)]
 gate(INV_MIGRATION_DSN=other,reason='ValueError')
 print('OTHER_74_CONNECTED_AND_REFUSED',file=os.fdopen(3,'w',closefd=False),flush=True)
 gate(True)
 fp.exchange.seal(TRUST,tenant,keys['issuer'])
 print('REAL_S3_OK',file=os.fdopen(3,'w',closefd=False),flush=True)
 (private/'approved').write_text(json.dumps({k:v for k,v in env.items() if k not in os.environ}))
if __name__=='__main__':
 try:trial()
 except BaseException as e:
  print('S3_STOP',type(e).__name__,[(Path(i.filename).name,i.lineno) for i in traceback.extract_tb(e.__traceback__)[-6:]],file=os.fdopen(3,'w',closefd=False),flush=True)
  raise
