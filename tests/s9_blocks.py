"""S9 seam only. Use the two site blocks on a separate clean product checkout."""
from pathlib import Path
import hashlib, json, re, shlex, subprocess, os
from datetime import datetime, timedelta

HERE=Path(__file__).resolve().parent/'founding_blocks'
OUT=Path('/etc/saintvision/handover/plan-full')
TOOL=Path('/root/s9/plan47.py')


def run(block,n,**fields):
    rc,text=block("pc3",n,fields)
    if rc: raise RuntimeError("S9 block stopped "+n)
    return text.splitlines()


def create(linux,*,block):
    lines=run(block,'220a',DSN=linux.dsn,PUBLIC=linux.public,EVIDENCE=linux.evidence,
              REQUESTER=linux.r.person,PREVIOUS='none')
    assert 'PLAN47_READY' in lines
    raw=(OUT/'plan.json').read_bytes()
    doc=json.loads(raw)
    if doc["renewal"]["overlapSeconds"]!=14400 or "IMPORT_STRICTLY_BEFORE" not in " ".join(lines):
        raise RuntimeError("S9 overlap")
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


def register(linux,raw,*,block):
    assert raw==(OUT/'plan.json').read_bytes()
    pin=hashlib.sha256(raw).hexdigest()
    lines=run(block,'220b',DSN=linux.dsn,OPERATION=json.loads(raw)['operation'],CONFIRM=pin)
    assert 'PLAN47_REGISTERED' in lines
    result,=[json.loads(line) for line in lines if line.startswith('{')]
    assert result['sha256']==pin
    print('S9_REGISTERED_AND_BOUND',flush=True)
    return result
