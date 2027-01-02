"""S3 ordinary-user public key handoff, hosted synthetic fixtures only."""
from pathlib import Path
from hashlib import sha256
import os, sys, re, shlex, subprocess
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

def public(raw):
    key=ser.load_pem_public_key(raw)
    if not isinstance(key,Ed25519PublicKey) or key.public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)!=raw:
        raise ValueError('one Ed25519 public key required')
    return sha256(key.public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo)).hexdigest()

def field(label,**values):
    assert os.environ['GITHUB_ACTIONS']=='true' and os.environ['GITHUB_REF']=='refs/heads/ci/codex/field-linkage'
    assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted' and os.geteuid()==0
    args=dict(REPO=str(Path.cwd()),APPROVED_SHA=os.environ['GITHUB_SHA'],PRIVATE='/root',**values)
    def read(n):
        raw=Path('scope-'+n+'.bash').read_text('utf8')
        return re.sub(r"([A-Z_0-9]+)='<[^'>]+>'",lambda m:m[1]+'='+shlex.quote(str(args[m[1]])),raw)
    text='\n'.join(map(read,['T0','T1',label]))
    proc=subprocess.run(['bash','-c',text],stdin=subprocess.DEVNULL,capture_output=True,timeout=90)
    if proc.returncode:
        raise RuntimeError(label+' stopped')
    return proc.stdout.decode().splitlines()

def create():
    out=Path('/root/s3-product')
    lines=field('145',OUT=out)
    pub=(out/'product.pub').read_bytes()
    pin=public(pub)
    assert 'PRODUCT_KEY_READY '+pin in lines
    assert (out/'product.spki-sha256').read_bytes()==(pin+'\n').encode()
    assert len([x for x in lines if x.startswith('0:600 ')])==3
    dest=Path('public145')
    dest.mkdir()
    with (dest/'product.pub').open('xb') as f:f.write(pub)
    print('digest='+sha256(pub).hexdigest())

def install():
    trust=Path('/etc/saintvision/node-transition-approval')
    seen=set()
    for name,src,sub in [('operator',Path('returned/operator.pub'),''),('owner',Path('owner146/owner.pub'),'approval-mode'),
                        ('product',Path('/root/s3-product/product.pub'),'issuance')]:
        raw=src.read_bytes()
        pin=public(raw)
        assert pin not in seen
        seen.add(pin)
        lines=field('147a',ROLE=name,SRC=src.resolve(),PIN=pin)
        assert 'PUBLIC_KEY_INSTALLED '+name+' '+pin in lines
        assert (trust/sub/(name+'.pub')).read_bytes()==raw
        assert (trust/sub/(name+'.spki-sha256')).read_bytes()==(pin+'\n').encode()
        print('PC3_INSTALL_OK',name)

if __name__=='__main__':
    if not __debug__:raise RuntimeError()
    {'create':create,'install':install}[sys.argv[1]]()
