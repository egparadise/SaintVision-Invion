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
    end=now+timedelta(seconds=-1 if case=="expired" else 290)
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
    except (ValueError,InvalidSignature):
        assert case!="ok" and not calls
    else:
        assert case=="ok" and len(calls)==1
        timer.join()
        try: gate.once(confirm,deliver)
        except ValueError: pass
        else: raise AssertionError("second call")
    print("PASS",slot,boot,case,flush=True)

for boot in (True,False):
    for number in range(1,5): trial(boot,"node"+str(number),"ok")
    for case in ("existing","old_signature","expired","bad_sig","target","replace","changed","bad_input","mutated","linked","rekey","late","deny"):
        trial(boot,"node3",case)
trial(True,"node3","multiple")
trial(True,"node3","old_request")
print("WAIT CONTRACT PASS 36")
