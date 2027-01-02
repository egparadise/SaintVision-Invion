"""Only synthetic keys. Never starts an installation."""
from wait_contract import *
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
import subprocess, tempfile, threading
from uuid import uuid4

os.umask(0o077)
def put(path, raw):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(raw)

def trial(boot,slot,case):
    base=Path(tempfile.mkdtemp(dir="/root"))
    put(base/"sv-approval/slot",slot.encode())
    trust=base/"node-transition-approval"
    key=Ed25519PrivateKey.generate()
    put(trust/"operator.pub",key.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo))
    pin=digest(key.public_key().public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo))
    put(trust/"operator.spki-sha256",pin.encode()+b"\n")
    scope=dict(node="nod_"+"1"*26,tenant=str(uuid4()),epoch=str(uuid4()))
    if boot:
        scope.update(container="2"*64)
        target=dict(scope,layout="3"*64,host="4"*64,policy="5"*64,certificate="6"*64,previous=None)
        original=release.canonical(target)+b"\n"
        home=base/"boot-relay"/slot
        fixed=home/("request-"+digest(original)+".json")
    else:
        scope.update(batch="a"*64,generation=1,operation=str(uuid4()))
        original=release.canonical({"nodeId":scope["node"]})
        home=base/"s14-files"/scope["batch"]/"finalize"
        fixed=home/"commit-receipt.json"
    put(fixed,original)
    if case=="old_request":
        os.utime(fixed,(time.time()-901,)*2)
    reference=digest(original)
    now=utc()
    end=now+timedelta(seconds=-1 if case=="expired" else (290 if case=="prior" else 300))
    if case=="target":
        scope_update=dict(node="nod_"+"2"*26)
    else:
        scope_update={}
    if boot:
        grant=dict(purpose=BOOT,target={**target,**scope_update},observed=(now-timedelta(seconds=11)).isoformat(),expires=end.isoformat())
    else:
        grant=dict(scope,purpose=release.PURPOSE,verifiedAt=now.isoformat(),expires=end.isoformat(),nonce=str(uuid4()),
                   inventory="1"*64,checkpoint="2"*64,controlCommit=reference,restoreEvidence=None)
        grant.update(scope_update)
    raw=release.canonical(grant)+(b"\n" if boot else b"")
    name=("grant-"+digest(raw) if boot else "permit")
    doc,sig=home/(name+".json"),home/(name+".sig")
    signature=key.sign(grant["purpose"].encode()+b"\0"+raw)
    if case=="existing": put(doc,raw)
    if case=="old_signature": put(sig,signature)
    if case=="bad_input" and boot: put(home/("request-"+"9"*64+".json"),original)
    if case=="missing": fixed.unlink()
    calls=[]
    def confirm(s,prompt,sha,expiry):
        assert sha==digest(raw) and s==slot and expiry==end
        if case=="replace": put(doc,raw+b" ")
        if case=="rekey": put(trust/"operator.spki-sha256",b"8"*64)
        if case=="changed": put(fixed,b"changed")
        if case=="late": gate.mono-=1000
        return "GO "+("node5" if case=="deny" else slot)
    def deliver(action,script):
        calls.append(action)
        assert action==("10c" if boot else "142c")
        assert (digest(raw) if boot else scope["batch"]) in script
        subprocess.run(["bash","-n"],input=script,text=True,check=True)
        if case=="unknown": raise TimeoutError("unknown outcome")
        return "stub"
    try:
        gate=Wait(base,slot,scope,pin,reference if case!="bad_input" else "9"*64,boot=boot)
        if case=="existing" or case=="old_signature": raise AssertionError("armed with old data")
        assert gate.sample() is None
        put(doc,raw)
        if case=="multiple": put(home/("grant-"+"f"*64+".json"),raw)
        assert gate.sample() is None
        if case=="mutated": put(doc,raw+b" ")
        if case=="linked": os.link(doc,home/"alias")
        if case=="ok":
            def publish():
                put(home/"pending",signature)
                (home/"pending").rename(sig)
            timer=threading.Timer(.05,publish)
            timer.start()
        else: put(sig,b"x"*64 if case=="bad_sig" else signature)
        assert gate.once(confirm,deliver)=="stub"
    except TimeoutError:
        assert case=="unknown" and len(calls)==1
        try: gate.once(confirm,deliver)
        except ValueError: pass
        else: raise AssertionError("unknown outcome retried")
        assert len(calls)==1
    except (ValueError,InvalidSignature) as exc:
        reasons={"existing":"existing grant" if boot else "existing permit",
                 "old_signature":"orphan signature" if boot else "existing permit",
                 "missing":"file missing","expired":"expired","bad_sig":"","target":"wrong grant" if boot else "finalization release binding differs",
                 "replace":"replacement","changed":"original changed","bad_input":"original digest",
                 "mutated":"replacement","linked":"unsafe file","rekey":"pin","late":"clock","deny":"no owner confirmation",
                 "multiple":"ambiguous","old_request":"request expired","prior":"wrong grant"}
        assert str(exc)==reasons[case],(case,exc)
        assert case not in ("ok","unknown") and not calls
    else:
        assert case=="ok" and len(calls)==1
        timer.join()
        try: gate.once(confirm,deliver)
        except ValueError: pass
        else: raise AssertionError("second call")
    print("PASS",slot,boot,case,flush=True)

