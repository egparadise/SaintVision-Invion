"""Build public input forms, never save comparison answers."""
import sys,json,collections
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import human as h
def forms():
    rows,reg=h.load()
    result={}
    for r in rows:
        key=r['phase']+'-pc'+str(r['pc'])
        sheet=result.setdefault(key,dict(plan=h.PLAN,phase=r['phase'],pc=r['pc'],rows={}))
        sheet['rows'][str(r['seq'])]={n:None for n in r['fields'] if not r['manual'] and n not in r['fixed'] and n not in r['why']}
    return result
def check(data):
    name=data['phase']+'-pc'+str(data['pc'])
    expected=forms()[name]
    h.require(data.keys()==expected.keys() and data['plan']==h.PLAN and data['rows'].keys()==expected['rows'].keys())
    rows,reg=h.load()
    for seq,vals in data['rows'].items():
        h.require(vals.keys()==expected['rows'][seq].keys())
        row=rows[int(seq)-1]
        for t in h.fields(row,reg[row['key']]):
            if t['name'] not in vals:continue
            v=vals[t['name']]
            if isinstance(v,str):h.validate(t,v)
            else:h.require(type(v)==dict and set(v)=={'path','field'} and Path(v['path']).is_absolute() and v['path'].endswith('.json') and v['field'].isidentifier())
if __name__=='__main__':
    target=Path(sys.argv[2])
    if sys.argv[1]=='forms':
        target.mkdir(mode=0o700)
        for name,x in forms().items():(target/(name+'.json')).write_bytes(h.encode(x))
    elif sys.argv[1]=='check':
        raw=h.readfile(target);check(json.loads(raw,object_pairs_hook=h.unique))
        print('CARD_FORMAT_OK',h.digest(raw))
    else:raise SystemExit(2)
