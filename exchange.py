"""One hosted run, two jobs. Only public synthetic, typed objects are eligible."""
import os, re, sys, json, time, subprocess, stat
from pathlib import Path
from uuid import UUID
from datetime import datetime, timezone
from bridge import ev, sha, require, validate, NAMES

def tag(run,attempt):
    require(all(re.fullmatch('[1-9][0-9]*',v) for v in (run,attempt)))
    return 'writer-'+run+'-'+attempt+'-'

def plain(folder,names):
    require(folder.is_dir() and not folder.is_symlink() and set(x.name for x in folder.iterdir())==names)
    for name in names:
        f=folder/name
        info=f.lstat()
        require(stat.S_ISREG(info.st_mode) and not getattr(info,'st_file_attributes',0)&0x400 and info.st_nlink==1 and 0<info.st_size<=32768)
        data=f.read_bytes()
        require(not re.search(rb'(?i)private[ _-]?key|password|bearer |access.token|github[_]pat_|gh[pousr]_|AKIA[0-9A-Z]{16}',data))

def scan(folder,pin,reply=False):
    plain(folder,NAMES if reply else {'stopped.json'})
    raw=(folder/'stopped.json').read_bytes()
    require(sha(raw)==pin)
    doc=ev.checked(raw)
    require(doc['logins']==['synthetic_writer'] and set(doc['writers'])=={ev.API,ev.WORKER,ev.OBSERVER})
    for k in ('tenant','epoch'):require(UUID(doc[k]).version==4)
    for item in doc['writers'].values():
        require(item[1:5]==['exited',0,False,False] and item[7:]==[0,'unless-stopped'])
        for stamp in item[5:7]:
            require(datetime.fromisoformat(stamp).isoformat()==stamp and stamp.endswith('+00:00'))
    if reply:
        validate(folder,Path('input/stopped.json').read_bytes(),pin)
        return sha(ev.canonical({n:sha((folder/n).read_bytes()) for n in sorted(NAMES)}))
    return pin

def choose(entries,prefix,run):
    found=[a for a in entries if a['name'].startswith(prefix)]
    if not found:return None
    require(len(found)==1)
    artifact=found[0]
    require(not artifact['expired'] and str(artifact['workflow_run']['id'])==run)
    digest=artifact['name'][len(prefix):]
    require(re.fullmatch('[a-f0-9]{64}',digest))
    return digest

def wait(prefix,run):
    end=time.monotonic()+900
    while time.monotonic()<end:
        raw=subprocess.check_output(['gh','api','repos/egparadise/SaintVision-Invion/actions/runs/'+run+'/artifacts?per_page=100'],timeout=25)
        obj=json.loads(raw)
        require(obj['total_count']==len(obj['artifacts']))
        digest=choose(obj['artifacts'],prefix,run)
        if digest:return digest
        time.sleep(7)
    raise TimeoutError('counterpart not ready')

def release_step(step,base,run):
    import public_release as first
    first.hosted()
    pin=os.environ.get('REQUEST_PIN','')
    if step=='await-grant':
        print('digest='+wait(base+'grant-',run))
    elif step=='await-answer':
        require(re.fullmatch('[a-f0-9]{64}',pin))
        print('digest='+wait(base+'answer-'+pin+'-',run))
    elif step in ('grant','review-grant'):
        folder=Path('outgoing')
        plain(folder,{'request.json'})
        raw=(folder/'request.json').read_bytes()
        if step=='grant':pin=sha(raw)
        first.validate(raw,pin)
        print('digest='+pin)
    elif step=='answer':
        raw=Path('outgoing/request.json').read_bytes()
        first.validate(raw,pin)
        folder=Path('C:/synthetic/answered')
        plain(folder,{'response.json'})
        response=(folder/'response.json').read_bytes()
        first.sign.check_response(response,pin)
        print('digest='+sha(response))
    else:raise ValueError('unknown step')

def main(step):
    env=os.environ
    require(env['GITHUB_REPOSITORY']=='egparadise/SaintVision-Invion' and env['GITHUB_REF']=='refs/heads/ci/codex/field-linkage' and env['RUNNER_ENVIRONMENT']=='github-hosted')
    run=env['GITHUB_RUN_ID']
    base=tag(run,env['GITHUB_RUN_ATTEMPT'])
    pin=env.get('INPUT_PIN','')
    if step in ('product-check','verify-product','owner-check','owner-verify'):
        from public_keys import public
        owner=step.startswith('owner')
        name='owner.pub' if owner else 'product.pub'
        folder=Path('C:/synthetic/owner146' if step=='owner-check' else 'owner146') if owner else Path('public145')
        plain(folder,{name})
        data=(folder/name).read_bytes()
        public(data)
        if step=='verify-product':require(sha(data)==env['PRODUCT_SHA'])
        if step=='owner-verify':require(sha(data)==env['OWNER_SHA'])
        print('digest='+sha(data))
    elif step=='await-product':print('digest='+wait(base+'product-',run))
    elif step=='await-owner':
        require(re.fullmatch('[a-f0-9]{64}',env['PRODUCT_SHA']))
        print('digest='+wait(base+'owner-'+env['PRODUCT_SHA']+'-',run))
    elif step=='ready':
        Path('ready.txt').write_text(base,encoding='ascii')
        print('name='+base+'ready-'+sha(base.encode()))
    elif step=='await-ready':
        require(wait(base+'ready-',run)==sha(base.encode()))
    elif step=='await-input':print('digest='+wait(base+'input-',run))
    elif step=='await-return':
        require(re.fullmatch('[a-f0-9]{64}',pin))
        print('digest='+wait(base+'return-'+pin+'-',run))
    elif step=='input':print('digest='+scan(Path('input'),pin))
    elif step=='return':print('digest='+scan(Path('C:/synthetic/returned'),pin,True))
    else:release_step(step,base,run)
if __name__=='__main__':main(sys.argv[1])
