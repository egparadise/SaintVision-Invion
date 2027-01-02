from pathlib import Path
import sys, tempfile, uuid, base64
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization as ser
from cryptography import x509
from cryptography.x509.oid import NameOID
a=Path(__file__).resolve().parent
repo=Path('/opt/saintvision/repo')
sys.path[:0]=[str(a),str(repo/'tools'),str(repo/'deploy/lan')]
import place_public as p, node_bootstrap_issuance as boot,node_issuance_authority as auth,node_bootstrap_windows as win
from node_overlap_authorization import uuid_text
from node_overlap_recovery import canonical
from unittest.mock import patch
def reject(fn,*args):
    try:fn(*args)
    except ValueError:return
    raise AssertionError("accepted")
def uid():return str(uuid.uuid4())
def create(path,data):
    path.mkdir(parents=True,exist_ok=True)
    for n,b in data.items():(path/n).write_bytes(b)
    return list(map(p.sha,data.values()))

import os,subprocess,re,shlex
assert __debug__ and os.geteuid()==0 and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
os.umask(0o077)
r=Path('/etc/saintvision')
r.mkdir(mode=0o700)
t=r/'node-transition-approval'
i=t/'issuance'
h=r/'handover'
tool=Path('/root/place_public.py')
with tool.open('xb') as out:out.write((a/'place_public.py').read_bytes())
def block(num,ok,*args):
    body=(a/(str(num)+'.1')).read_text('utf8')
    values=iter((*([str(repo),sys.executable] if num<287 else []),*args))
    body=re.sub(r"'<[^'\n]+>'",lambda m:shlex.quote(next(values)),body)
    assert next(values,None) is None
    result=subprocess.run(['bash','-c',(a/'T0.1').read_text('utf8')+'\n'+body],capture_output=True,text=True)
    if result.returncode!= (0 if ok else 2):
        print('unexpected',num,result.returncode,re.findall('PUBLIC_PLACEMENT_STOP [A-Za-z0-9 ]+',result.stderr))
        raise AssertionError(num)
    assert result.stdout.splitlines().count('종료 코드 '+str(result.returncode))==1
    if ok:assert len(result.stdout.splitlines())==2
def exercise(num,params,pins,target):
    block(num,False,*params,'0'*64,*pins[1:])
    assert not target.exists()
    block(num,True,*params,*pins)
    old=(target.stat().st_ino,target.read_bytes())
    block(num,True,*params,*pins)
    assert (target.stat().st_ino,target.read_bytes())==old
    target.write_bytes(b'conflict')
    block(num,False,*params,*pins)
    assert target.read_bytes()==b'conflict'
    target.write_bytes(old[1])
    print('PLACED_REPLAY_CONFLICT_BAD_PIN',num,flush=True)
keys={role:Ed25519PrivateKey.generate() for role in ['bootstrap','product','transfer','CP','root','issuer']}
def pub(role):return keys[role].public_key()
def pin(role):return boot.pin(pub(role))
def files(role):return {role+'.pub':pub(role).public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo),role+'.spki-sha256':pin(role).encode()}
create(i,files('product'))
for action,role,path in [('bootstrap','bootstrap',r/'sv-approval/issuance'),('transfer2','transfer',h/'transfer-key'),('transfer3','transfer',r/'founding-public')]:
    pins=create(path,files(role))
    if action=='transfer3':
        block(280,True,action,*pins)
    else:exercise(280,[action],pins,i/(role+'.pub'))
import node_bootstrap_exchange as ex
from datetime import datetime,timezone,timedelta
tenant,epoch=uid(),uid()
now=datetime.now(timezone.utc)
def name(n):return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,n)])
def cert(role,issuer):
    c=x509.CertificateBuilder().subject_name(name(role)).issuer_name(name(issuer)).public_key(pub(role)).serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now+timedelta(days=1)).add_extension(x509.BasicConstraints(role!='CP',{'issuer':0,'root':1,'CP':None}[role]),True)
    if role!='CP':
        c=c.add_extension(x509.KeyUsage(False,False,False,False,False,True,True,None,None),True)
    else:
        uri=f'spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{epoch}'
        c=c.add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]),False).add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]),False)
    return c.sign(keys[issuer],None)
