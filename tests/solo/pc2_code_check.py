"""Compare PC2 code only. No contents, credentials, or per-file hashes are printed."""
import hashlib, json, os, pwd, stat, subprocess, sys, time
from pathlib import Path

def need(ok, msg):
    if not ok:
        raise SystemExit("STOP: "+msg)

started=time.monotonic()
expected, operator=sys.argv[1:]
need(os.getuid()==0 and sys.version_info[:3]==(3,14,4), "wrong console or interpreter")
user=pwd.getpwnam(operator)
home=Path(user.pw_dir)
need(home.is_absolute() and home==home.resolve(strict=True) and user.pw_shell=="/bin/bash","operator profile")
h=hashlib.sha256()
seen=set()
def add(*row):
    h.update(json.dumps(row,ensure_ascii=True,separators=(",",":")).encode()+b"\n")
def record(p, optional=False):
    if p in seen: return
    seen.add(p)
    if optional and not os.path.lexists(p):
        add(str(p),"absent")
        return
    st=p.lstat()
    add(str(p),st.st_uid,st.st_gid,st.st_mode)
    if stat.S_ISLNK(st.st_mode):
        add(os.readlink(p))
        target=p.resolve(strict=True)
        need(any(target.is_relative_to(x) for x in ("/usr/lib","/usr/bin","/usr/share","/usr/local/lib",
             "/usr/libexec","/etc/python3.14","/etc/alternatives","/opt/saintvision/venv")),
             "link outside code directories")
        record(target)
    elif stat.S_ISDIR(st.st_mode):
        for child in sorted(p.iterdir()): record(child)
    elif stat.S_ISREG(st.st_mode):
        with p.open("rb") as f: add(hashlib.file_digest(f,"sha256").hexdigest())
    else:
        raise SystemExit("STOP: unexpected file type")
app=Path("/opt/saintvision")
for item in ("repo/tools","repo/contracts/proposed/fleet5-node-ca-founding",
             "repo/contracts/proposed/fleet5-node-ca-r3","repo/deploy/lan","tools","deploy/lan",
             "venv"):
    record(app/item)
for item in ("issuance_transfer.py","issuance-transfer-node2","owner_custody.py","normal","current/tools","current/contracts/proposed/fleet5-node-ca-founding",
             "current/contracts/proposed/fleet5-node-ca-r3","current/deploy/lan"):
    record(app/item,True)
for item in ("/usr/bin/python3","/usr/bin/bash","/usr/bin/sudo","/usr/bin/env",
             "/usr/lib/python3.14","/usr/lib/python3/dist-packages","/etc/profile",
             "/etc/bash.bashrc","/etc/profile.d","/etc/sudoers","/etc/sudoers.d"):
    record(Path(item))
for item in ("/usr/local/lib/python3.14","/usr/libexec/sudo","/usr/lib/sudo","/etc/sudo.conf",
             "/etc/ld.so.preload","/etc/ld.so.conf.d","/etc/ld.so.conf"):
    record(Path(item),True)
for folder in (Path("/root"),home):
    for item in (".bash_profile",".bash_login",".profile",".bashrc",".bash_logout"):
        record(folder/item,True)
actual=h.hexdigest()
if expected=="inventory":
    print("INVENTORY_ONLY",actual)
    sys.exit(0)
need(expected==actual,"external inventory mismatch")
env=dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin",LC_ALL="C")
def check(*cmd):
    subprocess.run(cmd,check=True,env=env,stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
check("/usr/bin/python3","-IB","-c","import cryptography,sys; sys.exit(cryptography.__version__!='46.0.5')")
check(str(app/"venv/bin/python"),"-IB","-c","import cryptography,sys; sys.exit(cryptography.__version__!='50.0.1')")
print("PC2_FILES_MATCH",round(time.monotonic()-started,2),"seconds")