for boot in (True,False):
    for number in range(1,5): trial(boot,"node"+str(number),"ok")
    for case in ("missing","unknown","existing","old_signature","expired","bad_sig","target","replace","changed","bad_input","mutated","linked","rekey","late","deny"):
        trial(boot,"node3",case)
trial(True,"node3","multiple")
trial(True,"node3","old_request")
trial(True,"node3","prior")
print("WAIT CONTRACT PASS 41")

import publication as publisher
from publication import publish, match
from cryptography.hazmat.primitives.asymmetric import rsa
from node_first_release_signing import REQUEST
reply=rsa.generate_private_key(public_exponent=65537,key_size=3072).public_key().public_bytes(
    ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo).decode()


def publication(case):
    base=Path(tempfile.mkdtemp(dir="/root"))
    scope=dict(node="nod_"+"1"*26,tenant=str(uuid4()),epoch=str(uuid4()),batch="a"*64,
               generation=1,operation=str(uuid4()))
    exchange=base/"first-release-exchange"
    exchange.mkdir()
    visible=base/"s14-files"/scope["batch"]/"permits"
    visible.mkdir(parents=True)
    key=Ed25519PrivateKey.generate()
    pem=key.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)
    pin=digest(key.public_key().public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo))
    now=utc()
    grant=dict(scope,purpose=release.PURPOSE,verifiedAt=now.isoformat(),expires=(now+timedelta(
        seconds=-1 if case=="expired" else 290)).isoformat(),nonce=str(uuid4()),inventory="1"*64,
        checkpoint="2"*64,controlCommit="3"*64,restoreEvidence=None)
    raw=release.canonical(grant)
    nonce=grant["nonce"]
    request=release.canonical(dict(purpose=REQUEST,grant=raw.decode(),replyKey=reply))
    folder=exchange/nonce
    if case in ("manual","no_confirm","too_early","has_response"):
        def unsigned(out):
            ident=str(uuid4())
            when=utc()-timedelta(seconds=2)
            terms=dict(grant,nonce=ident,verifiedAt=when.isoformat(),
                       expires=(when+timedelta(seconds=60 if case=="too_early" else 1)).isoformat())
            msg=release.canonical(dict(purpose=REQUEST,grant=release.canonical(terms).decode(),replyKey=reply))
            path=exchange/ident/"request.json"
            put(path,msg)
            if case=="has_response": put(path.with_name("response.json"),b"pending")
            return 1,"",dict(stderr=publisher.TIMEOUT_TEXT,request=dict(request=str(path),
                requestSHA256=digest(msg),expires=terms["expires"]))
        confirmed=lambda node,sha,ident:"UNSIGNED UNEXECUTED "+ident
        try: publish(base,scope,pem,pin,unsigned,history=(),confirm=None if case=="no_confirm" else confirmed)
        except ValueError as ex:
            assert str(ex)=={"manual":"expired attempt retained","no_confirm":"manual check required",
                             "too_early":"timeout not expired","has_response":"possible signature"}[case]
        else: raise AssertionError("timeout returned normally")
        def forbidden(out): raise AssertionError("unexpected issue")
        try: publish(base,scope,pem,pin,forbidden,history=())
        except ValueError as ex:
            assert str(ex)==("incomplete history" if case=="manual" else "unfinished staging")
        else: raise AssertionError("unconfirmed retry")
        if case!="manual":
            print("PUBLICATION",case,"OK")
            return
    if case=="reuse": put(folder/"request.json",request)
    if case=="other": put(visible/"prior"/"permit.json",raw)
    if case=="collision":
        put(visible/nonce/"permit.json",release.canonical(dict(grant,node="nod_"+"2"*26)))
    if case in ("retained","old_visible"):
        old=release.canonical(dict(grant,verifiedAt=(now-timedelta(seconds=305)).isoformat(),
                                   expires=(now-timedelta(seconds=5)).isoformat()))
        where=visible if case=="old_visible" else visible.parent/(".retained-"+nonce)/"permits"
        put(where/nonce/"permit.json",old)
        put(where/nonce/"permit.sig",key.sign(release.PURPOSE.encode()+b"\0"+old))
    prior={p:p.read_bytes() for p in visible.rglob("*") if p.is_file()}
    def issue(out):
        assert case not in ("other","fourth","unclear","retained","old_visible")
        if case=="parallel":
            publish(base,scope,pem,pin,issue,history=())
        if case=="arrived":
            put(visible/"other"/"permit.json",raw)
            prior[visible/"other"/"permit.json"]=raw
        dest=out/nonce
        put(folder/"request.json",request)
        data=release.canonical(dict(grant,nonce=str(uuid4()))) if case=="different" else raw
        sig=key.sign(release.PURPOSE.encode()+b"\0"+data)
        put(dest/"permit.json",data)
        put(dest/"permit.sig",b"x"*64 if case=="bad_sig" else sig)
        if case=="interrupted": raise InterruptedError()
        paths=dict(permit=str(dest/"permit.json"),signature=str(dest/"permit.sig"))
        if case=="path": paths["signature"]=str(out/"permit.sig")
        return (1 if case=="failed" else 0),json.dumps(paths),dict(request=str(folder/"request.json"),
            requestSHA256=digest(request),expires=grant["expires"])
    original_sync=publisher.sync_dir
    def fault(path):
        if path==visible and ((visible/nonce).exists()==(case=="after_sync")):
            raise OSError("simulated sync failure")
        original_sync(path)
    if case in ("before_sync","after_sync"):
        publisher.sync_dir=fault
    try:
        history={"manual":("unsigned-unexecuted",),"fourth":("unsigned-unexecuted",)*3,"unclear":("unknown",)}.get(case,())
        dst=publish(base,scope,pem,pin,issue,history=history)
    except publisher.DurabilityUnknown:
        assert case=="after_sync"
        pair=[(visible/nonce/k).read_bytes() for k in ("permit.json","permit.sig")]
        assert match(request,digest(request),scope,*pair,pem,pin)==nonce
        originals=list(visible.parent.glob(".staging-*/permits/"+nonce))
        assert len(originals)==1 and pair==[(originals[0]/k).read_bytes() for k in ("permit.json","permit.sig")]
        assert all(not os.path.samefile(originals[0]/k,visible/nonce/k) for k in ("permit.json","permit.sig"))
    except (ValueError,OSError,InvalidSignature) as exc:
        reasons={"retained":"previous issue retained","old_visible":"previous issue visible","before_sync":"simulated sync failure","failed":"not completed","interrupted":"",
                 "reuse":"expected one new exchange","different":"wrong signed body","path":"output paths",
                 "other":"live candidate","arrived":"live candidate","collision":"publication refused",
                 "bad_sig":"","expired":"invalid release time","parallel":"issue busy",
                 "fourth":"stop and report","unclear":"stop and report"}
        assert (exc.strerror if case=="collision" else str(exc))==reasons[case],(case,exc)
        if case in ("interrupted","failed","before_sync"):
            def unexpected(out):
                raise AssertionError("issue called twice")
            try: publish(base,scope,pem,pin,unexpected,history=())
            except ValueError as replay: assert str(replay)=="unfinished staging"
            else: raise AssertionError("interrupted request replayed")
        assert case not in ("ok","after_sync")
        assert {p:p.read_bytes() for p in visible.rglob("*") if p.is_file()}==prior
    else:
        assert case in ("ok","manual") and dst==visible/nonce
        pair=[(dst/name).read_bytes() for name in ("permit.json","permit.sig")]
        assert match(request,digest(request),scope,*pair,pem,pin)==nonce
        try: match(request,"0"*64,scope,*pair,pem,pin)
        except ValueError: pass
        else: raise AssertionError("PC5 accepted mismatched request")
    finally:
        publisher.sync_dir=original_sync
    print("PUBLICATION",case,"OK")


for case in ("ok","retained","old_visible","manual","no_confirm","too_early","has_response","parallel","arrived","before_sync","after_sync","fourth","unclear","failed","interrupted","reuse","different","path","other","collision","bad_sig","expired"):
    publication(case)
for controller,prefix,suffix in [(True,"received","json"),(True,"grant","json"),(False,"request","json"),
                                 (False,"grant","json"),(False,"grant","sig")]:
    base=Path(tempfile.mkdtemp(dir="/root"))
    for i in range(32):
        before_request(base,"node1",controller=controller,history=("unsigned-unexecuted",)*2)
        put(base/"boot-relay/node1"/f"{prefix}-{i:064x}.{suffix}",b"x")
    try: before_request(base,"node1",controller=controller,history=())
    except ValueError as exc: assert str(exc)=="boot file limit"
    else: raise AssertionError("capacity")
for history in [("unsigned-unexecuted",)*3,("unknown",),("signed",),("executed",)]:
    try: before_request(base,"node2",controller=True,history=history)
    except ValueError as exc: assert str(exc)=="stop and report"
    else: raise AssertionError("attempts")
print("PASS publication=22 capacity=5 attempts=4")
