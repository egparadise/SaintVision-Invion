import base64
"""Disposable localhost transport acceptance, never touch a deployed host."""
import os, sys, json, secrets, time, uuid, subprocess
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from contextlib import contextmanager
import pexpect
from cryptography import x509
from cryptography.hazmat.primitives import serialization as fmt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as Key
import issuance_transfer as t
import node_bootstrap_issuance as init
from node_issuance_authority import unlock, sign, stamp
from node_bootstrap_exchange import acknowledge

now=lambda:datetime.now(timezone.utc)
uid=lambda:str(uuid.uuid4())
pc2=t.TRUST
pc5=Path("/root/site-five")
box=pc2/"issuance/exchange"


def key_pem(k,pw):
    return k.private_bytes(fmt.Encoding.PEM,fmt.PrivateFormat.PKCS8,fmt.BestAvailableEncryption(pw.encode()))


def pending(tenant):
    key=unlock(Path("/root/synthetic.pk8"))
    def create():
        return (x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(x509.Name([]))
              .public_key(key.public_key()).serial_number(1).not_valid_before(now())
              .not_valid_after(now()+timedelta(days=30))
              .add_extension(x509.BasicConstraints(True,1),True)
              .add_extension(x509.KeyUsage(False,False,False,False,False,True,True,False,False),True)
              .sign(key,None))
    init.issue_once(pc2,tenant,"root",key.public_key(),now(),create)
    print("ISSUED ONCE")


def known(name):
    return (Path("/root")/name).read_text().split()[:2]


def setup():
    pairs={}
    for n in ("node2","node3"):
        p=pc5/(n+".known")
        p.write_text(n+" "+" ".join(known(n+".pub"))+"\n")
        pairs[n]=dict(host="127.0.0."+n[-1],user="sv-issue",alias=n,port=22222,
                      knownHosts=str(p),identity="/root/client")
    (pc5/"issuance-transfer.json").write_bytes(t.canonical(pairs))


def fail(callback):
    try:
        callback()
    except (ValueError, subprocess.SubprocessError, BrokenPipeError):
        return
    raise AssertionError("unexpected success")


