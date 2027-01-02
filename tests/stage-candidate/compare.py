"""Uses the actual assembler code without executing the commands."""
from pathlib import Path
import inspect,sys,types,hashlib,re
sys.path.insert(0,str(Path(__file__).resolve().parent))
import stage as z,verify
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
import s5_s8,s9_s13,s14_first,continuous
src=continuous.document_sources()
D=z.registry()
for f in (s5_s8,s9_s13,s14_first,continuous):print(f.__name__,z.digest(Path(f.__file__).read_bytes()))
for name,r in D.items():
    part=2 if name.endswith('.ps') else 1
    assert src[r['id']][part-1][2].encode()==r['raw'].encode(),name
print('SOURCE_MATCH',len(D))
b={(k,i):raw for k,l in src.items() for i,(_,_,raw) in enumerate(l,1)}
f=dict(repos={'pc3':'/repo'},dirs={'pc3':'/private'})
out=[]
obj=types.SimpleNamespace(b=b,l={'t4':{'pc3':dict.fromkeys('THIS_NODE PY LAN ROOT NORMAL PRIVATE'.split(),'/x')}},f=f,c={'paste':lambda pc,s,steps:out.append(s)})
hits={}
for row in z.route():
    k=row['key'];r=D[k]
    if r['manual']:continue
    pub,h=verify.inputs(row,r)
    body,v=z.render(row,r,pub,h.__getitem__,lambda *a:None)
    if r['shell']=='powershell':
        # Independent positional oracle, not a claim that the Linux stand-in uses PS.
        it=iter(v[s['name']] for s in r['slots'])
        oracle=re.sub(r"'<[^'\n]+>'",lambda m:"'"+next(it)+"'",r['raw'])
        kind='PS_reference'
    elif row['stage']=='S13':
        s9_s13.Later.invoke(obj,'pc3',k,v)
        oracle=out.pop().split('\n',1)[1]
        header=(b['T0',1]+'\n'+s5_s8.render(b['T4',1],**obj.l['t4']['pc3'])+'\n') if k in ('10a','10c') else (b['T0',1]+'\n'+s5_s8.render(b['T1',1],REPO='/repo',PRIVATE='/private',APPROVED_SHA=s9_s13.BASE)+'\n')
        assert oracle.startswith(header)
        oracle=oracle[len(header):];kind='Later.invoke'
    else:
        full=s14_first.Cycle.paste(obj,'pc3',k,**v)
        header='set -e\n'+b['T0',1]+'\n'+s5_s8.render(b['T1',1],REPO='/repo',PRIVATE='/private',APPROVED_SHA=s14_first.BASE)+'\n'
        assert full.startswith(header)
        oracle=full[len(header):];kind='Cycle.paste'
    assert oracle.encode()==body,k
    hits[kind]=hits.get(kind,0)+1
print(hits)
