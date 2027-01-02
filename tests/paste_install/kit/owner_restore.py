"""Recovery staging. No signing key unlocks or direct installation over SSH."""
import base64
import os
import time
from pathlib import Path
from node_transition_approval import require,HEX,digest
from node_issuance_authority import parse,append
from node_overlap_recovery import canonical
from node_overlap_authorization import uuid_text
import owner_vault as vault
import owner_catalog as catalog


def directory(t):
    p=t.secure(t.TRUST/"issuance"/"rescue")
    require(p.is_dir() and (os.name=="nt" or p.stat().st_mode & 0o777==0o700),"private rescue folder required")
    return p


def bulk(t,p,expected):
    require(HEX.fullmatch(expected),"wrong digest")
    s=t.secure(p).lstat()
    require(p.is_file() and s.st_nlink==1 and 0<s.st_size<=catalog.CAP,"unexpected archive")
    data=p.read_bytes()
    require(digest(data)==expected,"wrong recovery file")
    return data


def outgoing(t,sink,raw):
    t.send(sink,str(len(raw)).encode())
    for i in range(0,len(raw),32768):
        t.send(sink,raw[i:i+32768])


def incoming(t,source,expected,size=None):
    length=t.receive(source)
    n=int(length)
    require(0<n<=catalog.CAP and length==str(n).encode() and (size is None or size==n),"wrong archive size")
    parts=[]
    for i in range(0,n,32768):
        part=t.receive(source)
        require(len(part)==min(n-i,32768),"short frame")
        parts.append(part)
    raw=b"".join(parts)
    require(digest(raw)==expected,"wrong archive hash")
    return raw


def release(t,name,sink):
    require(HEX.fullmatch(name),"bad export name")
    p=directory(t)
    # PC3 root must explicitly publish a short-lived, checked export first.
    permit=parse(t.read(p/(name+".release")))
    require(permit["hash"]==name and 0<permit["expires"]-time.time()<=300,"no fresh local export")
    data=bulk(t,p/(name+".ledger"),name)
    doc,_=catalog.decode(data,permit["role"])
    # Same exchange lock as local closure and freeze. An older permit is not a current head.
    import owner_recovery as ledger
    state=t.secure(Path(t.read(t.TRUST/"layout-state").decode("utf8").strip()))
    token=ledger.active(t,state)
    raw=t.read(t.paths("import",token)[0])
    folder=ledger.latest(t,raw,doc["sequence"],doc["tip"])
    require(folder==t.TRUST/"issuance/recovery"/doc["tenant"] and
            not os.path.lexists(folder/"key-change.stop"),"recovery disabled")
    ledger.compare_local(t,folder,state)
    import json
    stem=str(doc["sequence"])
    journal=json.loads(t.read(state/"leaf-rotation-batch.json"))
    require(raw==t.read(folder/(stem+".request")) and journal["phase"]=="finalized"
            and journal["batchId"]==parse(t.read(folder/(stem+".closed")))["batch"],"older publication")
    require(0<permit["expires"]-time.time()<=300,"release expired")
    outgoing(t,sink,data)


def allow(t,name,size,box,boxsize):
    require(HEX.fullmatch(name) and HEX.fullmatch(box) and 0<int(size)<=catalog.CAP and
            0<int(boxsize)<=65536,"check approved size and digest")
    p=directory(t)
    nonce=os.urandom(32).hex()
    home=p/nonce
    home.mkdir(mode=0o700)
    request=canonical(dict(nonce=nonce,expires=int(time.time())+300,ledger=name,size=int(size),
                           box=box,boxSize=int(boxsize)))
    append(p/(nonce+".allow"),request)
    print("One receive only",nonce)


