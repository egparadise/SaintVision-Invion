( start || exit
FROM='<PC1_INPUTS_OK 절대 경로>/images'
PIN='<별도 승인된 PC1 approval.json SHA-256>'
/usr/bin/python3 -ISB - "$FROM" "$PIN" <<'PY'
import sys,os,stat,hashlib,tempfile,shutil,re
from pathlib import Path
src=Path(sys.argv[1])
top=Path("/root/sv-images")
def need(ok,n):
    if not ok: raise SystemExit("STOP "+str(n))
need(os.geteuid()==0 and src.is_absolute() and src.resolve(strict=True)==src and re.fullmatch("[a-f0-9]{64}",sys.argv[2]),"input")
s=top.lstat()
need(s.st_mode==stat.S_IFDIR|0o700 and not s.st_uid,top)
need({p.name for p in top.iterdir()} <= {"receive_images.py","node-image.tar","approval.json"} and (top/"receive_images.py").is_file(),"NB-313 first")
def verify(p,h):
    s=p.lstat()
    need(s.st_mode==stat.S_IFREG|0o600 and s.st_nlink==1 and not s.st_uid,p)
    with p.open("rb") as f: need(hashlib.file_digest(f,"sha256").hexdigest()==h,p)
pins={"approval.json":sys.argv[2],"node-image.tar":"519abae540669fec059a707c9c8777c157b38ee14f60ea33806451bc0f43c0f9"}
os.umask(0o077)
with tempfile.TemporaryDirectory(dir=top.parent) as t:
    for n,h in pins.items():
        dst=top/n
        if os.path.lexists(dst):
            verify(dst,h)
            continue
        with os.fdopen(os.open(src/n,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f,(Path(t)/n).open("xb") as out:
            s=os.fstat(f.fileno())
            need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_mode & 0o777==0o600,n)
            shutil.copyfileobj(f,out,1048576)
            out.flush()
            os.fsync(out.fileno())
        verify(Path(t)/n,h)
    for n,h in pins.items():
        q=Path(t)/n
        if q.exists():
            import ctypes
            need(ctypes.CDLL(None).renameat2(-100,os.fsencode(q),-100,os.fsencode(top/n),1)==0,n)
            os.fsync(os.open(top,os.O_DIRECTORY|os.O_RDONLY))
            os.fsync(os.open(t,os.O_DIRECTORY|os.O_RDONLY))
        verify(top/n,h)
    os.fsync(os.open(top,os.O_DIRECTORY|os.O_RDONLY))
print("PC1_IMAGES_READY")
PY
)