"""Real public encodings, disposable hosts only. Windows unit run replaces SSH and trust paths."""
from base64 import b64encode, urlsafe_b64encode
from datetime import datetime, timezone, timedelta
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser, hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID
from render_portal_idp_config import render_auth_config
from node_offline_renewal import canonical, digest

def samples():
    now = datetime.now(timezone.utc)
    gen = ed25519.Ed25519PrivateKey.generate
    signer = gen()
    gw = ec.generate_private_key(ec.SECP256R1())
    uid = lambda: str(uuid4())
    pem = lambda k: k.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
    pin = lambda k: digest(k.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))
    cn = lambda name: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    def cert(k, ca):
        return (x509.CertificateBuilder().issuer_name(cn("trial")).subject_name(cn("trial"))
                .public_key(k.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now)
                .not_valid_after(now + timedelta(days=1)).add_extension(x509.BasicConstraints(ca, None), True)
                .sign(signer, None))
    def csr(name, k):
        return x509.CertificateSigningRequestBuilder().subject_name(cn(name)).sign(
            k, hashes.SHA256() if k is gw else None).public_bytes(ser.Encoding.PEM)
    plan, tenant, epoch = uid(), uid(), uid()
    rows = []
    for role in ("root", "issuer", "CP"):
        key = gen()
        req = dict(purpose="saintvision/bootstrap-reservation/v1", tenant=tenant, epoch=epoch, planId=plan,
                   planSha256="a"*64, operation=plan if role != "CP" else uid(), slot=role, number=1,
                   previous=digest(canonical(rows)), spki=pin(key), nonce="b"*64,
                   expires=now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
        rows.append(dict(request=req, ack=b64encode(signer.sign(b"saintvision/bootstrap-witness\0"+canonical(req))).decode(),
                         result=b64encode(cert(key,role!="CP").public_bytes(ser.Encoding.DER)).decode()))
    doc = canonical(dict(purpose="saintvision/approval-mode/v1",tenant=tenant,previousVersion=1,
                         operatorPersonId=uid(),operatorSubject=uid(),operatorClientId="sv-portal",measurementId=uid(),
                         measurementResultSha256="a"*64,receiptSpki="b"*64,decisionSha256="c"*64,
                         reason="test",expires=now.isoformat()))
    n = rsa.generate_private_key(public_exponent=65537,key_size=2048).public_key().public_numbers().n
    jwk = dict(kty="RSA",kid="trial",use="sig",alg="RS256",n=urlsafe_b64encode(n.to_bytes(256,"big")).rstrip(b"=").decode(),e="AQAB")
    screen = render_auth_config("cutover","https://login.example.org/realms/trial","https://127.0.0.1:18443/callback",[jwk])
    cp = csr("control-plane",gen())
    return {
        "gateway/request.csr":csr("host.test",gw),"gateway/ca.pem":cert(gw,True).public_bytes(ser.Encoding.PEM),
        "gateway/fullchain.pem":cert(gw,False).public_bytes(ser.Encoding.PEM),
        "stop-key/operator.pub":pem(gen()),"mode-key/operator.pub":pem(gen()),"product-key/product.pub":pem(gen()),
        "csr-temporary/CP.csr":cp,"csr-full/CP.csr":cp,
        **{f"csr-full/node{i}.csr":csr("node"+str(i),gen()) for i in (1,3,4,5)},
        "transfer-key/transfer.pub":pem(signer),"transfer-key/transfer.spki-sha256":pin(signer).encode(),
        "history-issued/history.json":canonical(dict(history=rows)),
        "mode-enable/enable.json":doc,"mode-enable/enable.sig":b64encode(signer.sign(b"saintvision/approval-mode/v1\0"+doc)),
        "screen/auth-config.js":screen.encode()}

def refused(fn,*args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected rejection")

def contract():
    import sv_round as client
    from contextlib import redirect_stdout
    from io import StringIO
    source = Path("access/sv-round").read_text("utf8")
    gateway = Path("access/sv-relay-gate").read_text("utf8")
    pc = Path("pc5/sv_round.py").read_text("utf8")
    assert source[source.index("def signature64"):source.index("def loads")] == pc[pc.index("def signature64"):pc.index("def loads")]
    v = {}
    exec(source[source.index("PLAN = {"):source.index("PAPERS = {")],v)
    assert v["FLOW"] == client.FLOW
    import re
    permitted = set(re.findall(r'"(node[1-4]:sv-round handover-(?:send|store) [^"]+)"',gateway))
    assert permitted == {f"{slot}:sv-round handover-{mode} {name} {f}" for name,files in client.FLOW.items()
                         for f,(maker,readers) in files.items() for mode,slots in [("send",[maker]),("store",readers)]
                         for slot in slots if slot != "node5"}
    data = samples()
    assert set(data)=={n+"/"+f for n,files in client.PUBLIC_FLOW.items() for f in files}
    private = ed25519.Ed25519PrivateKey.generate().private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption())
    for path,raw in data.items():
        name,f=path.split("/")
        assert client.carried(name,f,raw)==raw
        for bad in (private,raw+b"\nextra",b"",b"x"*65537):
            refused(client.carried,name,f,bad)
        refused(client.carried,name,"other.pub",raw)
    for path in ("history-issued/history.json","mode-enable/enable.json"):
        refused(client.carried,*path.split("/"),canonical(dict(json.loads(data[path]),password="x")))
    hist = json.loads(data["history-issued/history.json"])
    hist["history"][-1]["request"]["extra"]="x"
    refused(client.carried,"history-issued","history.json",canonical(hist))
    js=data["screen/auth-config.js"]
    for bad in (js+b"alert(1)",js.replace(b'"kid":',b'"password": "x", "kid":'),js.replace(b'"kid":',b'"d": "x", "kid":')):
        refused(client.carried,"screen","auth-config.js",bad)
    refused(client.transfer_pair,data["transfer-key/transfer.pub"],b"0"*64)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        client.TRUST=root
        client.config=lambda **k: {}
        client.read=Path.read_bytes
        client.relay.protected=lambda p:p
        def append(path,raw):
            with path.open("xb") as stream: stream.write(raw)
        client.append=append
        hosts={s:{} for s in client.LINUX}
        for path,raw in data.items():
            name,f=path.split("/")
            maker,readers=client.FLOW[name][f]
            if maker=="node5":
                p=root/"handover"/path
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(raw)
            else: hosts[maker][path]=raw
        stores=[]
        def transport(cfg,slot,action,*args,data=None):
            if action=="handover-list":
                sets={}
                for path,raw in hosts[slot].items():
                    name,f=path.split("/")
                    sets.setdefault(name,{})[f]=digest(raw)
                return dict(slot=slot,sets=sets)
            path="/".join(args)
            maker,readers=client.FLOW[args[0]][args[1]]
            if action=="handover-send":
                assert slot==maker
                return dict(files={args[1]:b64encode(hosts[slot][path]).decode()})
            assert action=="handover-store" and slot in readers and path not in hosts[slot]
            raw=client.b64decode(data["files"][args[1]],validate=True)
            hosts[slot][path]=raw
            stores.append((slot,path))
            if len(stores)==2: raise InterruptedError
            return dict(sha256=digest(raw))
        client.call=transport
        with redirect_stdout(StringIO()):
            try: client.carry()
            except InterruptedError: pass
            else: raise AssertionError("interruption missed")
            client.carry()
            before=stores.copy()
            client.carry()
            assert before==stores and len(stores)==len(set(stores))
            for path,raw in data.items():
                name,f=path.split("/")
                for slot in client.FLOW[name][f][1]:
                    assert ((root/"handover"/path).read_bytes() if slot=="node5" else hosts[slot][path])==raw
            hosts["node2"]["gateway/request.csr"]=b"old"
            refused(client.carry)
            assert hosts["node2"]["gateway/request.csr"]==b"old" and stores==before
        print("PASS",sys.platform,len(data),"paths, partial delivery, resume, duplicate, mismatch, private, unknown, malformed, gate")
if __name__=="__main__":
    contract()

def before_gather(at,pc5,check):
    import placement_trial as placement
    raw=placement.request(at)
    root=placement.gw
    code,out=pc5("carry")
    check("PUBLIC before gather",code==0 and "CARRIED 1 " in out and
          at("node2",f"sha256sum {root}/request.csr").split()[0]==digest(raw),out)
    return raw


def hosts_trial(at,pc5,stage5,read5,check,request,windows=None):
    """Native PC5 (or Linux stand-in) and four actual relay accounts."""
    base="/etc/saintvision/handover"
    data=samples()
    def stage(slot,path,raw):
        if slot=="node5":
            stage5(path,raw)
        else:
            out=at(slot,f"umask 077; mkdir -p {base}/{path.split('/')[0]}; echo {b64encode(raw).decode()} | base64 -d > {base}/{path}")
            assert not out,out
    def expect(n):
        code,out=pc5("carry")
        check(f"PUBLIC carry {n}",code==0 and f"CARRIED {n} " in out,out)
    data["gateway/request.csr"]=request
    expect(0)
    import placement_trial as placement
    placement.certs(at,data)
    if windows: windows(data,False)
    stage("node3","gateway/ca.pem",samples()["gateway/ca.pem"])
    code,out=pc5("carry")
    check("PUBLIC mismatch",bool(code) and "gateway/ca.pem" in out and "CARRIED" not in out,out)
    at("node3",f"rm {base}/gateway/ca.pem")
    stage("node3","csr-full/CP.csr",b"-----BEGIN PRIVATE KEY-----")
    code,out=pc5("carry")
    check("PUBLIC private",bool(code) and "public file required" in out and not at("node3",f"test ! -e {base}/gateway/ca.pem || echo copied"),out)
    at("node3",f"rm {base}/csr-full/CP.csr")
    sys.path.insert(0,"pc5")
    import sv_round
    total=0
    for path,raw in data.items():
        name,f=path.split("/")
        maker,readers=sv_round.PUBLIC_FLOW[name][f]
        if name=="product-key":
            placement.product(at,raw)
        elif name!="gateway" and not (windows and name in ("stop-key","mode-key")):
            stage(maker,path,raw)
        total+=len(readers)
    expect(total-1)
    expect(0)
    for path,raw in data.items():
        name,f=path.split("/")
        for slot in sv_round.PUBLIC_FLOW[name][f][1]:
            actual=read5(path) if slot=="node5" else at(slot,f"sha256sum {base}/{path}").split()[0]
            check(f"PUBLIC {slot} {path}",actual==digest(raw),actual)
    placement.consumers(at,data,check)
    if windows: windows(data,True)
    for slot,word in (("node1","handover-send gateway request.csr"),("node2","handover-store csr-full node2.csr"),
                      ("node2","handover-store gateway other.csr"),("node3","handover-store mode-key operator.pk8")):
        result=at(slot,f"SSH_ORIGINAL_COMMAND='sv-round {word}' /usr/local/bin/sv-relay-gate {slot} </dev/null 2>&1; echo $?")
        check("PUBLIC gate "+word,result.strip().splitlines()==["refused","64"],result)
