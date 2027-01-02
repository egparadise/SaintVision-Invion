(
set -eu
[ "$(id -u)" != 0 ] && [ -z "${SSH_CONNECTION-}" ] || exit 2
read -rp 'PC5 LIST_SHA: ' pin
/usr/bin/python3 -ISB - "$pin" <<'PY'
import sys,hashlib,json,re,os,stat
from pathlib import Path
pin=sys.argv[1]
def need(ok,n):
    if not ok: raise SystemExit("STOP "+str(n))
need(re.fullmatch("[0-9a-f]{64}",pin),"LIST_SHA")
top=Path.home()/("sv-in-"+pin)
def check(p,kind):
    s=p.lstat()
    need(s.st_uid==os.getuid() and s.st_mode==kind and (p.is_dir() or s.st_nlink==1),p)
check(top,stat.S_IFDIR|0o700)
check(top/"LIST",stat.S_IFREG|0o600)
raw=(top/"LIST").read_bytes()
need(hashlib.sha256(raw).hexdigest()==pin,"LIST")
names={"LIST"}
for name,size,h in json.loads(raw):
    need(name not in names and all(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.+-]*",s) for s in name.split("/")),name)
    p=top/name
    for d in p.relative_to(top).parents:
        check(top/d,stat.S_IFDIR|0o700)
        if d!=Path("."): names.add(d.as_posix())
    names.add(name)
    check(p,stat.S_IFREG|0o600)
    with p.open("rb") as f:
        need(p.stat().st_size==size and hashlib.file_digest(f,"sha256").hexdigest()==h,name)
need({p.relative_to(top).as_posix() for p in top.rglob("*")}==names,"extra")
print("PC1_INPUTS_OK",top,len(json.loads(raw)))
PY
)