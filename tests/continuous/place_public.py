"""Install reviewed public issuance material. No key generation, replacement or cleanup."""
from pathlib import Path
import hashlib, os, re, stat, sys

def check(ok, why):
    if not ok:
        raise ValueError(why)

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def checked(path, directory=False, shared=False):
    secure(path)
    st=path.lstat()
    check(stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=1048576, "type or size")
    if os.name=="posix":
        check(st.st_uid==0 and st.st_gid==0 and stat.S_IMODE(st.st_mode) in ((0o700,) if directory else (0o444,0o600) if shared else (0o600,)), "ownership or mode")
    return path

def read(path, shared=False):
    data=checked(path,shared=shared).read_bytes()
    check(b"PRIVATE KEY" not in data, "not a public input")
    return data

def bundle(src,names,pins,shared=False):
    if not shared: checked(src,True)
    check(len(names)==len(pins) and all(re.fullmatch("[0-9a-f]{64}",v) for v in pins),"pin count or format")
    data={n:read(src/n,shared) for n in names}
    check([sha(data[n]) for n in names]==pins,"maker hashes")
    return data

def folder(path):
    if not os.path.lexists(path):
        secure(path.parent)
        if os.name=="nt":path.mkdir()
        else:
            path.mkdir(mode=0o700)
            sync(path.parent)
    return checked(path,True)

def sync(path):
    if os.name=="posix":
        fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)

def commit(temp,path):
    if os.name=="nt":
        os.rename(temp,path)
    else:
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.renameat2(-100,os.fsencode(temp),-100,os.fsencode(path),1)!=0:
            raise OSError(ctypes.get_errno(),"no replacement")

def stage_file(work,path,v):
    import tempfile
    fd,name=tempfile.mkstemp(prefix="public-",dir=work)
    temp=Path(name)
    try:
        with os.fdopen(fd,"wb") as f:
            if os.name=="nt":secure(temp)
            f.write(v)
            f.flush()
            os.fsync(f.fileno())
        check(read(temp)==v,"staged bytes")
        sync(work)
        commit(temp,path)
        sync(path.parent)
        sync(work)
    finally:
        if os.path.lexists(temp):print("PUBLIC_STAGE_RETAINED",temp.name,file=sys.stderr)

def install(dest,items):
    checked(dest,True)
    for n,v in items.items():
        check(Path(n).name==n and n not in (".","..") and b"PRIVATE KEY" not in v,"public names")
        if os.path.lexists(dest/n):check(read(dest/n)==v,"existing content differs")
    work=folder(ROOT/"placement-work")
    check(work.stat().st_dev==dest.stat().st_dev,"same volume")
    if any(work.iterdir()):print("PUBLIC_STAGE_RETAINED",file=sys.stderr)
    for n,v in items.items():
        path=dest/n
        if not os.path.lexists(path):stage_file(work,path,v)
        check(read(path)==v,"installed bytes")
    sync(work)
    sync(dest)

def keys(kind,pins):
    role="bootstrap" if kind=="bootstrap" else "transfer"
    src={"bootstrap":ROOT/"sv-approval/issuance","transfer2":HAND/"transfer-key","transfer3":ROOT/"founding-public"}[kind]
    names=[role+".pub",role+".spki-sha256"]
    data=bundle(src,names,pins,kind=="bootstrap")
    key=ser.load_pem_public_key(data[names[0]])
    fingerprint=boot.pin(key)
    check(key.public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)==data[names[0]]
          and data[names[1]] in (fingerprint.encode(),(fingerprint+"\n").encode()),"public key encoding")
    for other in ("product","bootstrap","transfer"):
        if role!=other and (other=="product" or os.path.lexists(I/(other+".pub"))):
            check(auth.public_key(I,other+".pub",other+".spki-sha256")[1]!=fingerprint,"duplicate role")
    install(I,data)
    check(auth.public_key(I,*names)[1]==fingerprint,"role binding")
    print("PUBLIC_ISSUANCE_READY",role,fingerprint)