def regular_test(owner,tenant,count):
    import lan_pki as pki
    import base64
    r=t.regular
    epoch, job=uid(), uid()
    ca=Key.generate()
    intermediate=Key.generate()
    def cert(key,parent,index):
        label=lambda i:x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,str(i))])
        return (x509.CertificateBuilder().issuer_name(label(1)).subject_name(label(index))
                .public_key(key.public_key()).serial_number(index).not_valid_before(now()-timedelta(minutes=1))
                .not_valid_after(now()+timedelta(days=30))
                .add_extension(x509.BasicConstraints(True,2-index),True)
                .add_extension(x509.KeyUsage(False,False,False,False,False,True,True,False,False),True)
                .sign(parent,None))
    issuer=cert(intermediate,ca,2)
    chain=pki.pem(issuer)+pki.pem(cert(ca,ca,1))
    control=Key.generate()
    prefix="spiffe://saintvision.ai/tenant/"+tenant+"/"
    def leaf(key,part,ip=None):
        return pki.pem(pki.issue(intermediate,issuer,key.public_key(),prefix+part+"/epoch/"+epoch,
                                 address=ip,valid_for=timedelta(hours=24))).decode()
    nodes={}
    keys={"CP":control}
    for i in range(1,count+1):
        node="nod_"+str(i)*26
        k=keys[node]=Key.generate()
        ip="127.0.0."+str(i)
        csr=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
            x509.NameAttribute(x509.oid.NameOID.COMMON_NAME,node)])).sign(k,None)
        nodes[node]=dict(current=leaf(k,"node/"+node,ip),channel=1,address=ip,
            csr=base64.b64encode(csr.public_bytes(fmt.Encoding.PEM)).decode(),policy="1"*64,policyVersion=1)
    created=now().replace(microsecond=0)
    body=dict(purpose=r.PURPOSE,tenant=tenant,epoch=epoch,approvalMode=r.ONE,approvalModeVersion=1,
        control=leaf(control,"control-plane"),nodes=nodes,caDigest=t.digest(chain),safetyHours=48,
        leafSeconds=518400,overlapSeconds=3600,operation=uid(),requester=None,created=stamp(created),
        expires=stamp(created+timedelta(hours=4)))
    body["serials"]=r.serials(body)
    req=t.canonical(dict(request=body,source=sign(r.SOURCE,body,control)))
    for trust in (pc2,pc5):
        folder=trust/"issuance/regular"/tenant
        folder.mkdir(parents=True)
        (folder/"ca.pem").write_bytes(chain)
        (folder/"current.sha256").write_text(r.inventory(body))
        (trust/"issuance/exchange"/job).mkdir()
    (pc2/"issuance/renewal-ca.pem").write_bytes(chain)
    folder=pc2/"issuance/recovery"/tenant
    folder.mkdir(parents=True)
    if count==4:
        import owner_restore as recovery, owner_catalog as catalog, owner_vault as vault
        import io
        from contextlib import redirect_stdout
        sites={}
        for n in ("node1","node4"):
            p=pc5/(n+".known")
            p.write_text(n+" "+" ".join(known(n+".pub"))+"\n")
            sites[n]=dict(host="127.0.0."+n[-1],user="keeper",alias=n,port=22221,knownHosts=str(p),identity="/root/SvSsh/owner")
        (pc5/"recovery-owners.json").write_bytes(t.canonical(sites))
        pub=pc2/"issuance"
        owner_plan=dict(purpose=init.DOMAIN[:-1].decode(),planId=uid(),tenant=tenant,epoch=epoch,database="fixture",
                        systemIdentifier="99",inventorySha256="1"*64,backupSha256="2"*64,
                        targets={s:dict(spki=init.pin(k.public_key()),count=1) for s,k in
                                 (("root",ca),("issuer",intermediate),("CP",control))},
                        expires=stamp(now()+timedelta(hours=3)))
        d=pub/"bootstrap"/tenant
        d.mkdir()
        (d/"installation.json").write_bytes(t.canonical(owner_plan))
        (d/"installation.sig").write_text(sign(init.DOMAIN,owner_plan,owner))
        (d/"installation.sha256").write_text(t.digest(t.canonical(owner_plan)))
        (d/"bootstrap.spki-sha256").write_text(init.pin(owner.public_key()))
        hist=[]
        rootcert=x509.load_pem_x509_certificates(chain)[1]
        for part,certificate in (("root",rootcert),("issuer",issuer),("CP",x509.load_pem_x509_certificate(body["control"].encode())),("close",None)):
            ask=t.boot.request(owner_plan,hist,part,uid() if part=="CP" else owner_plan["planId"],secrets.token_hex(32),owner_plan["expires"])
            ack=sign(t.boot.ACK,ask,owner)
            if certificate is None:break
            hist.append(dict(request=ask,ack=ack,result=base64.b64encode(certificate.public_bytes(fmt.Encoding.DER)).decode()))
        closure=dict(history=hist,request=ask,ack=ack)
        (d/"closure.json").write_bytes(t.canonical(dict(body=closure,signature=sign(t.boot.SEAL,closure,intermediate))))
        for role in ("transfer","product","operator","approval-mode/owner"):
            folder2=pub if role in ("transfer","product") else pc2
            k=Key.generate()
            (folder2/role).parent.mkdir(exist_ok=True)
            (folder2/(role+".pub")).write_bytes(k.public_key().public_bytes(fmt.Encoding.PEM,fmt.PublicFormat.SubjectPublicKeyInfo))
            (folder2/(role+".spki-sha256")).write_text(init.pin(k.public_key()))
        (pub/"founding-plan").mkdir()
        (pub/"founding-plan"/tenant).write_text("9"*64)
        (pub/"rescue").mkdir()
        (pc5/"issuance/rescue").mkdir()
        (pc5/"issuance/sealed").mkdir()
        outer=secrets.token_bytes(32)
        sealed_keys={s:key_pem(k,secrets.token_hex(24)) for s,k in (("root",ca),("issuer",intermediate))}
        locked=vault.pack("pc2",tenant,sealed_keys,outer)
        seal=t.digest(locked)
        (pub/"sealed"/(seal+".box")).write_bytes(locked)
        other=vault.pack("pc5",tenant,{s:key_pem(Key.generate(),secrets.token_hex(24)) for s in ("bootstrap","transfer","operator","enable")},outer)
        (pc5/"issuance/sealed"/(t.digest(other)+".box")).write_bytes(other)
        for role,blob in (("pc2",locked),("pc5",other)):
            with patch("builtins.input",return_value="STORE"):
                vault.store(t,role,t.digest(blob))
                fail(lambda:vault.store(t,role,t.digest(blob)))
            assert vault.retrieve(t,role,t.digest(blob))==blob
        print("both owner stores matched and duplicate refused",flush=True)
    (folder/"origin.json").write_bytes(t.canonical(dict(tenant=tenant,epoch=epoch,pc2=seal if count==4 else "1"*64,pc5=t.digest(other) if count==4 else "2"*64)))
    state=folder.parent/("state-"+tenant)
    state.mkdir()
    (state/("renewal-"+body["operation"]+".request")).write_bytes(req)
    (pc2/"layout-state").write_text(str(state))
    (box/job/"request.json").write_bytes(req)
    with patch("builtins.input",return_value=t.digest(req)):
        t.client("request",job)
    assert (t.EX/job/"request.json").read_bytes()==req
    if count==4:
        original=state/("renewal-"+body["operation"]+".request")
        original.write_bytes(t.canonical(dict(request=body,source="changed")))
        with patch("builtins.input",return_value=t.digest(req)),patch.object(t,"warn") as warning:
            t.client("request",job)
            warning.assert_called_once()
        original.write_bytes(req)
        print("same-count substitution warned without blocking retry",flush=True)

    (box/job).rename(box/("pc3-"+job))
    (box/job).mkdir()
    time.sleep(61)
    decision=r.confirmation(body,req,now())
    proof=t.canonical(dict(confirmation=decision,signature=sign(r.CONFIRM,decision,owner)))
    (t.EX/job/"approval.json").write_bytes(proof)
    def issue(prompt):
        if "GET" in prompt:
            assert (box/job/"request.json").read_bytes()==req
            assert (box/job/"approval.json").read_bytes()==proof
            at=now().replace(microsecond=0)
            leaves={s:r.issue(body,s,k.public_key(),issuer,intermediate,at) for s,k in keys.items()}
            (box/job/"response.json").write_bytes(t.canonical(dict(requestHash=t.digest(req),leaves=leaves)))
            result=(box/job/"response.json").read_bytes()
            a,b=t.recovery.records(req,proof,result,issuer)
            for trust,files in ((pc2,a),(pc5,b)):
                for n,d in files.items():
                    (trust/"issuance/regular"/tenant/n).write_bytes(d)
            if count==4:
                where=pc2/"issuance/regular"/tenant/("issue-"+body["operation"])
                where.write_bytes(Path("/root/synthetic.pk8").read_bytes())
            return "GET"
        return t.digest((box/job/"response.json").read_bytes())
    with patch("builtins.input",side_effect=issue): t.client("issue",job)
    (box/job).rename(box/("pc2-"+job))
    (box/("pc3-"+job)).rename(box/job)
    result=t.parse((t.EX/job/"response.json").read_bytes())
    for mode in ("missing","extra"):
        changed=dict(result["leaves"])
        if mode=="missing":changed.pop(next(k for k in changed if k!="CP"))
        else:changed["nod_"+"9"*26]=changed["CP"]
        wrong=t.canonical(dict(result,leaves=changed))
        fail(lambda:t.renewal(req,proof,wrong))
        with patch.object(t,"TRUST",pc2):fail(lambda:t.renewal(req,proof,wrong,pc3=True))
    bad=dict(body,nodes=dict(list(body["nodes"].items())[1:]))
    bad["serials"]=r.serials(bad)
    smaller=t.canonical(dict(request=bad,source=sign(r.SOURCE,bad,control)))
    fail(lambda:t.renewal(smaller,proof))
    with patch.object(t,"TRUST",pc2):fail(lambda:t.renewal(smaller,proof,pc3=True))
    if count==4:
        with patch.object(t,"warn") as warning:
            t.client("import",job)
            warning.assert_called_once()
        assert (box/job/"response.json").read_bytes()==(t.EX/job/"response.json").read_bytes()
        assert not (box/job/"backup-ledger.json").exists()
        fail(lambda:t.backup(job))
        print("key substituted for ledger refused without blocking transfer",flush=True)
        data=(box/job/"response.json").read_bytes()
        a,b=t.recovery.records(req,proof,data,issuer)
        name="issue-"+body["operation"]
        (pc2/"issuance/regular"/tenant/name).write_bytes(a[name])
        t.backup(job)
    else:t.client("import",job)
    assert (box/job/"backup-ledger.json").is_file()

    batch=t.digest(t.canonical([r.PURPOSE,t.digest(req),t.digest((box/job/"response.json").read_bytes())]))[:32]
    journal=state/"leaf-rotation-batch.json"
    with patch.object(t,"TRUST",pc2),patch.object(t,"EX",box):
        fail(lambda:t.recovery.latest(t,req,0,"0"*64))
        journal.write_bytes(t.canonical(dict(phase="switched",batchId=batch)))
        fail(lambda:t.recovery.finalize(t,state,job))
        journal.write_bytes(t.canonical(dict(phase="finalized",batchId=batch)))
        seq,sha=t.recovery.finalize(t,state,job)
        assert (seq,sha)==t.recovery.finalize(t,state,job)
        assert t.recovery.latest(t,req,seq,sha)==folder
        if count==4:
            import owner_custody
            assert t.recovery.active(t,state)==job
            (pc2/"layout-state").write_text(str(state))
            with patch("sys.argv",["owner_custody.py","close"]):owner_custody.main()
            lost=state/("renewal-"+uid()+".request")
            lost.write_bytes(req)
            fail(lambda:t.recovery.compare_local(t,folder,state))
            lost.rename(state/"isolated")
            print("lost pending detected against CP",flush=True)
            extra=uid()
            orphan=box/extra
            orphan.mkdir()
            alt=dict(body,operation=uid())
            alt["serials"]=r.serials(alt)
            ar=t.canonical(dict(request=alt,source=sign(r.SOURCE,alt,control)))
            (orphan/"request.json").write_bytes(ar)
            (orphan/"recovery-pending.json").write_bytes(t.canonical(dict(operation=alt["operation"],request=t.digest(ar))))
            fail(lambda:t.recovery.compare_local(t,folder,state))
            fail(lambda:t.recovery.finalize(t,state,job))
            orphan.rename(box/("orphan-"+extra))
            original=state/("renewal-"+body["operation"]+".request")
            original.write_bytes(smaller)
            fail(lambda:t.recovery.compare_local(t,folder,state))
            fail(lambda:t.recovery.finalize(t,state,job))
            original.write_bytes(req)
            assert (seq,sha)==t.recovery.finalize(t,state,job)
            print("orphan marker and same-count substitution refused, exact copy resumed",flush=True)

            with patch("sys.argv",["owner_custody.py","audit",str(seq),sha,"pc2","9"*64,"8"*64,t.digest(other)]):
                fail(owner_custody.main)
            assert not list((pub/"rescue").glob("*.release"))
            print("new key box refused before publication",flush=True)
            with patch("sys.argv",["owner_custody.py","audit",str(seq),sha,"pc2","9"*64,seal,t.digest(other)]),patch("builtins.input",return_value="EXPORT"),patch("sys.stdin.isatty",return_value=True):
                owner_custody.main()
            listed,=(pub/"rescue").glob("*.ledger")
            address=listed.stem
            with patch.object(t,"TRUST",pc5),patch.object(t,"EX",pc5/"issuance/exchange"):
                recovery.fetch(t,address,"pc2")
                fail(lambda:recovery.forward(t,address,"0"*64))
            with redirect_stdout(io.StringIO()) as log:
                recovery.allow(t,address,listed.stat().st_size,seal,len(locked))
            code=log.getvalue().split()[-1]
            with patch.object(t,"TRUST",pc5),patch.object(t,"EX",pc5/"issuance/exchange"):
                recovery.forward(t,address,code)
                fail(lambda:recovery.forward(t,address,code))
            out=pc2/"clean"
            targets={k:out/k/"encrypted.key" for k in sealed_keys}
            for item in targets.values():item.parent.mkdir(parents=True)
            _,public=catalog.decode(listed.read_bytes(),"pc2")
            for n in public:(out/n).parent.mkdir(parents=True,exist_ok=True)
            with patch.object(vault,"inputs",return_value=targets),patch.object(vault,"prompt",return_value=outer),patch.object(recovery,"directory",return_value=pub/"rescue"),patch.object(t,"TRUST",out):
                fail(lambda:recovery.recover(t,"pc2",code,address,seq,"f"*64))
                assert not any(v.exists() for v in targets.values())
                recovery.recover(t,"pc2",code,address,seq,sha)
                assert all(v.read_bytes()==sealed_keys[k] for k,v in targets.items())
                assert t.boot.verify_closure(out,tenant)[0]==owner_plan
                t.recovery.check(t,body,a)
                fail(lambda:recovery.recover(t,"pc2",code,address,seq,sha))
            with patch("sys.argv",["owner_custody.py","audit",str(seq),sha,"pc5","9"*64,seal,t.digest(other)]),patch("builtins.input",return_value="EXPORT"),patch("sys.stdin.isatty",return_value=True):
                owner_custody.main()
            second,=[v for v in (pub/"rescue").glob("*.ledger") if v!=listed]
            with patch.object(t,"TRUST",pc5),patch.object(t,"EX",pc5/"issuance/exchange"):
                recovery.fetch(t,second.stem,"pc5")
            _,docs=catalog.decode(second.read_bytes(),"pc5")
            assert "writer-operator/operator.pub" in docs and "approval-mode/writer-operator/operator.pub" in docs
            assert "issuance/regular/"+tenant+"/confirm-"+body["operation"]+".ack" in docs
            print("PC5 witness and two writer roles fetched",flush=True)
            for f in list(folder.glob("1.*")):f.rename(state/f.name)
            fail(lambda:t.recovery.latest(t,req,seq,sha))
            for f in list(state.glob("1.*")):f.rename(folder/f.name)
            def zero_release():
                with patch.object(t,"TRUST",pc5),patch.object(t,"EX",pc5/"issuance/exchange"),t.connection("node3") as (reader,writer):
                    t.send(writer,t.canonical(dict(mode="release",token=address)))
                    assert reader.read()==b""
            other_job=box/uid()
            other_job.mkdir()
            (other_job/"request.json").write_bytes(smaller)
            (other_job/"response.json").write_bytes((box/job/"response.json").read_bytes())
            old_batch=t.digest(t.canonical([r.PURPOSE,t.digest(smaller),t.digest((box/job/"response.json").read_bytes())]))[:32]
            journal.write_bytes(t.canonical(dict(phase="finalized",batchId=old_batch)))
            assert t.recovery.active(t,state)==other_job.name
            t.recovery.compare_local(t,folder,state)
            fail(zero_release)
            journal.write_bytes(t.canonical(dict(phase="finalized",batchId=batch)))
            print("different finalized exchange refused before any payload",flush=True)
            with patch("sys.argv",["owner_custody.py","freeze-before-key-change",tenant,t.digest((folder/"origin.json").read_bytes())]),patch("builtins.input",return_value="FREEZE"),patch("sys.stdin.isatty",return_value=True):
                owner_custody.main()
            with patch("sys.argv",["owner_custody.py","audit",str(seq),sha,"pc2","9"*64,seal,t.digest(other)]),patch("builtins.input",return_value="EXPORT"),patch("sys.stdin.isatty",return_value=True):
                fail(owner_custody.main)
            def after_freeze():
                with patch.object(t,"TRUST",pc5),patch.object(t,"EX",pc5/"issuance/exchange"),t.connection("node3") as (reader,writer):
                    t.send(writer,t.canonical(dict(mode="release",token=address)))
                    assert reader.read()==b""
            assert t.parse((pub/"rescue"/(address+".release")).read_bytes())["expires"]>time.time()
            fail(after_freeze)
            print("FREEZE denied unexpired release with zero payload and denied new audit",flush=True)
            print("entire generation loss refused, local closure verified and approved recovery delivered once",flush=True)
        fail(lambda:t.recovery.latest(t,req,seq-1,sha))
        fail(lambda:t.recovery.start(t,job,req))
        (folder/"1.approval").write_bytes(b"stale")
        fail(lambda:t.recovery.latest(t,req,seq,sha))
        print("pending, premature, old, replay and altered refused",flush=True)

    assert all((box/job/name).read_bytes()==(box/("pc2-"+job)/name).read_bytes() for name in t.NAMES)
    print(count,"members missing/extra/mismatched refused, all three public renewal files match",flush=True)


