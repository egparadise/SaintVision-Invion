"""Only release aggregate differences. No user records or per-person identifiers accepted."""
import argparse
import json
import sys
from pathlib import Path

def validated(rows):
    result={}
    for r in rows:
        if set(r)!={"bucket","users","clients"} or r["bucket"] not in ("app","other","master") or r["bucket"] in result:
            raise ValueError()
        counts=[r[k] for k in ("users","clients")]
        if any(type(n) is not int or n<0 for n in counts):raise ValueError()
        result[r["bucket"]]=counts
    if not {"master","app"}<=result.keys():raise ValueError()
    return result

def restored(lines,realm):
    totals={}
    seen=set()
    done=False
    for line in lines:
        if line.strip()=="PLAINTEXT_REMOVAL_VERIFIED":done=True
        if not line.startswith("COUNT "):continue
        _,name,users,clients,_,_,_=line.split()
        if name in seen or not users.isdecimal() or not clients.isdecimal():raise ValueError()
        seen.add(name)
        bucket="app" if name==realm else "master" if name=="master" else "other"
        row=totals.setdefault(bucket,dict(bucket=bucket,users=0,clients=0))
        row["users"]+=int(users)
        row["clients"]+=int(clients)
    if not done:raise ValueError()
    return validated(totals.values())

def main(a):
    left=validated(json.loads(l) for l in a.pg.read_text().splitlines() if l.strip())
    right=restored(a.h2.read_text().splitlines(),a.realm)
    for k in sorted(left.keys()|right.keys()):
        l=left.get(k,[0,0]);r=right.get(k,[0,0])
        print(json.dumps(dict(bucket=k,pc2=l,pc3=r,pc3_minus_pc2=[y-x for x,y in zip(l,r)])))
if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("pg","h2"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--realm",required=True)
    try:main(p.parse_args())
    except Exception:sys.exit("AGGREGATE_INPUT_UNVERIFIED")

