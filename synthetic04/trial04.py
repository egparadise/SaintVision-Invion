"""Synthetic coordinates only. No field scripts or field values."""
from pathlib import Path
import sys,os,subprocess,json,tempfile,shutil,re
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here))
import common
ps=os.name=='nt' and '--bash' not in sys.argv
def slots(key,raw):
    return [dict(start=m.start(),end=m.end(),name=str(i),limit=512,pattern='x+') for i,m in enumerate(re.finditer(rb"'_*'",raw))]
common.slots=slots
def test(row):
    seq,phase,group,win,kind,n,b,x=row
    if kind:
        assert not (n or b or x)
        return
    raw=bytearray(b'.'*n);ref=b'';pos=0;values={}
    for i,(a,e,l) in enumerate(x):
        assert pos<=a<e<=n and e-a>=2
        raw[a:e]=b"'"+b'_'*(e-a-2)+b"'"
        values[str(i)]='x'*l
        ref+=b'.'*(a-pos)+(b"'" if win else b'')+b'x'*l+(b"'" if win else b'')
        pos=e
    ref+=b'.'*(n-pos)
    rec=dict(raw=raw.decode(),id=seq,slots=slots(seq,raw),count=len(x),manual='',sha=common.digest(raw),shell='powershell' if win else 'bash')
    assert common.fill(rec,values)==ref and len(ref)==b
    for a,v in [(dict(rec,sha=''),values),(dict(rec,manual='hold'),values)]+([(rec,dict(values,**{'0':'x;exit'}))] if x else []):
        try:common.fill(a,v)
        except ValueError:pass
        else:raise AssertionError
def run(rows):
    state={};closed=set();steps=[];out=[];phases=set()
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        if ps:
            steps=["$ErrorActionPreference='Stop'","if ($PSVersionTable.PSVersion.ToString(2) -ne '5.1'){throw 'version'}"]
            cmd=['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File','run.ps1']
        else:
            steps=['set -eu']
            cmd=['C:/Program Files/Git/bin/bash.exe' if os.name=='nt' else '/bin/bash','run.sh']
        for i,row in enumerate(rows,1):
            test(row)
            seq,phase,g,win,kind,*_=row
            assert seq==i
            phases.add(phase)
            if kind>=2:
                assert g==0
                if kind==3:closed.update(state)
                continue
            assert g>0 and g not in closed
            prev=state.get(g,0)
            marker=f'{seq}-{kind}'
            if ps:
                script=f"if ($v{g} -ne {prev}) {{throw 'order'}}\n$v{g}={seq}\nWrite-Output '{marker}'\n"
                if not prev:steps.append(f'$v{g}=0')
                file=f'{seq}.ps1'
                steps.append('. ./'+file)
            else:
                script=f'test "$v{g}" = {prev}\nv{g}={seq}\necho {marker}\n'
                if not prev:steps.append(f'v{g}=0')
                file=f'{seq}.sh'
                steps.append('source ./'+file)
            (root/file).write_bytes(script.encode())
            state[g]=seq;out.append(marker)
        assert phases==set(range(7))
        (root/cmd[-1]).write_bytes(('\n'.join(steps)+'\n').encode())
        assert subprocess.check_output(cmd,cwd=root,timeout=90).decode().splitlines()==out
        print('CHAIN_OK',sys.platform,ps,len(rows),len(state),len(phases),len(out),sum(v[4]==0 for v in rows))
for rows in json.loads((here/'vectors.json').read_bytes()):run(rows)