def main():
    os.umask(0o077)
    tenant=uid()
    root=Key.generate()
    owner=Key.generate()
    pw=secrets.token_hex(24)
    secret=key_pem(root,pw)
    Path("/root/synthetic.pk8").write_bytes(secret)
    plan=dict(purpose=init.DOMAIN[:-1].decode(),planId=uid(),tenant=tenant,epoch=uid(),database="fixture",
              systemIdentifier="99",inventorySha256="1"*64,backupSha256="2"*64,
              targets={s:dict(spki=init.pin(k.public_key()),count=1) for s,k in
                      (("root",root),("issuer",Key.generate()),("CP",Key.generate()))},
              expires=stamp(now()+timedelta(hours=1)))
    raw=t.canonical(plan)
    for trust in (pc2,pc5):
        pub=trust/"issuance"
        home=pub/"bootstrap"/tenant
        home.mkdir(parents=True)
        (pub/"exchange").mkdir()
        (pub/"bootstrap.pub").write_bytes(owner.public_key().public_bytes(fmt.Encoding.PEM,fmt.PublicFormat.SubjectPublicKeyInfo))
        for d in (pub,home):
            (d/"bootstrap.spki-sha256").write_text(init.pin(owner.public_key()))
        (home/"installation.json").write_bytes(raw)
        (home/"installation.sig").write_text(sign(init.DOMAIN,plan,owner))
        (home/"installation.sha256").write_text(t.digest(raw))
        assert (pub/"exchange").stat().st_mode & 0o777 == 0o700
    setup()
    child=pexpect.spawn(sys.executable,["-B",str(Path(__file__).resolve()),"pending",tenant],echo=False,
                        encoding="utf8",timeout=30)
    child.expect_exact("Key passphrase:")
    child.sendline(pw)
    child.expect_exact("then press Enter:")
    assert pw not in child.before
    t.TRUST=pc5
    t.EX=pc5/"issuance/exchange"
    path,=box.glob("*.json")
    token=path.stem
    packet=path.read_bytes()
    header=t.canonical(dict(mode="bootstrap",token=token))
    def ask():
        with t.connection("node2") as (source,sink):
            t.send(sink,header)
            return t.receive(source)
    def dropped():
        with t.connection("node2") as (source,sink):
            t.send(sink,header)
            assert t.receive(source)==packet
            print("one fixed connection awaiting reply",flush=True)
            sink.close()
            assert source.read()==b""
    fail(dropped)
    journal=pc2/"issuance/bootstrap"/tenant
    assert child.isalive() and not (journal/"0.used").exists()
    child.sendline("")
    child.expect_exact("then press Enter:")
    assert child.isalive() and path.read_bytes()==packet
    print("issuer waiting for same request after disconnect",flush=True)
    knownfile=pc5/"node2.known"
    saved=knownfile.read_bytes()
    knownfile.write_text("node2 "+" ".join(known("client.pub"))+"\n")
    fail(ask)
    knownfile.write_bytes(saved)
    print("wrong host key refused",flush=True)
    # Inspect the sender's stdout: no file payload may precede the refusal.
    def reject_source():
        def test():
            with t.connection("node2") as (source,sink):
                t.send(sink,header)
                assert source.read()==b""
        fail(test)
    savedfile=box/"fixture-original"
    path.rename(savedfile)
    path.symlink_to(savedfile)
    reject_source()
    path.unlink()
    os.link(savedfile,path)
    reject_source()
    path.unlink()
    path.write_bytes(secret)
    reject_source()
    path.unlink()
    path.write_bytes(b"x"*65537)
    reject_source()
    path.unlink()
    savedfile.rename(path)
    print("symlink hardlink renamed key and oversize refused with zero payload",flush=True)
    answer=acknowledge(pc5,tenant,t.parse(packet),owner).encode()
    ack=box/(token+".ack")
    ack.write_bytes(b"different")
    def conflict():
        with t.connection("node2") as (source,sink):
            t.send(sink,header)
            assert t.receive(source)==packet
            t.send(sink,answer)
            assert source.read()==b""
    fail(conflict)
    assert ack.read_bytes()==b"different" and not (journal/"0.used").exists()
    ack.rename(box/"preserved-conflict")
    print("existing different acknowledgement preserved",flush=True)
    def answer_input(prompt):
        if "SHA256" in prompt:return t.digest(packet)
        assert "SEND" in prompt and (t.EX/path.name).read_bytes()==packet
        assert acknowledge(pc5,tenant,t.parse(packet),owner).encode()==answer
        (t.EX/ack.name).write_bytes(answer)
        return "SEND"
    with patch("builtins.input",answer_input):
        t.client("bootstrap",token)
    assert ack.read_bytes()==answer and not (journal/"0.used").exists()
    child.sendline("")
    child.expect_exact("ISSUED ONCE")
    child.expect(pexpect.EOF)
    child.close()
    assert child.exitstatus==0 and (journal/"0.used").exists() and (journal/"0.result").exists()
    assert len(list(journal.glob("*.used")))==1
    print("same unsealed issuer completed exactly once after reconnect",flush=True)
    vault=t.vault
    sealed=pc2/"issuance/sealed"
    sealed.mkdir()
    outer=secrets.token_bytes(32)
    secret_key=key_pem(Key.generate(),secrets.token_hex(24))
    blob=vault.pack("pc2",tenant,dict(root=secret,issuer=secret_key),outer)
    assert vault.unpack(blob,"pc2",tenant,outer)==dict(root=secret,issuer=secret_key)
    def get_box(raw):
        label=t.digest(raw)
        (sealed/(label+".box")).write_bytes(raw)
        with t.connection("node2") as (src,dst):
            t.send(dst,t.canonical(dict(mode="sealed",token=label)))
            return t.receive(src)
    assert get_box(blob)==blob
    fail(lambda:get_box(secret))
    fail(lambda:get_box(t.canonical(dict(vault.header("pc2",tenant),blob=base64.b64encode(secret).decode()))))
    print("sealed copy through forced command only, renamed and encoded key rejected",flush=True)
    for count in (4,2,3,5):
        regular_test(owner,uid(),count)
        for home in list(box.iterdir()):
            if (home/"recovery-pending.json").exists():home.rename(box/("prior-"+home.name))



if __name__=="__main__":
    try:
        if len(sys.argv)==3:
            pending(sys.argv[2])
        else:
            main()
    except BaseException as exc:
        import traceback
        if isinstance(exc,subprocess.CalledProcessError):print("owner test",exc.returncode,[s for s in ["Permission denied","Connection refused","Connection reset","SyntaxError","ValueError","FileExistsError","Connection closed","Host key","NameError","FileNotFoundError"] if s.encode() in (exc.stderr or b"")])
        for frame in traceback.extract_tb(exc.__traceback__):
            print(Path(frame.filename).name,frame.lineno)
        sys.exit(type(exc).__name__)