def book(tenant,pins):
    uuid_text(tenant)
    names=["installation.json","installation.sha256","installation.sig"]
    data=bundle(HAND/"installation",names,pins)
    raw,review,signature=data.values()
    grant=auth.parse(raw)
    check(grant["tenant"]==tenant and review==sha(raw).encode() and set(grant)==boot.FIELDS and
          grant["purpose"]==boot.DOMAIN[:-1].decode(),"installation scope")
    owner=auth.verify(T,"bootstrap",signature.decode("ascii"),boot.DOMAIN+raw)
    check(owner==boot.pin(ser.load_pem_public_key(read(I/"bootstrap.pub"))),"bootstrap owner")
    data["bootstrap.spki-sha256"]=read(I/"bootstrap.spki-sha256")
    dest=folder(folder(I/"bootstrap")/tenant)
    install(dest,data)
    check(boot.installation(T,tenant)==(dest,grant,owner),"installed ledger")
    print("INSTALLATION_READY",tenant,sha(raw))

def stage_name(stage):
    check(stage in ("temporary","full"),"stage")
    return stage

def plan(stage,tenant,operation,pins):
    uuid_text(tenant)
    uuid_text(operation)
    data=bundle(HAND/("plan-"+stage_name(stage)),["plan.json","legacy.json","use01b.json","plan-signatures.json"],pins)
    raw,old,use,sig=data.values()
    doc,legacy,usage=map(auth.parse,(raw,old,use))
    auth.verify_issuance(doc,raw,sig,T)
    _,grant,_=boot.installation(T,tenant)
    common=dict(tenant=tenant,operation=operation,epoch=grant["epoch"])
    check(all(doc[k]==v for k,v in common.items()) and (doc["renewal"] is None)==(stage=="temporary"),"scope")
    check(legacy==dict(common,oldChain=doc["oldChain"],forbiddenSpki=doc["forbiddenSpki"],oldNodeIds=legacy["oldNodeIds"])
          and legacy["oldNodeIds"] and usage==dict(common,controlSpki=doc["control"]["spki"],caDigest=doc["caDigest"],
          status=doc["use01b"]["status"],leaves=doc["use01b"]["leaves"]) and sha(use)==doc["use01b"]["recordDigest"],"plan attachments")
    install(folder(folder(T/"founding")/operation),data)
    if stage=="full" and os.name=="posix" and os.path.lexists(ROOT/"founding-public-full"):
        install(checked(ROOT/"founding-public-full",True),data)
    print("PLAN_READY",stage,operation,sha(raw))

def public(stage,tenant,pins):
    import node_bootstrap_exchange as exchange
    from node_overlap_recovery import canonical
    home,grant,_=boot.installation(T,tenant)
    raw=read(HAND/"installation/inventory.json")
    check(sha(raw)==grant["inventorySha256"],"inventory")
    inv=auth.parse(raw)
    source=checked(ROOT/"founding-public",True)
    data={}
    extras={"node2":["root.pub","issuer.pub"],"node3":["CP.json","CP.csr","signer.pub"],"node5":["bootstrap.pub","transfer.pub"]}
    for i in range(1,6):
        slot="node"+str(i)
        names=[slot+s for s in (".csr",".json",".argv.json")]+extras.get(slot,[])
        group={n:read(source/n) for n in names}
        check(sha(canonical({n:sha(v) for n,v in group.items()}))==inv["confirmations"][slot],"node inventory")
        data.update(group)
    for src,n in zip(("ca.pem","signer.pub","devices.pem"),("old-chain.pem","old-signer.pub","old-devices.pem")):
        data[n]=read(source/n)
        check(sha(data[n])==inv["legacySources"][src],"legacy inventory")
    for role in ("bootstrap","transfer","root","issuer"):
        n=role+".spki-sha256"
        data[n]=read(source/n)
        check(data[n]==boot.pin(ser.load_pem_public_key(data[role+".pub"])).encode(),"role inventory")
    chain=read(HAND/"installation/chain.pem")
    if stage_name(stage)=="full":
        _,proof=exchange.verify_closure(T,tenant)
        closed=read(home/"closure.json")
        check(sha(closed)==proof,"closure history")
        records=auth.parse(closed)["body"]["history"]
        history=canonical(dict(history=records))
    else:
        history=read(HAND/"history-temporary/history.json")
        records=auth.parse(history)["history"]
        check(canonical(dict(history=records))==history,"history format")
        proof=sha(history)
    certs,_=exchange.replay(T,grant,records)
    root,issuer=certs["root"],certs["issuer"]
    root.verify_directly_issued_by(root)
    issuer.verify_directly_issued_by(root)
    pem=root.public_bytes(ser.Encoding.PEM)
    check(chain==issuer.public_bytes(ser.Encoding.PEM)+pem and pins==[sha(chain),proof,sha(pem)],"PC2 pins")
    data.update({"chain.pem":chain,"history.json":history,"root.pem":pem})
    install(folder(ROOT/("founding-public-"+stage)),data)
    install(source,{"chain.pem":chain})
    print("PUBLIC_SET_READY",stage,sha(pem))

