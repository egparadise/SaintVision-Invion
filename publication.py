"""PC4 staging contract. Test-only, not a replacement for the issue command."""
import ctypes
import fcntl
from uuid import uuid4
from wait_contract import (check_history, os, json, secure, snapshot, utc, unique, require, release,
                           stamp, digest, document, timedelta, Ed25519PublicKey, ser)
from node_first_release_signing import review


def match(request, expected, scope, raw, signature, pem, pin):
    """The PC5 side uses the independently confirmed request and pinned public key."""
    grant, signed, _ = review(request, expected)
    release.validate_scope(scope)
    require(grant["purpose"] == release.PURPOSE and signed == raw, "wrong signed body")
    release.check_terms(grant, scope)
    key = ser.load_pem_public_key(pem)
    require(isinstance(key, Ed25519PublicKey) and digest(key.public_bytes(
        ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo)) == pin, "wrong operator")
    key.verify(signature,release.PURPOSE.encode("ascii")+b"\0"+raw)
    return grant["nonce"]


def sync_dir(folder):
    fd=os.open(folder,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DurabilityUnknown(RuntimeError):
    """Publication is visible. Never reissue automatically."""


def publish(base, scope, pem, pin, issue, *, history):
    release.validate_scope(scope)
    top=secure(base/"s14-files"/scope["batch"])
    exchange=secure(base/"first-release-exchange")
    visible=top/"permits"
    visible.mkdir(mode=0o700,exist_ok=True)
    secure(visible)
    def unused():
        for folder in visible.iterdir():
            secure(folder)
            other=document(snapshot(folder/"permit.json")[0], b"")
            require(other["node"]!=scope["node"] or stamp(other["expires"])<=utc(), "live candidate")
    with (top/".issue.lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        unused()
        past=set(exchange.iterdir())
        pending=top/(".staging-"+str(uuid4()))
        pending.mkdir(mode=0o700)
        out=pending/"permits"
        out.mkdir(mode=0o700)
        require(out.stat().st_dev==visible.stat().st_dev,"different volume")
        started=utc()
        check_history(history)
        status,stdout,report=issue(out)
        require(type(status) is int and status==0, "not completed")
        paths=json.loads(stdout,object_pairs_hook=unique)
        fresh=set(exchange.iterdir())-past
        require(len(fresh)==1, "expected one new exchange")
        folder=fresh.pop()
        request=snapshot(folder/"request.json")[0]
        expected=report["requestSHA256"]
        grant,_,_=review(request,expected)
        nonce=grant["nonce"]
        require(folder.name==nonce and report==dict(request=str(folder/"request.json"),
                requestSHA256=expected,expires=grant["expires"]), "request report")
        require(stamp(grant["verifiedAt"])>=started-timedelta(seconds=5), "earlier request")
        src=out/nonce
        dst=visible/nonce
        require(set(out.iterdir())=={src} and secure(src).stat().st_mode & 0o777 == 0o700, "output directory")
        require(paths==dict(permit=str(src/"permit.json"),signature=str(src/"permit.sig"))
                and sorted(p.name for p in src.iterdir())==["permit.json","permit.sig"], "output paths")
        a,b=snapshot(src/"permit.json"),snapshot(src/"permit.sig")
        match(request,expected,scope,a[0],b[0],pem,pin)
        copy=pending/"verified"
        for name in ("permit.json","permit.sig"):
            with (src/name).open("rb") as f:
                os.fsync(f.fileno())
        for directory in (src,out,pending,visible,top,top.parent,base):
            sync_dir(directory)
        copy.mkdir(mode=0o700)
        for filename,item in (("permit.json",a),("permit.sig",b)):
            destination=copy/filename
            with os.fdopen(os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as f:
                f.write(item[0])
                f.flush()
                os.fsync(f.fileno())
            require(snapshot(destination)[0]==item[0],"copy changed")
        sync_dir(copy)
        sync_dir(pending)
        unused()
        require(snapshot(src/"permit.json")==a and snapshot(src/"permit.sig")==b and
                snapshot(folder/"request.json")[0]==request, "changed")
        release.check_terms(grant,scope)
        move=ctypes.CDLL(None,use_errno=True).renameat2
        if move(-100,os.fsencode(copy),-100,os.fsencode(dst),1)!=0:
            raise OSError(ctypes.get_errno(),"publication refused")
        try:
            sync_dir(visible)
            sync_dir(pending)
        except OSError as exc:
            raise DurabilityUnknown("issued, publication persistence unknown") from exc
        return dst
