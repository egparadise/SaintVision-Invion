"""Synthetic ceremony. Terminal buffers and private material never enter the bridge."""
import os, sys, json, re, secrets, signal, time, traceback
from pathlib import Path
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4
from types import SimpleNamespace

sys.path[:0] = [str(Path(d).resolve()) for d in ("deploy/lan","tools","tests","services/control-plane/src")]
cmd = json.loads(Path(__file__).with_name("commands.json").read_bytes())
password = {r:secrets.token_hex(24) for r in ("bootstrap","transfer","root","issuer")}
from hosted import ok, documented, node, safe

def dump(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":"))

def sha(raw):
    return sha256(raw).hexdigest()

def put(p,raw):
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open("xb") as f:
        f.write(raw if isinstance(raw,bytes) else raw.encode())

def wire(label,**data):
    p=Path("bus")/label/"public.json"
    if data:
        raw=dump(data)
        assert not any(x in raw for x in password.values())
        assert not re.search("PRIVATE KEY|passphrase|password|encrypted.key",raw,re.I)
        safe(raw)
        put(p,raw)
        if os.name=="posix":
            p.parent.chmod(0o755)
            p.chmod(0o644)
    print("SEND" if data else "RECV",label,flush=True)
    assert input()=="OK"
    return json.loads(p.read_bytes())

def windows():
    import subprocess
    from winpty import PtyProcess
    import win32api, win32security, win32con
    from node_bootstrap_windows import CHECK
    # Hosted CI uses an elevated Administrators default owner. Create as the
    # actual operator SID, as on a normal desktop, for this process tree only.
    token=win32security.OpenProcessToken(win32api.GetCurrentProcess(),win32con.TOKEN_QUERY|win32con.TOKEN_ADJUST_DEFAULT)
    me=win32security.GetTokenInformation(token,win32security.TokenUser)[0]
    if win32security.GetTokenInformation(token,win32security.TokenOwner)!=me:
        ok("select operator as process default owner")
        win32security.SetTokenInformation(token,win32security.TokenOwner,me)
    import ctypes, socket
    ip = "192.0.2.5"
    context,instance = ctypes.c_ulong(),ctypes.c_ulong()
    code=ctypes.windll.iphlpapi.AddIPAddress(int.from_bytes(socket.inet_aton(ip),"little"),
        ctypes.c_ulong(0xffffffff),int(os.environ["FIXTURE_INDEX"]),ctypes.byref(context),ctypes.byref(instance))
    if code:
        ok("alias failed "+str(code))
        raise OSError("temporary alias rejected")
    ok("Windows volatile test address assigned")
    setup=wire("setup")
    tenant=setup["tenant"]
    pub=Path.home()/"SaintVisionIssuance"/"issuance"
    book=pub/"bootstrap"/tenant
    ex=pub/"exchange"
    def run(name,*answers):
        ok("start "+name)
        script=Path.home()/"fixture.ps1"
        script.write_text("$Py = '"+sys.executable+"'\n$Tenant = '"+tenant+"'\n"+cmd["ps"]+"\n"+cmd[name]+"\n'FINISHED'\n",encoding="utf-8-sig")
        proc=PtyProcess.spawn(subprocess.list2cmdline(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",str(script)]),dimensions=(50,200))
        buf=seen=""
        for prompt,value in [*answers,("FINISHED",None)]:
            while prompt not in buf:
                try:
                    buf+=proc.read()
                except EOFError:
                    for tag in ("READY","STOP","TypeError","ValueError","FileNotFoundError","ModuleNotFoundError","RuntimeError","ParserError","Owner","ACL","UnauthorizedAccess","Exception","Traceback","ImportError","KEY OK"):
                        if tag in buf: ok(tag)
                    for path in (pub.parent,pub,book,ex):
                        if path.exists():
                            r=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",CHECK],
                                env=dict(os.environ,SV_CHECK_PATH=str(path)),capture_output=True)
                            if r.returncode:
                                for tag in ("untrusted ACL","owner","unsupported ACL","reparse point","null ACL","local NTFS required"):
                                    if tag.encode() in r.stderr: ok(tag)
                                break
                    raise
                seen+=buf
                buf=re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]","",buf)
                assert not any(x in buf for x in password.values())
            buf=buf.split(prompt,1)[1]
            if value is not None:
                time.sleep(.35)
                proc.write(value+"\r")
        if name in ("installation","control","transfer"): assert "True" in seen
        assert proc.wait()==0
        ok(name)
    run("winFolders")
    for name,role in [("bootstrap","bootstrap"),("transferKey","transfer")]:
        run(name,("New passphrase:",password[role]),("Confirm:",password[role]))
    files,code=node(pub.parent,5,setup["argv"].encode(),pub)
    wire("pc5",files=files)
    wire("review",code=code)
    setup=wire("grant")
    put(book/"installation.json",setup["grant"])
    planhash=sha(setup["grant"].encode())
    run("pins",("SHA256:",planhash),("SHA256:",(pub/"bootstrap.spki-sha256").read_text()))
    unlock=("Key passphrase:",password["bootstrap"])
    run("installation",("SHA256:",planhash),unlock)
    wire("pins",book={k:(book/k).read_text() for k in ("installation.sig","installation.sha256","bootstrap.spki-sha256")},
         pins={k:(pub/k).read_bytes().decode() for k in ("bootstrap.pub","bootstrap.spki-sha256","transfer.pub","transfer.spki-sha256")})
    for step in ("root","issuer","temporary","seal","resume"):
        if step=="temporary":
            initial=wire("initial")["plan"]
            put(ex/"initial.json",initial)
            run("control",("SHA256:",sha(initial.encode())),unlock)
            wire("initial-signed",signatures=(ex/"initial-signatures.json").read_text())
        request=wire(step)
        nonce=json.loads(request["packet"])["request"]["nonce"]
        assert re.fullmatch("[0-9a-f]{64}",nonce)
        path=ex/(nonce+".json")
        if step=="resume":
            assert path.read_bytes()==request["packet"].encode()
        else:
            put(path,request["packet"])
        run("ack",("Request name without .json:",nonce),("SHA256:",request["digest"]),unlock)
        wire(step+"-reply",ack=(ex/(nonce+".ack")).read_text())
    closure=wire("closure")
    wire("db",closure=closure["closure"])
    result=wire("full")
    for k in ("product.pub","product.spki-sha256"):
        put(pub/k,result[k])
    put(ex/"full.json",result["plan"])
    put(ex/"proof.json",result["proof"])
    run("transfer",("SHA256:",sha(result["plan"].encode())),("Key passphrase:",password["transfer"]))
    wire("transfer",signatures=(ex/"plan-signatures.json").read_text())
    ok("windows complete")

