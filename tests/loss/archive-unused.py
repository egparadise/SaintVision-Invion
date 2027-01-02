"""Archive only the enumerated, pre-publication S3 states. No replacement or deletion."""
import ctypes
import os
from pathlib import Path
import secrets
import stat
import sys

def need(ok):
    if not ok:
        raise ValueError("not eligible")

def archive(repo, role, folder, attestation):
    need(attestation=="S3-UNUSED-NO-PLAN-NO-PUBLICATION")
    sys.path.insert(0,str(Path(repo)/"tools"))
    windows = os.name=="nt"
    if windows:
        from node_bootstrap_windows import TRUST as base, secure
        def check(p):
            secure(p,owner_only=True)
    else:
        from node_transition_approval import secure
        need(os.geteuid()==0)
        base = Path("/etc/saintvision")
        def check(p):
            secure(p)
            need(stat.S_IMODE(p.stat().st_mode)==(0o700 if p.is_dir() else 0o600))
    p = Path(folder)
    need(p.is_absolute() and p.resolve(strict=True)==p and p.is_dir())
    check(p)
    def absent(f):
        try:
            f.lstat()
        except FileNotFoundError:
            return
        raise ValueError("later step exists")
    for name in ("plan.json","installation.json","founding-public/plan.json","founding-public/installation.json",
                 "founding-plan","founding-installation","node-transition-approval/plan.json"):
        absent(base/name)
    entries = {x.name for x in p.iterdir()}
    public = set()
    if role in ("writer","enable") and windows:
        need(p==(base if role=="writer" else base/"approval-mode")/"writer-operator")
        need(entries=={"operator.pk8"})
        if role=="enable":
            check(p.parent)
        absent(base/"founding-node")
    elif role in ("product","gateway") and not windows:
        need(p==(Path("/root/s3-product") if role=="product" else base/"gateway-s3"))
        need(entries==({"product.pem"} if role=="product" else {"key.pem"}))
        if role=="product":
            check(p.parent)
            absent(base/"node-transition-approval/issuance/product.pub")
        absent(base/"founding-node")
    elif role=="server" and not windows:
        need(p==base/"founding-server")
        need(entries in ({"control-key.pem","public"},{"control-key.pem","signer-key.pem","public"}))
        absent(base/"founding-node")
        absent(base/"founding-public/CP.json")
    else:
        need(role in (("node5",) if windows else ("node1","node2","node3","node4")))
        need(p==base/"founding-node" and entries=={"node-key.pem","public"})
        public={role+".argv.json"}
        if role=="node3":
            public.update(["CP.json","CP.csr","signer.pub"])
        for key in {"node2":["root","issuer"],"node5":["bootstrap","transfer"]}.get(role,[]):
            public.update([key+".pub",key+".spki-sha256"])
        absent(base/"founding-public"/(role+".csr"))
        if not windows:
            absent(Path("/srv/saintvision-node")/role/"worker/fixed-host.json")
    def file(f):
        check(f)
        s=f.lstat()
        need(stat.S_ISREG(s.st_mode) and s.st_nlink==1)
    for name in entries-{"public"}:
        file(p/name)
    if "public" in entries:
        q=p/"public"
        check(q)
        need({f.name for f in q.iterdir()}==public)
        for f in q.iterdir():
            file(f)
    dest=p.with_name(p.name+".unused-"+secrets.token_hex(8))
    if windows:
        os.rename(p,dest)
    else:
        fd=os.open(p.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            need(ctypes.CDLL(None).renameat2(fd,os.fsencode(p.name),fd,os.fsencode(dest.name),1)==0)
            os.fsync(fd)
        finally:
            os.close(fd)
    check(dest)
    absent(p)
    print("UNUSED_ARCHIVED",role,dest)

if __name__=="__main__":
    try:
        archive(*sys.argv[1:])
    except Exception:
        sys.exit("STOP: check original and unused folders before any retry")
