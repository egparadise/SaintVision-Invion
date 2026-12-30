"""Build an isolated restore tool copy; the approved backup package is read-only."""
import hashlib
from pathlib import Path
import shutil
import sys

PIN="08763b948c007e695d4431c2e8ec1c060f41098d518df9ceb40607cf1c4ce7ed"
def prepare(source,dest):
    raw=(source/"restore.py").read_bytes()
    if hashlib.sha256(raw).hexdigest()!=PIN or dest.exists() or source.resolve() in dest.resolve().parents:
        raise ValueError("unapproved source or destination")
    text=raw.decode().replace("\r\n","\n")
    def edit(old,new):
        nonlocal text
        if text.count(old)!=1:raise ValueError("source layout")
        text=text.replace(old,new)
    edit('        if name=="master":','''        clients=0
        while True:
            page=api(prefix+"/clients?briefRepresentation=true&first="+str(clients)+"&max=100",auth)
            check(isinstance(page,list) and clients<1000000)
            clients+=len(page)
            if len(page)<100:break
        if name=="master":''')
    edit('n,previous,missing=rows.get(bucket,(0,None,False))','n,previous,missing,prior_clients=rows.get(bucket,(0,None,False,0))')
    edit('missing or latest is None','missing or latest is None,prior_clients+clients')
    edit('for name,(n,t,partial) in sorted(result.items()):','for name,(n,t,partial,clients) in sorted(result.items()):')
    edit('print(name,n,dt.datetime','print("COUNT",name,n,clients,dt.datetime')
    derived=hashlib.sha256(text.encode()).hexdigest()
    if derived!="6ed054d4785554f90fa2ce75dc048301036370c646b180845f9346d367f5d206":raise ValueError("Derived restore digest mismatch")
    print("DERIVED_RESTORE_SHA256",derived)
    dest.mkdir()
    for name in ("supervisor.py","site.json"):
        shutil.copyfile(source/name,dest/name)
    (dest/"restore.py").write_bytes(text.encode())
if __name__=="__main__":
    prepare(Path(sys.argv[1]),Path(sys.argv[2]))