def linux():
    import pexpect, psycopg
    import single_operator_db as fixture
    from psycopg.rows import dict_row
    from inv.single_approval import Operations
    from contextlib import contextmanager
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from node_bootstrap_issuance import pin
    from node_transition_approval import TRUST as t
    os.umask(0o077)
    uid=lambda: str(uuid4())
    tenant,actor,person,epoch=uid(),uid(),uid(),uid()
    import database as pg
    import lan_pki
    os.environ.update(GIT_CONFIG_COUNT="1",GIT_CONFIG_KEY_0="safe.directory",GIT_CONFIG_VALUE_0=str(Path.cwd()))
    dsn=pg.primary()
    k=Path("/var/lib/saintvision-issuance")
    pub=t/"issuance"
    book=pub/"bootstrap"/tenant
    ex=pub/"exchange"
    env=dict(os.environ,Tenant=tenant)
    for row in cmd["folders"].splitlines()[:4]:
        key,v=row.split("=",1)
        env[key]=v
    def run(name,role=None,exchange=False,**inputs):
        ok("start "+name)
        values=dict(TOOLS=str(Path.cwd()),TENANT=tenant,INITIAL=inputs.get("InitialOp"),CONTROL_CSR=inputs.get("ControlCsr"),
                    PLAN=inputs.get("FullPlan"),DSN_FILE=inputs.get("DsnFile"),PLAN_HASH=inputs.get("FullHash"),
                    FULL=inputs.get("FullOp"),SLOT=inputs.get("Slot"),CSR=inputs.get("Csr"))
        var={"temporary":"temporaryVars","register":"dbVars","export":"dbVars","leaf":"leafVars"}
        setup=cmd["session"]+"\n"+(cmd[var[name]]+"\n" if name in var else "")
        setup=re.sub("<([A-Z_]+)>",lambda m:values[m[1]],setup)
        text=cmd[name]
        if name.endswith("Key"):
            text=cmd["keytool"]+"\n"+text
        def start():
            child=pexpect.spawn("/bin/bash",["--noprofile","--norc","-ec",setup+text],
                                env=dict(env,**{k:v for k,v in inputs.items() if k=="INV_PROVISION_DSN"}),encoding="utf8",echo=False,timeout=60)
            if role:
                for prompt in (["New passphrase:","Confirm:"] if name.endswith("Key") else ["Key passphrase:"]):
                    child.expect_exact(prompt)
                    child.sendline(password[role])
            return child
        c=start()
        if exchange:
            def packet(child,stage):
                child.expect(r"Public request: ([0-9a-f]{64})\.json SHA256 ([0-9a-f]{64})")
                nonce,digest=child.match.groups()
                child.expect_exact("then press Enter:")
                data=(ex/(nonce+".json")).read_bytes()
                assert sha(data)==digest
                wire(stage,packet=data.decode(),digest=digest)
                return nonce, digest, wire(stage+"-reply")["ack"]
            result=packet(c,name)
            if name=="seal":
                os.killpg(os.getpgid(c.pid),signal.SIGKILL)
                c.close()
                assert c.signalstatus==signal.SIGKILL and not (book/"closure.json").exists()
                ok("seal killed before acknowledgement import")
                c=start()
                assert packet(c,"resume")==result
                ok("identical seal packet and reply")
            put(ex/(result[0]+".ack"),result[2])
            c.sendline("")
        c.expect(pexpect.EOF)
        out=c.before.strip()
        c.close()
        assert c.exitstatus==0 and not any(p in out for p in password.values())
        if name in ("root","issuer"): assert "CERT OK" in out
        ok(name)
        return out
    assert "FOLDERS OK" in run("folders")
    for role in ("root","issuer"):
        assert role+" KEY OK" in run(role+"Key",role)
    db=psycopg.connect(dsn,autocommit=True)
    argv=pg.deploy_args()
    wire("setup",tenant=tenant,argv=argv.decode())
    db.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
    db.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
    fixture.tenant_scope(db,tenant)
    system,database=db.execute("SELECT system_identifier::text,current_database() FROM pg_control_system()").fetchone()
    new=Ed25519PrivateKey.generate
    rootdir=Path("/root/founding")
    rootdir.mkdir()
    state=rootdir/"state"
    public=rootdir/"public"
    server=rootdir/"server.bin"
    put(server,b"disposable-CP")
    documented("server",ip="192.0.2.3",binary=server,state=state)
    for name in ("control-key.pem","signer-key.pem"):
        stat=(state/name).stat()
        assert stat.st_uid==0 and not stat.st_mode & 0o077
    answers={}
    for i in range(1,6):
        if i==5:
            files=wire("pc5")["files"]
            code=wire("review")["code"]
        else:
            files,code=node(rootdir,i,argv,{2:k,3:state/"public"}.get(i))
        answers["node"+str(i)]=code
        for name,data in files.items():
            assert Path(name).name==name and name not in (".","..")
            put(public/name,data)
    put(public/"signer.pub",(state/"signer.pub").read_bytes())
    put(state/"admin.dsn",dsn)
    original=rootdir/"originals"
    retired_key,retired_ca=lan_pki.ca_pair()
    peer=lan_pki.issue(retired_key,retired_ca,new().public_key(),"spiffe://example.invalid/retired")
    for name,target,data in (("ca.pem","old-chain.pem",lan_pki.pem(retired_ca)),
                             ("devices.pem","old-devices.pem",lan_pki.pem(peer)),
                             ("signer.pub","old-signer.pub",new().public_key().public_bytes_raw())):
        put(original/name,data)
        put(public/target,data)
    db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
               (tenant,"nod_"+"8"*26,epoch))
    pg.snapshot(db,dsn,tenant,epoch,rootdir/"backup")
    documented("restore",backup=rootdir/"backup",witness=rootdir/"witness")
    assert not any(p.name in ("private-state.json","leaf-rotation-batch.json") for p in original.rglob("*"))
    search=b"Disposable original installation: inventory searched, original ledger absent."
    put(rootdir/"search.md",search)
    evidence=rootdir/"evidence"
    documented("evidence",search=rootdir/"search.md",reviewed=sha(search),originals=original,
               witness=rootdir/"witness",E=evidence)
    common=dict(P=public,D=state/"admin.dsn",E=evidence)
    documented("installation",installation=rootdir/"installation",answers=answers,**common)
    grant=(rootdir/"installation/installation.json").read_text()
    wire("grant",grant=grant)
    signed=wire("pins")
    def install():
        put(book/"installation.json",grant)
        for f in ("installation.sig","installation.sha256","bootstrap.spki-sha256"):
            put(book/f,signed["book"][f])
        for r in ("bootstrap","transfer"):
            for suffix in (".pub",".spki-sha256"):
                put(pub/(r+suffix),signed["pins"][r+suffix])
    install()
    ex.mkdir()
    (pub/"spent").mkdir()
    run("root","root",True)
    run("issuer","root",True)
    chain=(k/"public/chain.pem").read_bytes()
    issuer,root=x509.load_pem_x509_certificates(chain)
    issuer.verify_directly_issued_by(root)
    assert root==x509.load_pem_x509_certificate((k/"public/root.pem").read_bytes())
    put(public/"chain.pem",chain)
    documented("history",installed=book/"installation.json",history=rootdir/"history")
    put(public/"history.json",(rootdir/"history/history.json").read_bytes())
    def plan(temporary):
        name="temporary" if temporary else "full"
        directory=rootdir/name
        documented("plan",requester=person,**common,**{name:directory})
        raw=(directory/"plan.json").read_text()
        op=json.loads(raw)["operation"]
        home=t/"founding"/op
        for filename in ("plan.json","legacy.json","use01b.json"):
            data=(directory/filename).read_bytes()
            put(home/filename,data)
            if not temporary:
                put(public/filename,data)
        return op,home,raw
    initial,home,raw=plan(True)
    wire("initial",plan=raw)
    put(home/"plan-signatures.json",wire("initial-signed")["signatures"])
    run("temporary","issuer",True,InitialOp=initial,ControlCsr=str(public/"CP.csr"))
    temp=x509.load_pem_x509_certificate((k/"public"/(initial+".pem")).read_bytes())
    temp.verify_directly_issued_by(issuer)
    run("seal","issuer",True)
    sealed=(book/"closure.json").read_bytes()
    wire("closure",closure=sealed.decode())
    saved=t.parent/"issuer-only"
    t.rename(saved)
    install()
    put(book/"closure.json",wire("db")["closure"])
    pg.guards(db)
    closed=json.loads(run("close",INV_PROVISION_DSN=dsn))
    assert closed["planSha256"]==sha(grant.encode()) and closed["ledgerSha256"]==sha(sealed) and closed["closedAt"]
    ok("closure matched both hashes")
    product=new()
    db.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
                  VALUES(%s,%s,%s,true,true,true,true)""",(tenant,actor,person))
    measurement,result=fixture.measure_login(db,tenant,actor)
    db.execute("""SELECT inv.change_approval_mode(%s,'single-operator',0,%s,%s,%s,%s,%s,%s,%s,'synthetic','fixture','test')""",
            (tenant,person,actor,fixture.CLIENT,measurement,result,pin(product.public_key()),b"{}"))
    kill,req=uid(),uid()
    h=lambda n:sha(str(n).encode())
    db.execute("""INSERT INTO inv.containment_approvals(tenant_id,approval_id,key,requester_id,requester_person_id,
        operation,expected_version,gate_version,recovery_epoch,reason_code,content_digest,request_hash,expires_at)
        VALUES(%s,%s,%s,%s,%s,'kill',0,0,%s,'incident',%s,%s,now()+interval '5 minutes')""",
        (tenant,kill,kill,actor,person,epoch,h(1),h(2)))
    request = db.execute("SELECT request_id FROM inv.open_single_request(%s,'containment',%s)",(tenant,kill)).fetchone()[0]
    db.execute("SELECT * FROM inv.decide_single_request(%s,%s,'protective',%s,%s,NULL,NULL,NULL,NULL)",
               (tenant,request,h(1),actor))
    db.execute("UPDATE inv.containment_approvals SET status='approved' WHERE approval_id=%s",(kill,))
    db.execute("""INSERT INTO inv.containment_requests
        (tenant_id,operation,key,request_id,subject_id,reason_code,request_hash,response)
        VALUES(%s,'kill',%s,%s,%s,'incident',%s,jsonb_build_object('approvalId',%s::text))""",
        (tenant,req,req,actor,h(2),kill))
    db.execute("UPDATE inv.containment_approvals SET status='consumed',consumed_request_id=%s WHERE approval_id=%s",(req,kill))
    db.execute("UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s",(tenant,))
    old=sha(temp.public_bytes(s.Encoding.DER))
    op,home,full=plan(False)
    control=json.loads(full)["control"]
    members=json.loads(full)["members"]
    assert initial!=op
    gate=Path("/root/db")
    put(gate/"dsn",dsn)
    put(gate/"plan",full)
    args=dict(FullPlan=str(gate/"plan"),DsnFile=str(gate/"dsn"),FullHash=sha(full.encode()))
    registered=json.loads(run("register",**args))
    assert registered["sha256"]==args["FullHash"]
    @contextmanager
    def transaction(scope):
        assert scope==tenant
        with psycopg.connect(dsn,row_factory=dict_row) as kernel:
            kernel.execute("SET LOCAL ROLE inv_kernel")
            fixture.tenant_scope(kernel,tenant)
            yield kernel
    service=Operations(SimpleNamespace(transaction=transaction,receipt_key=product,recovery_epoch=epoch))
    reader=SimpleNamespace(principal=SimpleNamespace(tenant_id=tenant,subject_id=actor))
    doc_id=registered["documentId"]
    view=service.document(reader,doc_id,"read")
    assert doc_id!=registered["requestId"]==view["requestId"]
    assert view["documentId"]==doc_id and view["document"]==full and view["contentDigest"]==args["FullHash"]
    ok("document and request matched")
    ok("waiting for database notBefore")
    wait=(datetime.fromisoformat(registered["notBefore"])-datetime.now(timezone.utc)).total_seconds()
    assert 590<wait<610
    time.sleep(wait+1)
    fixture.approve_single(db,tenant,registered["requestId"])
    assert json.loads(run("export",**args))==dict(operation=op,sha256=args["FullHash"])
    proof=service.document(reader,doc_id,"receipt")
    assert proof["receipt"]["requestId"]==registered["requestId"]
    ok("product receipt by document id")
    pins={"product.pub":product.public_key().public_bytes(s.Encoding.PEM,s.PublicFormat.SubjectPublicKeyInfo).decode(),
          "product.spki-sha256":pin(product.public_key())}
    for f,v in pins.items():
        put(pub/f,v)
    wire("full",plan=full,proof=dump(proof),**pins)
    signatures=wire("transfer")["signatures"]
    put(home/"plan-signatures.json",signatures)
    put(public/"plan-signatures.json",signatures)
    t.rename(t.parent/"db-only")
    saved.rename(t)
    for name,data in pins.items():
        put(pub/name,data)
    home=t/"founding"/op
    for filename in ("plan.json","legacy.json","use01b.json","plan-signatures.json"):
        put(home/filename,(public/filename).read_bytes())
    for slot,record in {"CP":control,**members}.items():
        run("leaf","issuer",FullOp=op,Slot=slot,Csr=str(public/(slot+".csr")))
        leaf=x509.load_pem_x509_certificate((k/"public"/(op+"-"+slot+".pem")).read_bytes())
        leaf.verify_directly_issued_by(issuer)
        assert pin(leaf.public_key())==record["spki"] and sha(leaf.public_bytes(s.Encoding.DER))!=old
        assert (pub/"spent"/(args["FullHash"]+"-"+slot)).is_file()
        ok("verified "+slot)
        put(public/(op+"-"+slot+".pem"),(k/"public"/(op+"-"+slot+".pem")).read_bytes())
    t.rename(saved)
    (t.parent/"db-only").rename(t)
    put(t/"login-ca.pem",lan_pki.pem(lan_pki.ca_pair()[1]))
    for slot in ["CP",*members]:
        put(t/"executables"/slot.lower(),("disposable-"+slot).encode())
    documented("assemble",assembled=rootdir/"assembled",**common)
    doc=json.loads((rootdir/"assembled/founding.json").read_bytes())
    assert doc["operation"]==op and len(doc["members"])==5
    for directory in (public,rootdir/"installation",rootdir/"assembled",t/"founding",Path("bus")):
        for path in directory.rglob("*"):
            if path.is_file():
                data=path.read_bytes()
                safe(data)
                assert not any(p.encode() in data for p in password.values())
    ok("all public files clean")
    ok("linux complete")

if __name__=="__main__":
    try:
        windows() if os.name=="nt" else linux()
    except BaseException as exc:
        for frame in traceback.extract_tb(exc.__traceback__):
            ok(re.sub("[^a-zA-Z0-9 ._-]","_",Path(frame.filename).name)+" "+str(frame.lineno))
        ok("error "+type(exc).__name__)
        if isinstance(exc,ModuleNotFoundError): ok(exc.name)
        if getattr(exc,"sqlstate",None): ok("SQL "+exc.sqlstate)
        sys.exit(1)
