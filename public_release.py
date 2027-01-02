"""Disposable first-release signing transport only. Never use an actual grant."""
import os, sys, json, hashlib
from pathlib import Path
from uuid import UUID,uuid4
from datetime import datetime,timedelta,timezone
from cryptography.hazmat.primitives import serialization
sys.path.insert(0,str(Path('tools').resolve()))
import node_first_release_signing as sign
import node_finalization_release as rel
from node_transition_approval import digest,require

LABELS={k:digest(('disposable-'+k).encode()) for k in
        ('inventory','checkpoint','controlCommit','restoreEvidence','batch')}
NODE='nod_'+'0'*26

def validate(raw,pin):
    grant,body,key=sign.review(raw,pin)
    for field in ('verifiedAt','expires'):
        stamp=datetime.fromisoformat(grant[field])
        assert stamp.isoformat()==grant[field] and stamp.microsecond==0
    assert datetime.fromisoformat(grant['expires'])-datetime.fromisoformat(grant['verifiedAt'])==rel.MAX_AGE
    assert grant['node']==NODE and grant['generation']==1 and grant['purpose']==rel.PURPOSE
    assert all(grant[k]==v for k,v in LABELS.items())
    assert all(UUID(grant[k]).version==4 for k in ('tenant','epoch','operation','nonce'))
    assert json.loads(raw)['replyKey'].encode()==key.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    return grant

def request():
    now=datetime.now(timezone.utc).replace(microsecond=0)
    grant=dict(LABELS,purpose=rel.PURPOSE,verifiedAt=now.isoformat(),expires=(now+rel.MAX_AGE).isoformat(),
               tenant=str(uuid4()),epoch=str(uuid4()),operation=str(uuid4()),nonce=str(uuid4()),node=NODE,generation=1)
    body=rel.canonical(grant)
    return grant,rel.PURPOSE.encode()+b'\0'+body

def hosted():
    require(os.getenv('GITHUB_ACTIONS')=='true' and os.getenv('RUNNER_ENVIRONMENT')=='github-hosted'
            and os.getenv('GITHUB_REF')=='refs/heads/ci/codex/field-linkage' and __debug__, 'hosted test only')

def issue():
    hosted()
    import node_fixed_backup as fixed
    from node_writer_evidence import exclusive
    from node_transition_approval import secure
    root=Path('/root/first-disposable')
    root.mkdir(mode=0o700)
    grant,payload=request()
    def folder(path):
        if path!=root:path.mkdir(mode=0o700)
        return secure(path)
    def send(path,raw):
        assert validate(raw,digest(raw))==grant
        exclusive(path,raw)
        public=Path('outgoing')
        public.mkdir(mode=0o755)
        exclusive(public/'request.pending',raw)
        (public/'request.pending').chmod(0o644)
        (public/'request.pending').rename(public/'request.json')
    signer=sign.RemoteSigner(root,directory=folder,publish=send,check=secure)
    sig=signer.sign(payload)
    scope={k:grant[k] for k in rel.SCOPE}
    rel.check_terms(grant,scope)
    assert fixed.signed_document(rel.canonical(grant),sig,rel.PURPOSE,Path('/root/bridge-trust'))==grant
    exclusive(root/'verified',digest(payload).encode())

def deliver():
    hosted()
    from node_writer_evidence import exclusive
    from node_transition_approval import secure
    import time
    raw=Path('outgoing/request.json').read_bytes()
    pin=os.environ['REQUEST_PIN']
    grant=validate(raw,pin)
    root=Path('/root/first-disposable')
    folder=secure(root/grant['nonce'])
    assert secure(folder/'request.json').read_bytes()==raw
    response=Path('answered/response.json').read_bytes()
    assert digest(response)==os.environ['ANSWER_PIN']
    sign.check_response(response,pin)
    exclusive(folder/'response.json',response)
    for _ in range(40):
        if (root/'verified').exists():
            assert secure(root/'verified').read_bytes()==digest(rel.PURPOSE.encode()+bytes([0])+rel.canonical(grant)).encode()
            print('FIRST_RELEASE_SIGNATURE_VERIFIED')
            return
        time.sleep(.5)
    raise RuntimeError('no product verification')

if __name__=='__main__':
    {'issue':issue,'deliver':deliver}[sys.argv[1]]()
