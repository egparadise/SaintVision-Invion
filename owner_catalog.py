"""Rebuild public records using only PC3 closure, plan and authenticated issuance evidence."""
import base64
from datetime import timedelta
from pathlib import Path
import json
import re
import secrets

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from node_transition_approval import HEX,digest,require,unique
from node_overlap_recovery import canonical
from node_overlap_authorization import uuid_text
from node_bootstrap_issuance import pin
from node_issuance_authority import parse
import owner_recovery as ledger

CAP=16*1024*1024


def fixed(t,tenant,role,plan_sha):
    require(role in ("pc2","pc5") and HEX.fullmatch(plan_sha),"wrong recovery scope")
    plan,closure_hash=t.boot.verify_closure(t.TRUST,tenant)
    root=t.TRUST/"issuance"
    folder=root/"bootstrap"/tenant
    closure=t.read(folder/"closure.json")
    require(digest(closure)==closure_hash,"changed closure")
    body=parse(closure)["body"]
    hist=body["history"]
    data={}
    prefix="issuance/bootstrap/"+tenant+"/"
    for name in t.boot.BASE:
        data[prefix+name]=t.read(folder/name)
    for i,step in enumerate([*hist,body]):
        at=prefix+str(i)
        data[at+".ack"]=step["ack"].encode()
        if role=="pc2":
            data[at+".request"]=canonical(step["request"])
            if i<len(hist):
                data[at+".used"]=canonical(dict(request=step["request"],ack=step["ack"]))
                data[at+".result"]=canonical(dict(result=step["result"]))
        else:
            data[at+".packet"]=canonical(dict(request=step["request"],history=hist[:i]))
    if role=="pc2":
        data[prefix+"closure.json"]=closure
        for slot in ["CP",*(f"node{i}" for i in range(1,6))]:
            data["issuance/spent/"+plan_sha+"-"+slot]=canonical(dict(planSha256=plan_sha,slot=slot))
    for name in ("bootstrap","transfer","product"):
        key=t.read(root/(name+".pub"))
        mark=t.read(root/(name+".spki-sha256"))
        public=serialization.load_pem_public_key(key)
        require(pin(public)==mark.decode().strip() and key==public.public_bytes(
                serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo),"bad public pin")
        data["issuance/"+name+".pub"]=key
        data["issuance/"+name+".spki-sha256"]=mark
    if role=="pc5":
        for name,stem in (("operator","writer-operator/"),("approval-mode/owner","approval-mode/writer-operator/")):
            key=t.read(t.TRUST/(name+".pub"))
            mark=t.read(t.TRUST/(name+".spki-sha256"))
            public=serialization.load_pem_public_key(key)
            require(pin(public)==mark.decode().strip() and key==public.public_bytes(
                    serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo),"bad operator pin")
            data[stem+"operator.pub"]=key
            data[stem+"operator.spki-sha256"]=mark
    return data,plan


def collect(t,raw,seq,expected,role,plan_sha):
    folder=ledger.latest(t,raw,seq,expected)
    origin=parse(t.read(folder/"origin.json"))
    tenant=origin["tenant"]
    data,plan=fixed(t,tenant,role,plan_sha)
    require(t.read(t.TRUST/"issuance"/"founding-plan"/tenant).decode("ascii").strip()==plan_sha,"wrong signed founding plan pin")
    require(plan["epoch"]==origin["epoch"],"epoch differs")
    ca=t.read(t.TRUST/"issuance/renewal-ca.pem")
    prefix="issuance/regular/"+tenant+"/"
    data[prefix+"ca.pem"]=ca
    for number in range(1,seq+1):
        req,proof,response=[t.read(folder/(str(number)+"."+ext)) for ext in ("request","approval","response")]
        at=x509.load_pem_x509_certificate(parse(response)["leaves"]["CP"].encode()).not_valid_before_utc+timedelta(minutes=5)
        b,issuer,current=t.regular.validate(req,ca,at)
        require(b["tenant"]==tenant and b["epoch"]==origin["epoch"],"wrong issuance scope")
        t.regular.verify_approval(t.TRUST,b,req,proof,current,issuer)
        t.regular.check_result(req,response,ca,at)
        files=ledger.records(req,proof,response,issuer)[0 if role=="pc2" else 1]
        ready=parse(t.read(folder/(str(number)+".ready")))
        require(ready["ledger"][role]==ledger.image(files),"ledger image differs")
        for name,value in files.items():
            require(prefix+name not in data,"duplicate use")
            data[prefix+name]=value
    return canonical(dict(export=secrets.token_hex(32),role=role,tenant=tenant,epoch=plan["epoch"],sequence=seq,tip=expected,
                          box=origin[role],plan=plan_sha,files={k:base64.b64encode(v).decode() for k,v in data.items()}))


def decode(raw,role):
    require(0<len(raw)<=CAP and role in ("pc2","pc5"),"invalid archive")
    body=json.loads(raw,object_pairs_hook=unique)
    require(canonical(body)==raw and set(body)=={"export","role","tenant","epoch","sequence","tip","box","plan","files"}
            and body["role"]==role and type(body["sequence"]) is int and body["sequence"]>0
            and all(HEX.fullmatch(body[k]) for k in ("tip","box","plan","export")),"wrong archive structure")
    tenant=body["tenant"]
    uuid_text(tenant)
    uuid_text(body["epoch"])
    patterns=[r"issuance/(bootstrap|product|transfer)\.(pub|spki-sha256)",
              "issuance/bootstrap/"+tenant+r"/(installation\.(json|sig|sha256)|bootstrap\.spki-sha256|closure\.json|[0-5]\.(request|result|used|ack|packet))",
              "issuance/regular/"+tenant+r"/(ca\.pem|serial-[a-f0-9]{64}-[a-f0-9]{39}|(confirm|issue)-[a-f0-9-]{36}(\.result|\.ack|\.done)?)"]
    patterns+=([r"issuance/spent/"+body["plan"]+"-(CP|node[1-5])"] if role=="pc2" else
               [r"(approval-mode/)?writer-operator/operator\.(pub|spki-sha256)"])
    data={}
    for n,v in body["files"].items():
        require(any(re.fullmatch(p,n) for p in patterns),"unknown archive path")
        blob=base64.b64decode(v,validate=True)
        require(0<len(blob)<=65536 and all(x not in blob.upper() for x in
                (b"PRIVATE KEY",b"AGE-SECRET",b"PASSWORD",b"PASSPHRASE")),"non-public material")
        data[n]=blob
    require(len(data)>=12,"incomplete archive")
    return body,data
