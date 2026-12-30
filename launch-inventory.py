"""Compare a reviewed autostart inventory to the currently installed host configuration."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

def read(*args):
    return subprocess.check_output(args,timeout=12,text=True).strip()

def inventory(c):
    hashes={}
    for name in c["reviewed_roots"]:
        root=Path(name)
        if not root.is_absolute() or not root.exists():raise ValueError()
        for p in ([root] if not root.is_dir() else sorted(root.rglob("*"))):
            if p.is_symlink():value="link:"+str(p.readlink())
            elif p.is_file():value="file:"+hashlib.sha256(p.read_bytes()).hexdigest()
            elif p.is_dir():continue
            else:raise ValueError()
            hashes[str(p)]=value
    if not hashes or read("docker","info","-f","{{.Swarm.LocalNodeState}}")!="inactive":raise ValueError()
    raw=read("systemctl","list-units","--all","--no-legend","--plain",c["old_timer_glob"])
    if raw.strip():raise ValueError()
    return hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(",",":")).encode()).hexdigest()

if __name__=="__main__":
    try:
        c=json.loads(Path(sys.argv[1]).read_text())
        digest=inventory(c)
        if len(sys.argv)==3 and sys.argv[2]=="--measure":print(digest)
        else:
            if digest!=c["approved_digest"]:raise ValueError()
            print(json.dumps({"transaction":c["transaction"],"fenced":True}))
    except Exception:sys.exit("AUTOSTART_INVENTORY_UNVERIFIED")