root,issuer,cp=cert('root','root'),cert('issuer','root'),cert('CP','issuer')
source=r/'founding-public'
inv=dict(confirmations={},legacySources={})
for j in range(1,6):
    slot='node'+str(j)
    data={slot+ext:(slot+ext).encode() for ext in ('.csr','.json','.argv.json')}
    if j==3:data.update({'CP.json':b'{}','CP.csr':b'mock','signer.pub':b'mock'})
    if j in (2,5):
        for role in (('root','issuer') if j==2 else ('bootstrap','transfer')):
            create(source,files(role))
            data[role+'.pub']=files(role)[role+'.pub']
    create(source,data)
    inv['confirmations'][slot]=p.sha(canonical({n:p.sha(v) for n,v in data.items()}))
for n,dest in [('ca.pem','old-chain.pem'),('signer.pub','old-signer.pub'),('devices.pem','old-devices.pem')]:
    create(source,{dest:n.encode()})
    inv['legacySources'][n]=p.sha(n.encode())
inventory=canonical(inv)
create(h/'installation',{'inventory.json':inventory})
grant=dict(purpose=boot.DOMAIN[:-1].decode(),planId=uid(),tenant=tenant,epoch=epoch,systemIdentifier='123',database='sv',inventorySha256=p.sha(inventory),backupSha256='b'*64,targets={k:dict(spki=pin(k),count=v) for k,v in boot.LIMITS.items()},expires='2030-01-01T00:00:00+00:00')
raw=canonical(grant)
sig=base64.b64encode(keys['bootstrap'].sign(boot.DOMAIN+raw))
pins=create(h/'installation',{'installation.json':raw,'installation.sha256':p.sha(raw).encode(),'installation.sig':sig})
exercise(281,[tenant],pins,i/'bootstrap'/tenant/'installation.json')
assert boot.installation(t,tenant)[1]==grant
records=[]
pem=root.public_bytes(ser.Encoding.PEM)
chain=issuer.public_bytes(ser.Encoding.PEM)+pem
create(h/'installation',{'chain.pem':chain})
create(h,{'root.pem':pem})
def trial(tag,target,values,ok):
    import pexpect
    sources=[(a/(k+'.1')).read_text() for k in ['T0','T1',tag]]
    supplied=dict(REPO=str(repo),APPROVED_SHA='825de23c349467ee959921bf426ded0194bdb7a8',PRIVATE='/root',**values)
    script=h/'question.bash'
    text=re.sub(r"\b([A-Z][A-Z_0-9]*)='<[^'\n]+>'",lambda m:m[1]+'='+shlex.quote(supplied.pop(m[1])),'\n'.join(sources))
    assert not supplied
    script.write_text(text)
    child=pexpect.spawn('/bin/bash',[str(script)],encoding='utf8',timeout=25,echo=False)
    if ok:
        child.expect(r'번호 ([1-9][0-9]{3}): ')
        child.sendline('PC2 '+child.match[1])
    child.expect(pexpect.EOF)
    result=child.before
    child.close()
    if (child.exitstatus==0)!=ok:
        print('FAIL',tag,child.exitstatus,result[-600:])
        raise AssertionError(tag)
    if ok:
        assert 'HISTORY_WRITTEN '+target in result
        print('HISTORY_OK',tag,target,flush=True)
def test_history(number,label):
    k=str(number)
    opts=dict(TENANT=tenant,INSTALL_SHA=p.sha(raw))
    if number==392:opts['ROOT_PEM']=str(h/'root.pem')
    target=h/('history-'+label)/'history.json'
    trial(k,label,dict(opts,INSTALL_SHA='0'*64),False)
    assert not target.parent.exists()
    trial(k,label,opts,True)
    expected=canonical(dict(history=records))
    assert target.read_bytes()==expected
    trial(k,label,opts,False)
    assert target.read_bytes()==expected
    print('REFUSE_CHANGED_AND_EXISTING',number)
    return p.sha(expected)
