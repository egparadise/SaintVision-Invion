from pathlib import Path
import sys,re,hashlib,json,difflib
sys.path.insert(0,str(Path(__file__).resolve().parent))
from stage import entry,require,encode,digest
wanted=set('197 159 154 155 199b 199d 199e 261 235c 10a 10b 235a 10c 279 246 235b 174 272 179 273a 274 167 227 273b 275 T2 236a 236b 139 140 141 176 175a 175b 175c 142a 142b 142c 173 175d 175e 144 175f'.split())
def scan(n):
 for p in sorted(n.glob('*.md')):
  key=None
  for m in re.finditer(r'(?m)^#{1,6} +([^\n]*)|^```(bash|powershell|sh|ps1) *\n([\s\S]*?)^``` *$',p.read_bytes().decode('utf8')):
   if m[1]:
    k=re.match(r'\x60?NB-([\w-]+)',m[1])
    key=k[1] if k else None
   elif key in wanted: yield p,key,m[2],m[3]

def generate(n):
    records={}
    for p,k,lang,b in scan(n):
        name=k+('.ps' if k in ('199d','199e') and lang=='powershell' else '')
        require(name not in records)
        try:records[name]=entry(k,lang,b,p.name)
        except Exception:
            print('STOP NB-'+name);raise
    require(wanted=={r['id'] for r in records.values()})
    return records
if __name__=='__main__':
    dst=Path(sys.argv[2])
    now=encode(generate(Path(sys.argv[1])))
    if dst.exists():
        print(''.join(difflib.unified_diff(dst.read_text(encoding='utf8').splitlines(True),now.decode().splitlines(True),n=0)))
    else:
        with dst.open('xb') as f:f.write(now)
    print(digest(now))
