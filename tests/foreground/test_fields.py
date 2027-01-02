from pathlib import Path
import sys,os,re,collections,base64,json,subprocess,tempfile
sys.path.insert(0,str(Path(__file__).resolve().parent))
import human as z
plan,reg=z.load()
def sample(t):
    if t['pattern']==z.B64:return 'e30='
    if t['name'] in ('REQUEST_SHA','GRANT_SHA','SHA'):return z.digest(b'{}')
    for v in ['a'*64,'12345678-1234-4000-8000-123456789abc','/srv/sv/node_host_boot.py' if t['name']=='TOOL' else '/srv/sv',r'C:\sv\bin','absent','none','nod_'+'A'*26,'https://login.test','2027-01-02T00:00:00Z','abc','sha256:'+'a'*64,'22','a'*128]:
        if re.fullmatch(t['pattern'],v):return v
    raise ValueError(t)
def fixture(r):
    b=reg[r['key']]
    v={t['name']:sample(t) for t in z.fields(r,b) if t['name'] not in r['fixed']}
    return dict(v,**r['fixed'])
def refused(fn):
    try:fn()
    except (ValueError,KeyError,TypeError):return
    raise AssertionError('not rejected')
def check():
    stats=collections.defaultdict(collections.Counter)
    for r in plan:
        k=r['key'];b=reg[k];c=stats[r['stage']]
        c['calls']+=1
        if r['manual']:
            c['manual']+=1
            c['manual fields']+=dict(zip(['199d','199e','199d.ps','261','175b','175c','175f'],[0,0,2,3,3,11,2]))[k]
            continue
        v=fixture(r)
        out=z.fill(r,b,v)
        c['person']+=len(r['why'])
        c['card/file']+=len(v)-len(r['fixed'])-len(r['why'])
        c['word']+=bool(r['word'])
        refused(lambda:z.fill(r,b,dict(v,extra='a')))
        refused(lambda:z.fill(r,dict(b,raw=b['raw']+' '),v))
        if v:
            n=next(iter(v))
            for bad in ("'",'"','\n','$',';','\x60',' ','<','&','|'):
                refused(lambda:z.fill(r,b,dict(v,**{n:v[n]+bad})))
            refused(lambda:z.fill(r,b,{a:x for a,x in v.items() if a!=n}))
        if b['shell']=='powershell':
            it=iter(v[t['name']] for t in z.fields(r,b))
            expected=re.sub(r"'<[^'\n]+>'",lambda m:"'"+next(it)+"'",b['raw'])
            assert expected.encode()==out,k
        if b['shell']=='bash' and os.name=='posix':
            subprocess.run(['bash','-n'],input=out,check=True)
    for k,c in stats.items():print(k,dict(c))
    print('TOTAL',dict(sum(stats.values(),collections.Counter())))
    lanes={(r['pc'],r['phase']) for r in plan}
    for pc,phase in lanes:
        steps=z.lane(plan,pc,phase)
        assert len(set(r['setup'] for r in steps if not r['manual']))==1,(pc,phase)
        assert all('|' not in r['stop'] for r in steps)
    assert len(plan)==142 and len(lanes)==36 and 'ROUND READY' in plan[70]['wait']
    assert all('5분' in r['wait'] for r in plan if r['key'] in ('10c','235a'))
    print('SHELL_LANES',len(lanes))
if __name__=='__main__':check()
