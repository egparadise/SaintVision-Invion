"""PC4 staging contract. Test-only, not a replacement for the issue command."""
import ctypes
import fcntl
from uuid import uuid4
from wait_contract import (check_history, os, json, secure, snapshot, utc, unique, require, release,
                           stamp, digest, document, timedelta, Ed25519PublicKey, ser)
from node_first_release_signing import review


from pc5_match import match


def sync_dir(folder):
    fd=os.open(folder,os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DurabilityUnknown(RuntimeError):
    """Publication is visible. Never reissue automatically."""


TIMEOUT_TEXT = "No operator signature arrived before the permit deadline. Nothing was issued; run issue again."


class ExpiredUnsigned(ValueError):
    """The operator must initiate the next attempt separately."""


def archive_timeout(pending,exchange,past,scope,started,report,confirm):
    # Only reached after the child returns the product's specific unsigned timeout.
    from node_first_release_signing import parse, REQUEST
    from uuid import UUID
    def expired():
        fresh=set(exchange.iterdir())-past
        require(len(fresh)==1, "unknown timeout request")
        folder=fresh.pop()
        require(set(folder.iterdir())=={folder/"request.json"} and not any((pending/"permits").iterdir()),
                "possible signature")
        data=snapshot(folder/"request.json")[0]
        doc=parse(data,REQUEST,{"grant","replyKey"})
        grant=document(doc["grant"].encode("ascii"),b"")
        nonce=grant["nonce"]
        require(str(UUID(nonce))==nonce and UUID(nonce).version==4 and folder.name==nonce and
                report==dict(request=str(folder/"request.json"),requestSHA256=digest(data),expires=grant["expires"]),
                "timeout report")
        require(grant["purpose"]==release.PURPOSE and set(grant)==release.FIELDS and
                all(grant[k]==v for k,v in scope.items()), "timeout scope")
        begin,end=stamp(grant["verifiedAt"]),stamp(grant["expires"])
        require(started-timedelta(seconds=5)<=begin<end<=utc() and end-begin<=release.MAX_AGE,
                "timeout not expired")
        return nonce,digest(data)
    nonce,sha=expired()
    require(confirm is not None and confirm(scope["node"],sha,nonce)=="UNSIGNED UNEXECUTED "+nonce,
            "manual check required")
    require(expired()==(nonce,sha),"timeout changed")
    dest=pending.parent/(".expired-"+nonce)
    move=ctypes.CDLL(None,use_errno=True).renameat2
    if move(-100,os.fsencode(pending),-100,os.fsencode(dest),1)!=0:
        raise OSError(ctypes.get_errno(),"archive refused")
    sync_dir(dest.parent)
    raise ExpiredUnsigned("expired attempt retained")


def publish(base, scope, pem, pin, issue, *, history, confirm=None):
    release.validate_scope(scope)
    top=secure(base/"s14-files"/scope["batch"])
    exchange=secure(base/"first-release-exchange")
    visible=top/"permits"
    visible.mkdir(mode=0o700,exist_ok=True)
    secure(visible)
    def unused():
        for retained in top.glob(".retained-*"):
            nonce=retained.name[len(".retained-"):]
            folder=secure(retained/"permits"/nonce)
            other=document(snapshot(folder/"permit.json")[0],b"")
            require(other["nonce"]==nonce and other["batch"]==scope["batch"] and
                    len(snapshot(folder/"permit.sig")[0])==64, "retention incomplete")
            require(other["node"]!=scope["node"], "previous issue retained")
        for folder in visible.iterdir():
            secure(folder)
            other=document(snapshot(folder/"permit.json")[0], b"")
            if other["node"]==scope["node"]:
                require(stamp(other["expires"])<=utc(), "live candidate")
                raise ValueError("previous issue visible")
    with (top/".issue.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("issue busy") from None
        require(not any(top.glob(".staging-*")), "unfinished staging")
        check_history(history)
        count=0
        for archived in top.glob(".expired-*"):
            req=exchange/archived.name[len(".expired-"):]/"request.json"
            data=document(snapshot(req)[0],b"")
            if json.loads(data["grant"],object_pairs_hook=unique)["node"]==scope["node"]:
                count+=1
        require(count<=len(history),"incomplete history")
        unused()
        past=set(exchange.iterdir())
        pending=top/(".staging-"+str(uuid4()))
        pending.mkdir(mode=0o700)
        out=pending/"permits"
        out.mkdir(mode=0o700)
        require(out.stat().st_dev==visible.stat().st_dev,"different volume")
        started=utc()
        check_history(history)
        sync_dir(top)
        status,stdout,report=issue(out)
        if type(status) is int and status==1 and stdout=="" and set(report)=={"request","stderr"} and report["stderr"]==TIMEOUT_TEXT:
            archive_timeout(pending,exchange,past,scope,started,report["request"],confirm)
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
            if move(-100,os.fsencode(pending),-100,os.fsencode(top/(".retained-"+nonce)),1)!=0:
                raise OSError(ctypes.get_errno(),"retention status unknown")
            sync_dir(top)
        except OSError as exc:
            raise DurabilityUnknown("issued, publication persistence unknown") from exc
        return dst
