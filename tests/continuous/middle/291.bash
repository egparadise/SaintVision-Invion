( start || exit
umask 077
[ "$(id -u)" = 0 ]
[ "$APPROVED_SHA" = 825de23c349467ee959921bf426ded0194bdb7a8 ]
tooldir "$REPO"
OUT='<NB-199b OUT>'
AUTH='<NB-199b의 64자>'
files "$OUT/public/auth-config.js"
"$PYTHON_BIN" -IB - "$OUT/public/auth-config.js" "$AUTH" <<'PY'
from pathlib import Path
from hashlib import sha256
import os, sys, stat
def need(ok, why):
    if not ok: raise SystemExit("중단: "+why)
def folder(p,create=False):
    if create: p.mkdir(mode=0o700,exist_ok=True)
    st=p.lstat()
    need(p.is_absolute() and p.resolve()==p and st.st_uid==0 and st.st_mode==0o40700,"폴더 권한 또는 경로")
    return p
def read(p):
    st=p.lstat()
    need(st.st_uid==0 and st.st_nlink==1 and st.st_mode==0o100600,"파일 권한 또는 형식")
    return p.read_bytes()
def publish(p,write):
    import ctypes,tempfile
    if not os.path.lexists(p):
        with tempfile.TemporaryDirectory(dir=p.parent,prefix=".s6-") as td:
            q=Path(td)/p.name
            write(q)
            read(q)
            with q.open("rb") as f: os.fsync(f.fileno())
            move=ctypes.CDLL(None,use_errno=True).renameat2
            if move(-100,os.fsencode(q),-100,os.fsencode(p),1):
                raise SystemExit("중단: 새 이름으로만 게시합니다")
    fd=os.open(p.parent,os.O_DIRECTORY|os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
def put(p,b):
    publish(p,lambda q:q.write_bytes(b))
    need(read(p)==b,"기존 파일과 다름")
def pin(b): return sha256(b).hexdigest()
home=folder(Path("/etc/saintvision/handover"))
src=Path(sys.argv[1])
need(src.resolve()==src and src.is_file(),"원본 경로")
folder(src.parent.parent)
data=read(src)
need(data and pin(data)==sys.argv[2],"NB-199b와 다름")
put(folder(home/"screen",True)/"auth-config.js",data)
print("AUTH_SEND_READY",pin(data))
PY
)
