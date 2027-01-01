"""Owner-only double envelope. No selectable source path and no clear key export."""
import base64
import getpass
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from node_transition_approval import HEX, digest, require
from node_issuance_authority import parse, append
from node_overlap_authorization import uuid_text
from node_overlap_recovery import canonical


def b64(value):
    return base64.b64encode(value).decode("ascii")


def prompt(twice):
    require(sys.stdin.isatty() and sys.stderr.isatty(),"use a local terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error",getpass.GetPassWarning)
        pw = getpass.getpass("Separate recovery passphrase: ").encode()
        require(len(pw)>=24 and (not twice or pw==getpass.getpass("Repeat recovery passphrase: ").encode()),
                "minimum 24 bytes or mismatch")
        return pw


def inputs(t,role):
    if role=="pc2":
        base = Path("/var/lib/saintvision-issuance")
        return {s:base/s/"encrypted.key" for s in ("root","issuer")}
    require(role=="pc5","wrong owner")
    return dict(bootstrap=t.TRUST/"bootstrap/encrypted.key",transfer=t.TRUST/"transfer/encrypted.key",
                operator=t.TRUST/"writer-operator/operator.pk8",enable=t.TRUST/"approval-mode/writer-operator/operator.pk8")


def locked(data):
    require(re.fullmatch(rb"-----BEGIN ENCRYPTED PRIVATE KEY-----\n[A-Za-z0-9+/=\n]+\n-----END ENCRYPTED PRIVATE KEY-----\n",data)
            and len(data)<4096,"encrypted PKCS8 only")
    return data


def codec(password,salt):
    return AESGCM(Scrypt(salt=salt,length=32,n=2**17,r=8,p=1).derive(password))


def header(role,tenant):
    uuid_text(tenant)
    require(role in ("pc2","pc5"),"wrong box role")
    return dict(format="sv-recovery-1",role=role,tenant=tenant)


def validate(raw,role,tenant):
    box=parse(raw)
    blob=base64.b64decode(box["blob"],validate=True)
    require(box==dict(header(role,tenant),blob=b64(blob)) and len(blob)==16428
            and b"PRIVATE KEY" not in blob.upper() and b"AGE-SECRET" not in blob.upper(),
            "not a sealed recovery copy")
    return blob


def pack(role,tenant,files,password):
    plain=canonical({k:b64(locked(v)) for k,v in files.items()})
    require(len(plain)<=16384,"unexpected key size")
    salt=os.urandom(16)
    nonce=os.urandom(12)
    h=header(role,tenant)
    blob=salt+nonce+codec(password,salt).encrypt(nonce,plain.ljust(16384),canonical(h))
    return canonical(dict(h,blob=b64(blob)))


def unpack(raw,role,tenant,password):
    data=validate(raw,role,tenant)
    plain=codec(password,data[:16]).decrypt(data[16:28],data[28:],canonical(header(role,tenant)))
    return {k:locked(base64.b64decode(v,validate=True)) for k,v in parse(plain.rstrip(b" ")).items()}


def seal(t,role,tenant):
    files={}
    for k,p in inputs(t,role).items():
        if os.name=="nt":
            from node_bootstrap_windows import secure
            secure(p,owner_only=(k in ("operator","enable")))
        else:
            require(t.secure(p).stat().st_mode & 0o077==0,"key permissions")
        require(p.stat().st_nlink==1 and p.stat().st_size<4096,"key shape")
        files[k]=locked(p.read_bytes())
    pw=prompt(True)
    raw=pack(role,tenant,files,pw)
    require(unpack(raw,role,tenant,pw)==files,"readback mismatch")
    name=digest(raw)
    append(t.TRUST/"issuance"/"sealed"/(name+".box"),raw)
    print("Sealed",role,name)


def load_box(t,role,name):
    require(HEX.fullmatch(name),"recovery digest required")
    raw=t.read(t.TRUST/"issuance"/"sealed"/(name+".box"))
    require(digest(raw)==name,"wrong sealed file")
    validate(raw,role,parse(raw)["tenant"])
    return raw


def store(t,role,name):
    require(HEX.fullmatch(name),"independently confirmed box digest required")
    if role=="pc2":
        with t.connection("node2") as (src,dst):
            t.send(dst,canonical(dict(mode="sealed",token=name)))
            raw=t.receive(src)
    else:
        raw=load_box(t,role,name)
    tenant=parse(raw)["tenant"]
    validate(raw,role,tenant)
    require(digest(raw)==name,"wrong sealed copy")
    print(role,tenant,name,flush=True)
    require(input("Compare with the owner screen and enter STORE: ")=="STORE","cancelled")
    cmd=owner_connection(t,role)
    remote=owner_program(role,name,"store")
    out=subprocess.run([*cmd,remote],input=raw,capture_output=True,timeout=180,check=True)
    require(out.stdout==f"{name}  {role}-{name}.box\n".encode(),"remote hash mismatch")
    print("Stored",role,name)



def owner_connection(t,role):
    from renewal_relay import ssh
    sites=parse(t.read(t.TRUST/"recovery-owners.json"))
    require(set(sites)=={"node1","node4"} and sites["node1"]["host"]!=sites["node4"]["host"]
            and sites["node1"]["alias"]!=sites["node4"]["alias"],"fixed storage hosts required")
    site=sites["node4" if role=="pc2" else "node1"]
    require(site["identity"]==str(Path.home()/"SvSsh"/"owner") and not site["user"].startswith("sv-"),
            "only the existing owner connection")
    cmd=ssh(site)[:-3]
    cmd[cmd.index("-oBatchMode=yes")]="-oBatchMode=no"
    cmd[-1:-1]=["-oPasswordAuthentication=no","-oKbdInteractiveAuthentication=no","-oPreferredAuthentications=publickey"]
    return cmd

def retrieve(t,role,name):
    require(HEX.fullmatch(name) and role in ("pc2","pc5"),"bad recovery selection")
    cmd=owner_connection(t,role)
    remote=owner_program(role,name,"read")
    out=subprocess.run([*cmd,remote],stdin=subprocess.DEVNULL,capture_output=True,timeout=180,check=True)
    require(digest(out.stdout)==name,"wrong stored envelope")
    return out.stdout

def owner_program(role,name,action):
    import shlex
    require(role in ("pc2","pc5") and HEX.fullmatch(name) and action in ("store","read"),"bad selection")
    # Executed by the ordinary account using the installed system Python.
    script = """import os,sys,stat,hashlib
from pathlib import Path
folder=Path.home()/"sv-recovery"
d=os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
s=os.fstat(d)
if s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)!=0o700: raise ValueError()
name=sys.argv[1]
write=sys.argv[2]=="store"
if write:
    data=sys.stdin.buffer.read(65537)
    if not 0<len(data)<=65536 or hashlib.sha256(data).hexdigest()!=name[4:-4]:raise ValueError()
    with os.fdopen(os.open(name,os.O_EXCL|os.O_WRONLY|os.O_CREAT|os.O_NOFOLLOW,0o600,dir_fd=d),"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.fsync(d)
with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=d),"rb") as f:
    s=os.fstat(f.fileno())
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=os.getuid() or stat.S_IMODE(s.st_mode)!=0o600:raise ValueError()
    data=f.read(65537)
h=hashlib.sha256(data).hexdigest()
if not 0<len(data)<=65536 or h!=name[4:-4]:raise ValueError()
if write:print(h+"  "+name)
else:sys.stdout.buffer.write(data)
"""
    return "/usr/bin/python3 -I -c "+shlex.quote(script)+" "+role+"-"+name+".box "+action
