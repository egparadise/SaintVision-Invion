from pathlib import Path
import sys,json,os,re,collections,subprocess,shlex
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root))
import human as z
from test_fields import sample,refused
rows=json.loads((root/'extended-plan.json').read_bytes())
reg=json.loads((root/'extended-blocks.json').read_bytes())
def fixture(t):
    try:return sample(t)
    except ValueError:pass
    for x in ['age1'+'a'*58,'prj_'+'A'*26,'2027-01-01T02:00+09:00','1:2','1:2:3','a'*24,'a'*32,'YES','1234567890:2','-']:
        if re.fullmatch(t['pattern'],x):return x
    return sample(t)
def check():
    done=set();counts=collections.Counter()
    for r in rows:
        if r['kind']!='code':
            assert 'key' not in r and 'fields' not in r
            continue
        b=reg[r['key']]
        assert b['sha']==z.digest(b['raw'].encode())
        assert (b['shell']=='powershell')==(r['pc']==5)
        counts['lanes-'+r['phase']]+=1
        if r['manual']:continue
        vals={t['name']:fixture(t) for t in z.fields(r,b) if t['name'] not in r['fixed']}
        card={n:v for n,v in vals.items() if n not in r['why']}
        z.ask=lambda s:vals[s.split(' · ')[0]]
        z.say=lambda *args:None
        out=z.prepare(r,b,card)
        assert out==z.fill(r,b,{**vals,**r['fixed']})
        refused(lambda:z.prepare(r,b,{**card,'UNKNOWN':'bad'}))
        if not r['origin']:
            parts=iter([{**vals,**r['fixed']}[t['name']] for t in z.fields(r,b)])
            # Independent whole-literal substitution, no slot offsets.
            quote=shlex.quote if b['shell']=='bash' else lambda v:"'"+v+"'"
            expect=re.sub(r"'<[^'\n]+>'",lambda m:quote(next(parts)),b['raw'])
            assert expect.encode()==out and next(parts,None)==None,r['key']
        if os.name=='posix' and b['shell']=='bash':
            subprocess.run(['bash','-n'],input=out,check=True)
        if os.name=='nt' and b['shell']=='powershell':done.add(out.decode())
        counts[b['shell']]+=1
    if done:
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'trial.json';p.write_text(json.dumps(sorted(done)),encoding='ascii')
            subprocess.run(['powershell.exe','-NoProfile','-Command',"$ErrorActionPreference='Stop'\nif ($PSVersionTable.PSVersion.ToString() -notlike '5.1.*'){throw 'version'}\nforeach($body in (Get-Content -Raw -LiteralPath $env:TEST_PLAN_JSON | ConvertFrom-Json)){ $null=[scriptblock]::Create($body) }"],env={**os.environ,'TEST_PLAN_JSON':str(p)},check=True)
    for phase in {r['phase'] for r in rows if r['kind']=='code'}:
        matches=[r for r in rows if r.get('phase')==phase]
        assert len({(r['pc'],r['stage'],r['setup']) for r in matches})==1
        assert z.lane([r for r in rows if r['kind']=='code'],matches[0]['pc'],phase)==matches
        for r in rows:
            if matches[0]['seq']<r['seq']<matches[-1]['seq']:
                assert r['kind']!='pending'
                assert r['kind']!='outside' or r['pc']!=matches[0]['pc']
    for r in rows:
        if r['kind']=='pending':assert r['id'] in ('272','187','51a','137a')
        if r['id']=='174':assert reg[r['key']]['sha'].startswith('bbb64c07')
    assert len([r for r in rows if r['id']=='!finish'])==4
    assert len([r for r in rows if r['id']=='175f' and r['stage']=='S15'])==2
    print('LANE_BOUNDARIES_OK')
    print('PREPARE_OK',counts['bash'],counts['powershell'],'PS51 unique',len(done))
if __name__=='__main__':check()
