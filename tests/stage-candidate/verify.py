"""Offline only. Never passes real commands to a product or sends a secret."""
from pathlib import Path
import collections,sys,hashlib,subprocess,shutil,os,re,base64,tempfile,json
sys.path.insert(0,str(Path(__file__).resolve().parent))
import stage as z
H='a'*64
U='12345678-1234-4000-8000-123456789abc'
def sample(s):
    pat=s['pattern']
    if pat==z.B64:return 'e30='
    if s['name'] in ('REQUEST_SHA','GRANT_SHA','SHA'):return z.digest(b'{}')
    for v in [H,U,'/srv/sv/node_host_boot.py' if s['name']=='TOOL' else '/srv/sv','C:\\sv\\bin','none','nod_'+'A'*26,'https://login.test','2027-01-02T00:00:00Z','abc','sha256:'+H,'22',H*2]:
        if re.fullmatch(pat,v):return v
    raise AssertionError(s)
def inputs(row,r):
    fields=z.sources(row,r)
    vals={s['name']:sample(s) for s in r['slots'] if fields[s['name']]!='fixed'}
    pub={k:dict(value=v,source=fields[k]) for k,v in vals.items() if fields[k]!='person'}
    human={k:v for k,v in vals.items() if fields[k]=='person'}
    return pub,human
def bad(fn):
    try:fn()
    except (ValueError,KeyError):return
    raise AssertionError('should stop')
def check():
    D=z.registry()
    counts=collections.defaultdict(collections.Counter)
    seen=set()
    ps=[];bash=[]
    for row in z.route():
        k=row['key'];r=D[k];c=counts[row['stage']]
        c['calls']+=1
        if r['manual']:
            c['manual']+=1
            continue
        public,answers=inputs(row,r)
        shown=[]
        body,v=z.render(row,r,public,answers.__getitem__,lambda *x:shown.append(x))
        assert not set(answers).intersection(x[0] for x in shown)
        if answers:bad(lambda:z.render(row,r,{**public,**answers},answers.__getitem__,print))
        c['person']+=len(answers);c['fixed']+=len(z.fixed(row));c['public']+=len(public)
        if k not in seen:
            print('CHECK',k)
            seen.add(k)
            bad(lambda:z.fill(dict(r,raw=r['raw']+' '),v))
            bad(lambda:z.fill(dict(r,count=r['count']+1),v))
            bad(lambda:z.fill(r,{**v,'EXTRA':'x'}))
            if v:
                field=next(iter(v));bad(lambda:z.fill(r,{x:y for x,y in v.items() if x!=field}))
                bad(lambda:z.fill(dict(r,slots=[dict(r['slots'][0],start=0),*r['slots'][1:]]),v))
                for unsafe in ["'",'"','\r','\n','$','\x60',';','&','|','<x>','*',' ','\x00','a'*8193]:
                    bad(lambda:z.fill(r,{**v,field:v[field]+unsafe}))
        if r['shell']=='bash':bash.append(body)
        else:ps.append(body)
    for name,c in counts.items():print(name,dict(c))
    print('ALL',sum(counts.values(),collections.Counter()))
    bad(lambda:z.restore(b'abc',b'axy',[(1,2,1,2)]))
    bad(lambda:z.checked(b'{}','0'*64))
    if os.name=='nt':
        # One Windows PowerShell 5.1 parser, all completed scripts in memory.
        cmd="""$ErrorActionPreference='Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {throw 'version'}
$count=0
while ($null -ne ($s=[Console]::ReadLine())) {
 $text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s))
 $null=[ScriptBlock]::Create($text)
 $count++
}
Write-Output $count"""
        out=subprocess.check_output(['powershell.exe','-NoProfile','-NonInteractive','-EncodedCommand',base64.b64encode(cmd.encode('utf-16le')).decode()],input=b''.join(base64.b64encode(x)+b'\n' for x in ps))
        assert int(out)==len(ps)
        print('PS51_PARSE',len(ps))
    else:
        for raw in bash:subprocess.run(['bash','--noprofile','--norc','-n'],input=raw,check=True)
        print('BASH_PARSE',len(bash))
    return counts

if __name__=='__main__':check()