def csr(stage,pins):
    from cryptography import x509
    names=["CP.csr"]+([] if stage_name(stage)=="temporary" else ["node"+i+".csr" for i in "1345"])
    data=bundle(ROOT/"founding-public",names,pins)
    for raw in data.values():
        req=x509.load_pem_x509_csr(raw)
        check(req.is_signature_valid and req.public_bytes(ser.Encoding.PEM)==raw,"CSR")
    install(folder(folder(HAND)/("csr-"+stage)),data)
    print("CSR_READY",stage,len(data))

def main(repo,action,*args):
    global T,ROOT,I,HAND,secure,boot,auth,uuid_text,ser
    check(repo.is_absolute() and repo.resolve(strict=True)==repo,"product path")
    sys.path[:0]=[str(repo/"tools"),str(repo/"deploy/lan")]
    from cryptography.hazmat.primitives import serialization as ser
    import node_bootstrap_issuance as boot, node_issuance_authority as auth
    from node_overlap_authorization import uuid_text
    if os.name=="nt":
        from node_bootstrap_windows import TRUST as T,secure
        ROOT=T
    else:
        from node_transition_approval import TRUST as T,secure
        check(os.geteuid()==0,"root required")
        os.umask(0o077)
        ROOT=T.parent
    checked(Path(__file__))
    secure(T)
    I=checked(T/"issuance",True)
    HAND=ROOT/"handover"
    if action in ("bootstrap","transfer2","transfer3") and os.name=="posix":keys(action,list(args))
    elif action=="book":book(args[0],list(args[1:]))
    elif action=="plan":plan(*args[:3],list(args[3:]))
    elif action=="public" and os.name=="posix":public(*args[:2],list(args[2:]))
    elif action=="csr" and os.name=="posix":csr(args[0],list(args[1:]))
    elif action=="send-transfer" and os.name=="nt":
        data=bundle(T/"founding-node/public",["transfer.pub","transfer.spki-sha256"],list(args))
        check(boot.pin(ser.load_pem_public_key(data["transfer.pub"]))==data["transfer.spki-sha256"].decode()==auth.public_key(I,"transfer.pub","transfer.spki-sha256")[1],"transfer pin")
        install(folder(folder(HAND)/"transfer-key"),data)
        print("TRANSFER_READY")
    else:raise ValueError("action")

if __name__=="__main__":
    try:main(Path(sys.argv[1]),*sys.argv[2:])
    except Exception as exc:
        import traceback
        print("PUBLIC_PLACEMENT_STOP",type(exc).__name__,*(str(x.lineno) for x in traceback.extract_tb(exc.__traceback__) if x.filename==__file__),file=sys.stderr)
        sys.exit(2)