def take(t,nonce,source,sink):
    require(HEX.fullmatch(nonce),"wrong receive ID")
    folder=directory(t)
    permit=folder/(nonce+".allow")
    raw=t.read(permit)
    req=parse(raw)
    home=t.secure(folder/nonce)
    require(req["nonce"]==nonce and 0<req["expires"]-time.time()<=300 and not any(home.iterdir())
            and permit.stat().st_mode & 0o077==0 and home.stat().st_mode & 0o777==0o700,"not approved")
    import signal
    signal.alarm(max(1,req["expires"]-int(time.time())))
    append(folder/(nonce+".used"),digest(raw).encode())
    left=incoming(t,source,req["ledger"],req["size"])
    right=incoming(t,source,req["box"],req["boxSize"])
    doc,_=catalog.decode(left,"pc2")
    require(doc["box"]==req["box"],"different envelope")
    vault.validate(right,"pc2",doc["tenant"])
    require(t.read(permit)==raw and 0<req["expires"]-time.time()<=300,"expired or changed permit")
    append(home/"sealed.box",right)
    append(home/"public.ledger",left)
    require(time.time()<req["expires"],"receive timeout")
    append(home/"complete",digest(left+right).encode())
    signal.alarm(0)
    t.send(sink,digest(left+right).encode())


def fetch(t,name,role):
    require(HEX.fullmatch(name) and role in ("pc2","pc5"),"wrong recovery request")
    with t.connection("node3") as (src,dst):
        t.send(dst,canonical(dict(mode="release",token=name)))
        raw=incoming(t,src,name)
    doc,_=catalog.decode(raw,role)
    box=vault.retrieve(t,role,doc["box"])
    vault.validate(box,role,doc["tenant"])
    home=directory(t)/name
    home.mkdir()
    t.secure(home)
    append(home/"sealed.box",box)
    append(home/"public.ledger",raw)
    append(home/"complete",digest(raw+box).encode())
    print("Ledger",name,len(raw),"box",doc["box"],len(box))


def forward(t,name,nonce):
    require(HEX.fullmatch(name) and HEX.fullmatch(nonce),"wrong recovery request")
    home=t.secure(directory(t)/name)
    raw=bulk(t,home/"public.ledger",name)
    doc,_=catalog.decode(raw,"pc2")
    box=bulk(t,home/"sealed.box",doc["box"])
    vault.validate(box,"pc2",doc["tenant"])
    require(t.read(home/"complete")==digest(raw+box).encode(),"unfinished fetch")
    with t.connection("node2") as (src,dst):
        t.send(dst,canonical(dict(mode="take",token=nonce)))
        outgoing(t,dst,raw)
        outgoing(t,dst,box)
        require(t.receive(src)==digest(raw+box).encode(),"receive not confirmed")
    print("Staged",name)


def recover(t,role,nonce,name,seq,tip):
    require(HEX.fullmatch(nonce) and HEX.fullmatch(name) and HEX.fullmatch(tip),"wrong local pins")
    home=t.secure(directory(t)/nonce)
    raw=bulk(t,home/"public.ledger",name)
    doc,files=catalog.decode(raw,role)
    box=bulk(t,home/"sealed.box",doc["box"])
    require(doc["sequence"]==int(seq) and doc["tip"]==tip and t.read(home/"complete")==digest(raw+box).encode(),
            "unconfirmed or stale copy")
    targets=vault.inputs(t,role)
    for path in [*targets.values(),*(t.TRUST/k for k in files)]:
        t.secure(path.parent)
        require(not os.path.lexists(path),"restore onto empty prepared paths only")
    if role=="pc5":
        from node_bootstrap_windows import secure
        for n in ("operator","enable"):
            secure(targets[n].parent,owner_only=True)
    keys=vault.unpack(box,role,doc["tenant"],vault.prompt(False))
    require(set(keys)==set(targets),"wrong key roster")
    for n,content in files.items():
        append(t.TRUST/n,content)
        require(t.read(t.TRUST/n)==content,"readback mismatch")
    for n,path in targets.items():
        append(path,keys[n])
        require(t.secure(path).read_bytes()==keys[n],"sealed key readback differs")
        if n in ("operator","enable"):
            secure(path,owner_only=True)
    print("Recovery files restored. Keep signing disabled until pins and ledger are independently checked.")
