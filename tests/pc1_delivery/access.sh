(
set -eu
[ "$(id -u)" != 0 ] && [ -z "${SSH_CONNECTION-}" ] || exit 2
read -rp 'first LIST_SHA: ' x
read -rp 'keys LIST_SHA: ' y
/usr/bin/python3 -ISB - "$x" "$y" <<'PY'
import hashlib,sys,os,json,re,stat,tempfile,ctypes
from pathlib import Path
def need(ok,n):
    if not ok: raise SystemExit("STOP "+str(n))
def take(p):
    s=p.lstat()
    need(s.st_uid==os.getuid() and s.st_mode==stat.S_IFREG|0o600 and s.st_nlink==1 and s.st_size<=4194304,p.name)
    return p.read_bytes()
os.umask(0o077)
dest=Path.home()/"sv-access"
out={}
for mode,pin in enumerate(sys.argv[1:]):
    need(re.fullmatch("[0-9a-f]{64}",pin),"pin")
    top=Path.home()/("sv-in-"+pin)
    need(top.resolve(strict=True)==top,top)
    raw=take(top/"LIST")
    need(hashlib.sha256(raw).hexdigest()==pin,"LIST")
    for name,size,h in json.loads(raw):
        if not mode and not name.startswith("sv-access/"): continue
        n=Path(name).name
        need(n not in out and name==("" if mode else "sv-access/")+n and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9.-]*",n),name)
        p=top/name
        need(p.resolve(strict=True)==p,name)
        data=take(p)
        need(len(data)==size and hashlib.sha256(data).hexdigest()==h,name)
        out[n]=data
    if not mode:
        need(len(out)==19 and hashlib.sha256(out["SHA256SUMS"]).hexdigest()=="8b3b7967d5a888a973f27869f3804fdeaa6e4490dddf5180fa38fbf166fe5ea7","access")
        for row in out["SHA256SUMS"].decode().splitlines():
            digest,n=row.split("  ")
            need(hashlib.sha256(out[n]).hexdigest()==digest,n)
        common=set(out)
public={"agent-old.pub","agent-read.pub","relay.pub","bootstrap.pub","bootstrap.spki-sha256"}
need(set(out)-common in (public,public|{"owner.pub"}),"public")
if not os.path.lexists(dest):
    with tempfile.TemporaryDirectory(dir=dest.parent) as d:
        tmp=Path(d)/"new"
        tmp.mkdir()
        for name,data in out.items():
            with (tmp/name).open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        os.fsync(os.open(tmp,os.O_RDONLY|os.O_DIRECTORY))
        need(ctypes.CDLL(None).renameat2(-100,os.fsencode(tmp),-100,os.fsencode(dest),1)==0,dest)
        os.fsync(os.open(dest.parent,os.O_RDONLY|os.O_DIRECTORY))
need(dest.lstat().st_mode==stat.S_IFDIR|0o700 and dest.stat().st_uid==os.getuid() and {p.name for p in dest.iterdir()}==set(out),dest)
for name,data in out.items(): need(take(dest/name)==data,name)
print("PC1_ACCESS_READY")
PY
)