for role,c in [('root',root),('issuer',issuer),('CP',cp),(ex.CLOSE,None)]:
    req=ex.request(grant,records,role,uid() if role=='CP' else grant['planId'],p.sha(role.encode()),grant['expires'])
    ack=auth.sign(ex.ACK,req,keys['bootstrap'])
    if c:records.append(dict(request=req,ack=ack,result=base64.b64encode(c.public_bytes(ser.Encoding.DER)).decode()))
    if c:
        idx=str(len(records)-1)
        create(i/'bootstrap'/tenant,{idx+'.request':canonical(req),idx+'.used':canonical(dict(request=req,ack=ack)),idx+'.ack':ack.encode(),idx+'.result':canonical(dict(result=records[-1]['result']))})
    if role=='CP':test_history(394,'issued')
    if role=='issuer':
        proof=test_history(392,'temporary')
        exercise(283,['temporary',tenant],[p.sha(chain),proof,p.sha(pem)],r/'founding-public-temporary/root.pem')
    if role==ex.CLOSE:
        body=dict(history=records,request=req,ack=ack)
        closure=canonical(dict(body=body,signature=auth.sign(ex.SEAL,body,keys['issuer'])))
        proof,=create(i/'bootstrap'/tenant,{'closure.json':closure})
        exercise(283,['full',tenant],[p.sha(chain),proof,p.sha(pem)],r/'founding-public-full/root.pem')
        block(283,False,'full',tenant,p.sha(chain),proof,'0'*64)
for stage in ['temporary','full']:
    op=uid()
    common=dict(operation=op,tenant=tenant,epoch=epoch)
    old=dict(common,oldChain='a'*64,forbiddenSpki=['b'*64],oldNodeIds=['old'])
    use=dict(common,caDigest='c'*64,controlSpki=pin('CP'),status='unused',leaves=[])
    plan=dict(common,control=dict(spki=pin('CP')),purpose=auth.PLAN,approvalMode='single-operator',approvalModeVersion=int(stage=='full'),expires=grant['expires'],renewal=None if stage=='temporary' else {},oldChain=old['oldChain'],forbiddenSpki=old['forbiddenSpki'],caDigest=use['caDigest'],use01b=dict(status='unused',leaves=[],recordDigest=p.sha(canonical(use))))
    if stage=='temporary':
        proof=canonical(dict(bootstrap=base64.b64encode(keys['bootstrap'].sign(boot.CP_DOMAIN+p.sha(raw).encode()+b'\0'+canonical(plan))).decode()))
    else:
        from datetime import datetime,timezone,timedelta
        plan.update(requester=uid(),members={'node'+str(j):dict(spki=p.sha(str(j).encode())) for j in range(1,6)})
        now=datetime.now(timezone.utc)
        receipt=auth.receipt(plan,canonical(plan),request_id=uid(),operator_person_id=uid(),decided_at=now,used_at=now,expires=now+timedelta(minutes=20))
        proof=auth.transfer(plan,canonical(plan),auth.sign_receipt(receipt,keys['product']),keys['transfer'],t)
    pins=create(h/('plan-'+stage),{'plan.json':canonical(plan),'legacy.json':canonical(old),'use01b.json':canonical(use),'plan-signatures.json':proof})
    exercise(282,[stage,tenant,op],pins,t/'founding'/op/'plan.json')
    home=t/'founding'/op
    auth.verify_issuance(plan,(home/'plan.json').read_bytes(),(home/'plan-signatures.json').read_bytes(),t)
    names=['CP']+([] if stage=='temporary' else ['node'+j for j in '1345'])
    data={n+'.csr':x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,n)])).sign(keys['CP'],None).public_bytes(ser.Encoding.PEM) for n in names}
    pins=create(r/'founding-public',data)
    offset=int(stage=='full')
    exercise(284+offset,[],pins,h/('csr-'+stage)/'CP.csr')
    block(287+offset,True,*pins)
    block(287+offset,False,'0'*64,*pins[1:])
    print('CSR_RECEIVE_OK',287+offset)
print('PLACEMENT_SEGMENT_OK synthetic authority and signed histories')
