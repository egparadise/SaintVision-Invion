"""Synthetic ceremony. Terminal buffers and private material never enter the bridge."""
import os, sys, json, re, secrets, signal, time, traceback
from pathlib import Path
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4
from types import SimpleNamespace

sys.path[:0] = [str(Path(d).resolve()) for d in ("deploy/lan","tools","tests","services/control-plane/src")]
cmd = json.loads(Path(__file__).with_name("commands.json").read_bytes())
cmd.update(json.loads(Path(__file__).with_name("renew.json").read_bytes()))
password = {r:secrets.token_hex(24) for r in ("bootstrap","transfer","root","issuer")}
def ok(label):
    print("OK",label,flush=True)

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
    setup=wire("setup")
    tenant=json.loads(setup["grant"])["tenant"]
    pub=Path.home()/"SaintVisionIssuance"/"issuance"
    book=pub/"bootstrap"/tenant
    ex=pub/"exchange"
    def run(name,*answers,reject=False):
        ok("start "+name)
        script=Path.home()/"fixture.ps1"
        script.write_text("$Py = '"+sys.executable+"'\n$Tenant = '"+tenant+"'\n"+cmd["ps"]+"\n"+cmd[name]+"\n'FINISHED'\n",encoding="utf-8-sig")
        if name=="confirm":
            script.write_text("$Work = '"+str(work)+"'\n"+script.read_text(encoding="utf-8-sig"),encoding="utf-8-sig")
        proc=PtyProcess.spawn(subprocess.list2cmdline(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",str(script)]),dimensions=(50,200))
        buf=seen=""
        for prompt,value in [*answers,("FINISHED",None)]:
            while prompt not in buf:
                try:
                    buf+=proc.read()
                except EOFError:
                    if reject and "Renewal stopped" in buf and proc.wait()!=0:
                        ok("confirmed request rejected")
                        return
                    if name=="confirm":
                        ok("confirm stop stage "+str([x for x in ("Wait 60 seconds","Retype request SHA256","Key passphrase","Renewal stopped") if x in seen+buf]))
                        ok("confirm record present "+str((regular/("confirm-"+json.loads(package["request"])["request"]["operation"])).exists()))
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
                if name=="confirm" and prompt.startswith("Retype"):
                    ok("confirm prompted hash")
                if name=="confirm" and prompt.startswith("Key"):
                    ok("confirm prompted unlock")
                for n in range(0,len(value),16):
                    proc.write(value[n:n+16])
                    time.sleep(.025)
                proc.write("\r")
        if name=="confirm":
            assert "Renewal confirm complete. SHA256" in seen and sha((work/"approval.json").read_bytes()) in seen
        if name in ("installation","control","transfer"): assert "True" in seen
        assert not reject and proc.wait()==0
        ok(name)
    run("winFolders")
    for name,role in [("bootstrap","bootstrap"),("transferKey","transfer")]:
        run(name,("New passphrase:",password[role]),("Confirm:",password[role]))
    from recovery import Trial
    backup=Trial("pc5",tenant,json.loads(setup["grant"])["epoch"],pub.parent,pub,password,ok)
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
    regular=pub/"regular"/tenant
    prior=backup.snapshot(1,json.loads(result["plan"])["operation"],"0"*64)
    wire("pc5-seal",seal=backup.box)
    for turn in ("one","fresh","two"):
        work=ex/turn
        package=wire("renew-"+turn)
        if turn=="one":
            put(regular/"ca.pem",package["chain"])
        assert (regular/"ca.pem").read_bytes()==package["chain"].encode()
        current=regular/"current.sha256"
        if turn=="two":
            assert current.read_text()!=package["pin"]
            current.rename(regular/"first.sha256")
        if turn=="fresh": assert current.read_text()==package["pin"]
        else: put(current,package["pin"])
        put(work/"request.json",package["request"])
        assert sha((work/"request.json").read_bytes())==package["digest"]
        run("confirm",("Retype request SHA256:",package["digest"]),unlock)
        proof=(work/"approval.json").read_bytes()
        (work/"approval.json").rename(work/"saved.json")
        run("confirm",reject=True)
        assert not (work/"approval.json").exists()
        wire("proof-"+turn,proof=proof.decode(),digest=sha(proof))
        if turn=="fresh":
            head=backup.snapshot(2,json.loads(proof)["confirmation"]["operation"],prior["ledger"])
            wire("pc5-head",head=head)
            receipt=wire("pc3-head")["receipt"]
            backup.restore(prior,head,receipt)
            run("confirm",reject=True)
            assert not (work/"approval.json").exists()
            ok("pc5 restored replay refused")
    ok("windows complete")

def linux():
    import pexpect, psycopg
    import single_operator_db as fixture
    from psycopg.rows import dict_row
    from inv.single_approval import Operations
    import roundtrip as rr
    from contextlib import contextmanager
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from node_bootstrap_issuance import pin
    from node_transition_approval import TRUST as t
    os.umask(0o077)
    uid=lambda: str(uuid4())
    tenant,actor,person,epoch=uid(),uid(),uid(),uid()
    dsn="dbname=rehearsal"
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
    from recovery import Trial
    rr.backup=Trial("pc2",tenant,epoch,k,pub,password,ok)
    db=psycopg.connect(dsn,autocommit=True)
    runtime=rr.install(db,ok)
    db.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
    db.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
    fixture.tenant_scope(db,tenant)
    system,database=db.execute("SELECT system_identifier::text,current_database() FROM pg_control_system()").fetchone()
    new=Ed25519PrivateKey.generate
    expiry=lambda h: (datetime.now(timezone.utc)+timedelta(hours=h)).replace(microsecond=0).isoformat()
    keys={"signer":new()}
    def csr(slot,cn):
        key=keys["control" if slot=="CP" else slot]=new()
        name=x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,cn)])
        raw=x509.CertificateSigningRequestBuilder().subject_name(name).sign(key,None).public_bytes(s.Encoding.PEM)
        put(k/(slot+".csr"),raw)
        return dict(csr=sha(raw),spki=pin(key.public_key()))
    control=csr("CP","control-plane")
    members={}
    for i in range(1,6):
        ident="nod_"+str(i)*26
        slot="node"+str(i)
        members[slot]=dict(id=ident,endpoint=f"https://127.0.0.{i}:28443",**csr(slot,ident))
    targets={r:dict(spki=(k/r/(r+".spki-sha256")).read_text(),count=1) for r in ("root","issuer")}
    targets["CP"]=dict(spki=control["spki"],count=3)
    grant=dump(dict(purpose="saintvision/first-installation/v1",planId=uid(),tenant=tenant,epoch=epoch,
                    systemIdentifier=system,database=database,inventorySha256=sha(b"inventory"),
                    backupSha256=sha(b"backup"),targets=targets,expires=expiry(6)))
    wire("setup",grant=grant)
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
    common=dict(purpose="saintvision/node-fleet-founding/issuance/v1",approvalMode="single-operator",
                tenant=tenant,epoch=epoch,requester=person,oldChain=sha(b"legacy"),
                forbiddenSpki=sorted(pin(new().public_key()) for i in range(6)),
                caDigest=sha(chain),signerSpki=pin(keys["signer"].public_key()),control=control,members=members)
    def plan(leaves):
        op=uid()
        home=t/"founding"/op
        scope=dict(operation=op,epoch=epoch,tenant=tenant)
        put(home/"legacy.json",dump(dict(scope,oldChain=common["oldChain"],forbiddenSpki=common["forbiddenSpki"],
                                         oldNodeIds=["nod_"+"8"*26])))
        status="used" if leaves else "unused"
        ledger=dump(dict(scope,caDigest=sha(chain),controlSpki=control["spki"],status=status,leaves=leaves))
        put(home/"use01b.json",ledger)
        end=expiry(42)
        schedule=dict(controlExpiry=end,nodeExpiries=dict.fromkeys(members,end),overlapSeconds=14400)
        raw=dump(dict(common,operation=op,approvalModeVersion=int(bool(leaves)),expires=expiry(2),
                      renewal=schedule if leaves else None,use01b=dict(status=status,leaves=leaves,recordDigest=sha(ledger.encode()))))
        put(home/"plan.json",raw)
        return op,home,raw
    initial,home,raw=plan([])
    wire("initial",plan=raw)
    put(home/"plan-signatures.json",wire("initial-signed")["signatures"])
    run("temporary","issuer",True,InitialOp=initial,ControlCsr=str(k/"CP.csr"))
    temp=x509.load_pem_x509_certificate((k/"public"/(initial+".pem")).read_bytes())
    temp.verify_directly_issued_by(issuer)
    run("seal","issuer",True)
    sealed=(book/"closure.json").read_bytes()
    wire("closure",closure=sealed.decode())
    saved=t.parent/"issuer-only"
    t.rename(saved)
    install()
    put(book/"closure.json",wire("db")["closure"])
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
    db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
               (tenant,"nod_"+"8"*26,epoch))
    t.rename(t.parent/"db-only")
    saved.rename(t)
    old=sha(temp.public_bytes(s.Encoding.DER))
    op,home,full=plan([old])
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
    put(home/"plan-signatures.json",wire("transfer")["signatures"])
    for slot,record in {"CP":control,**members}.items():
        run("leaf","issuer",FullOp=op,Slot=slot,Csr=str(k/(slot+".csr")))
        leaf=x509.load_pem_x509_certificate((k/"public"/(op+"-"+slot+".pem")).read_bytes())
        leaf.verify_directly_issued_by(issuer)
        assert pin(leaf.public_key())==record["spki"] and sha(leaf.public_bytes(s.Encoding.DER))!=old
        assert (pub/"spent"/(args["FullHash"]+"-"+slot)).is_file()
        ok("verified "+slot)
    rr.exercise(db,runtime,keys,json.loads(full),kill,k,t,cmd,wire,password,ok)
    ok("linux complete")

if __name__=="__main__":
    try:
        windows() if os.name=="nt" else linux()
    except BaseException as exc:
        for frame in traceback.extract_tb(exc.__traceback__):
            ok(re.sub("[^a-zA-Z0-9 ._-]","_",Path(frame.filename).name)+" "+str(frame.lineno))
        ok("error "+type(exc).__name__)
        if getattr(exc,"sqlstate",None):ok("sql "+exc.sqlstate)
        if isinstance(exc,ModuleNotFoundError): ok(exc.name)
        sys.exit(1)
