from pathlib import Path
import os,runpy,sys,shutil,json,re,pexpect
from base64 import b64encode
from hashlib import sha256

base=Path('/opt/saintvision/repo')
field=base/'fieldtrial'
os.umask(0o077)
if len(sys.argv)==1:
    field.mkdir(parents=True)
    for part in ('tools','deploy','src','services'):
        (base/part).symlink_to(Path.cwd()/part)
    shutil.copy('access-trial/pc5/sv_round.py',field/'sv_round.py')
    script=Path(__file__).resolve()
    wrap=base/'trial'
    wrap.write_text(f'#!/bin/bash\nexec "{sys.executable}" -B "{script}" "$@"\n')
    wrap.chmod(0o700)
    for fixed in (False,True):
        if fixed:
            shutil.copy('access-trial/step/departure_note.py',field/'departure_note.py')
        data=dict(python=str(wrap),copy=str(base),step='round',batch='a'*64,without='-')
        raw=Path('tests/founding_blocks/NB-174.ps1').read_text()
        path=base/'trial.ps1'
        path.write_text(re.sub(r"(?m)^\$(\w+) = '<.*>'$",lambda m:"$"+m[1]+" = '"+data[m[1]]+"'",raw))
        c=pexpect.spawn('pwsh',['-NoLogo','-NoProfile','-File',str(path)],encoding='utf8',timeout=20,echo=False)
        c.logfile_read=sys.stdout
        if fixed:
            c.expect_exact('PLACE 를 적으세요: ')
            c.sendline('PLACE')
            c.expect_exact('ROUND READY 5')
            c.expect_exact('ROUND_STEP_OK round')
        else:
            c.expect_exact('MISSING_DEPARTURE_NOTE')
        c.expect(pexpect.EOF)
        c.close()
        assert (c.exitstatus==0)==fixed
        print('DIALOGUE_FIXED' if fixed else 'REPRODUCED_BEFORE_PLACE')
    sys.exit()
assert sys.argv[1:]==['-B',str(field/'sv_round.py'),'round','a'*64]
g=runpy.run_path(sys.argv[2])['renewal'].__globals__
relay=runpy.run_path(str(Path(__file__).resolve().parents[1]/'access-trial/access/sv-round'))
if (field/'departure_note.py').exists():
    sys.path.insert(0,str(field))
    import departure_note as note
    note.now=lambda:(None,None,{'batchDigest':'a'*64},set(),[])
try:
    relay['left']('a'*64)
except ModuleNotFoundError as e:
    assert e.name=='departure_note'
    sys.exit('MISSING_DEPARTURE_NOTE')
import departure_note as note
ids={s:'nod_'+str(i)*26 for i,s in enumerate(g['SLOTS'],1)}
papers={'request.json':b'{"request":{"operation":"trial"}}','response.json':b'{}','confirmation.json':b'{}'}
digest=g['digest']
manifest=dict(nodes=[dict(nodeId=n,proposalDigest=digest(b'{}')) for n in ids.values()],overlapExpiresAt='synthetic',
    batchId=digest(g['canonical']([g['regular'].PURPOSE,digest(papers['request.json']),digest(papers['response.json'])]))[:32])
papers['batch.json']=json.dumps(manifest).encode()
batch=digest(papers['batch.json'])
note.now=lambda:(None,None,{'batchDigest':batch},set(ids.values()),[])
assert relay['left'](batch) is None
mine=base/'issuance/exchange/trial'
mine.mkdir(parents=True)
for name,local in g['PAPERS'].items():
    (mine/local).write_bytes(papers[name])
(mine/'batch.json').write_bytes(papers['batch.json'])
def call(cfg,slot,action,b,**kw):
    assert b==batch
    if action=='export':
        assert relay['left'](b) is None
        return dict(first=True,approval={k:b64encode(v).decode() for k,v in papers.items()},nodes={n:{'rotation.json':'e30='} for n in ids.values()})
    assert action=='place'
    return dict(slot=slot,state='open',until=1800000000)
g.update(config=lambda:dict(nodes=ids),call=call,TRUST=base,read=Path.read_bytes,prepare5=lambda *a:None,collect=lambda *a:(None,{'nodes':5}))
g['renewal'](batch)
