"""S9 seam only. Use the two site blocks on a separate clean product checkout."""
from pathlib import Path
import hashlib, json, re, shlex, subprocess, os
from datetime import datetime, timedelta

HERE=Path(__file__).resolve().parent/'founding_blocks'
OUT=Path('/etc/saintvision/handover/plan-full')
TOOL=Path('/root/s9/plan47.py')


def run(n,**fields):
    assert os.environ['GITHUB_REF']=='refs/heads/ci/codex/field-linkage'
    assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted' and os.geteuid()==0
    values=dict(REPO='/root/s9/product',APPROVED_SHA=os.environ['S9_PRODUCT'],PRIVATE='/root/s9',TOOL=TOOL,**fields)
    def text(label):
        data=(HERE/('NB-'+label+'.bash')).read_text()
        return re.sub(r"([A-Z_0-9]+)='<[^'>]+>'",lambda m:m[1]+'='+shlex.quote(str(values[m[1]])),data)
    program='\n'.join(map(text,['T0','T1',n]))
    assert "'<" not in text(n)
    proc=subprocess.run(['bash','-c',program],stdin=subprocess.DEVNULL,capture_output=True,timeout=120)
    if proc.returncode:
        codes=re.findall(rb'PLAN47_STOP ([A-Za-z]{1,40}) ',proc.stderr)
        print('STOP',n,proc.returncode,codes,flush=True)
        raise RuntimeError('S9 block stopped')
    return proc.stdout.decode().splitlines()


def create(linux):
    lines=run('220a',DSN=linux.dsn,PUBLIC=linux.public,EVIDENCE=linux.evidence,
              REQUESTER=linux.r.person,PREVIOUS='none')
    assert 'PLAN47_READY' in lines
    raw=(OUT/'plan.json').read_bytes()
    doc=json.loads(raw)
    archive=Path('/etc/saintvision/founding-plans')/doc['operation']/'original'
    old=(archive/'plan.json').read_bytes()
    t=datetime.fromisoformat(doc['expires'])-timedelta(hours=4)
    before=(t+timedelta(hours=71)).isoformat().encode()
    after=(t+timedelta(hours=47)).isoformat().encode()
    assert old.count(before)==6 and old.replace(before,after)==raw
    for name in ('use01b.json','legacy.json'):
        assert (archive/name).read_bytes()==(OUT/name).read_bytes()
    for label,data in [('ORIGINAL_SHA256',old),('PLAN_SHA256',raw)]:
        assert label+' '+hashlib.sha256(data).hexdigest() in lines
    print('S9_ORIGINAL_AND_SIX_VERIFIED',flush=True)
    return OUT


def register(linux,raw):
    assert raw==(OUT/'plan.json').read_bytes()
    pin=hashlib.sha256(raw).hexdigest()
    lines=run('220b',DSN=linux.dsn,OPERATION=json.loads(raw)['operation'],CONFIRM=pin)
    assert 'PLAN47_REGISTERED' in lines
    result,=[json.loads(line) for line in lines if line.startswith('{')]
    assert result['sha256']==pin
    print('S9_REGISTERED_AND_BOUND',flush=True)
    return result
