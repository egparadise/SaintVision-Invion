"""Two real offline ceremonies. Synthetic hosts reuse the signed receipt fixture."""
import os, sys, subprocess, json, time, signal, tarfile, secrets, re
from pathlib import Path
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import psycopg, pexpect
from psycopg import sql
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
import single_operator_db as fixture
from lan_pki import private_pem, pem, fingerprint
from node_transition_material import spki
from node_founding_legacy import snapshot, pins
import node_founding_enroll as e
import peer_policy_phase as peer

base=Path.cwd()
tmp=Path("/root/rehearsal")
state=tmp/"state"
normal=tmp/"normal"
src=base/"services/control-plane/src"
env=dict(os.environ,PYTHONPATH=os.pathsep.join(str(v) for v in (src,base/"deploy/lan",base/"tools")))
def put(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)
    return e._sha(data)

def install(db,ok):
    from install_transition_guards import install as setup
    from transition_operator_rights import operator_rights
    from package_normal_renewal import package
    ok("guards")
    secret=secrets.token_hex(24)
    role="fixture_ops"
    db.execute(sql.SQL("CREATE ROLE fixture_ops LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(secret)))
    db.execute("GRANT CREATE ON DATABASE rehearsal TO fixture_ops")
    setup(db,role)
    for q in operator_rights(role):
        db.execute(q)
    ok("package")
    tmp.mkdir()
    subprocess.run(["git","config","--global","--add","safe.directory",str(base)],check=True)
    package(base,tmp/"pilot.tar")
    with tarfile.open(tmp/"pilot.tar") as tar:
        tar.extractall(normal,filter="data")
    return psycopg.conninfo.make_conninfo(dbname="rehearsal",user=role,password=secret,host="127.0.0.1")

def exercise(db,runtime,keys,plan,kill,k,trust,cmd,wire,password,ok):
    import ssl,threading
    from http.server import BaseHTTPRequestHandler,HTTPServer
    from inv.tooling import NodePrincipal
    from inv.node_channels import provision_channel
    from node_fleet_preflight import source_nonce
    from node_authority import register
    from node_founding_approval import read_approval
    from rehearse import authority
    import lan_pilot as pilot
    op,tenant,epoch,person=(plan[v] for v in ("operation","tenant","epoch","requester"))
    chain=(k/"public/chain.pem").read_bytes()
    issuer=(None,x509.load_pem_x509_certificates(chain)[0])
    for role in ("control","signer"):
        put(state/(role+"-key.pem"),private_pem(keys[role]))
    put(state/"signer.pub",keys["signer"].public_key().public_bytes_raw())
    put(state/"admin.dsn",runtime.encode())
    put(trust/"login-ca.pem",pem(authority("root",320)[1]))
    ids={s:plan["members"][s]["id"] for s in e.SLOTS}
    hosts={s:"127.0.0."+s[-1] for s in e.SLOTS}
    def tx():
        c=psycopg.connect(runtime)
        fixture.tenant_scope(c,tenant)
        return c
    with tx() as c:
        rows=snapshot(c,tenant)
    def listener(slot):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                assert self.path == "/v1/heartbeats"
                assert e._sha(self.connection.getpeercert(binary_form=True)) == doc["controlCertificate"]
                nonce = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["nonce"]
                body = e._canon(
                    dict(
                        nonce=nonce,
                        tenantId=tenant,
                        nodeId=ids[slot],
                        recoveryEpoch=epoch,
                        profileVersion="fixture",
                        observedAt=pilot._utc_z(datetime.now(timezone.utc)),
                    )
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer((hosts[slot], 28443), Handler, bind_and_activate=False)
        server.allow_reuse_address=True
        server.server_bind()

        return server

    servers = {s: listener(s) for s in e.SLOTS}

    def start(slot):
        server = servers[slot]
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cf = tmp / (slot + ".pem")
        kf = tmp / (slot + ".key")
        put(cf, pem(leaves[slot]) + pem(issuer[1]))
        put(kf, private_pem(keys[slot]))
        ctx.load_cert_chain(cf, kf)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=chain.decode())
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.server_activate()
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()



    kbase=k
    def material(v, prior=None):
        src = trust / "founding" / op / "material"
        leaves = {k: x509.load_pem_x509_certificate((kbase/"public"/(op+"-"+("CP" if k=="control" else k)+".pem")).read_bytes()) for k in (*e.SLOTS, "control")}
        cp = leaves["control"]
        put(src / "control-cert.pem", pem(cp) + pem(issuer[1]))
        expiry = cp.not_valid_after_utc.isoformat().replace("+00:00", "Z")
        members = {}
        for s, n in ids.items():
            put(src / s / "node-cert.pem", pem(leaves[s]) + pem(issuer[1]))
            data = e._canon(
                dict(
                    version=v,
                    tenantId=tenant,
                    nodeId=n,
                    recoveryEpoch=epoch,
                    expiresAt=expiry,
                    clientFingerprints=[fingerprint(cp)],
                )
            )
            members[s] = dict(
                id=n,
                endpoint=f"https://{hosts[s]}:{servers[s].server_port}",
                policy=put(src / s / "peer-policy.json", data),
                leaf=fingerprint(leaves[s]),
                csr=plan["members"][s]["csr"],
                spki=spki(keys[s].public_key()),
                executable=put(trust / "executables" / s, b"node"),
                layout=dict(
                    directory="/config",
                    ca="client-ca.pem",
                    leaf="node-cert.pem",
                    policy="peer-policy.json",
                    policyDirectory="/state",
                ),
            )
        doc = dict(
            operation=op,
            tenant=tenant,
            epoch=epoch,
            approvalMode="single-operator",
            approvalModeVersion=1,
            purpose="saintvision/node-fleet-founding/v1" + ("/succeed" if prior else ""),
            predecessor=prior,
            legacy=pins(rows),
            provenanceDigest="a" * 64,
            searchDigest="b" * 64,
            backupDigest="c" * 64,
            restoreReceiptDigest="d" * 64,
            planDigest=e._sha(op.encode()),
            expires=(datetime.now(timezone.utc) + timedelta(minutes=120 if prior else 45)).isoformat(),
            members=members,
            serverIP="127.0.0.6",
            caDigest=put(src / "ca.pem", chain),
            controlCertificate=fingerprint(cp),
            controlExecutable=put(trust / "executables" / "cp", b"cp"),
            controlSpki=spki(keys["control"].public_key()),
            signerSpki=spki(keys["signer"].public_key()),
            renewal=dict(
                controlExpiry=expiry, nodeExpiries=dict.fromkeys(ids, expiry), overlapSeconds=14400
            ),
        )
        doc.update(requester=person, kill=[1, kill])
        home = src.parent
        report = put(home / "search.md", b"synthetic census")
        for name in ("search", "provenance", "backup", "restore"):
            data = (
                dict(
                    tenant=tenant,
                    epoch=epoch,
                    originalLedger="not-found",
                    completed=True,
                    reportDigest=report,
                )
                if name == "search"
                else dict(kind=name)
            )
            doc[("restoreReceipt" if name == "restore" else name) + "Digest"] = put(
                home / (name + ".json"), e._canon(data)
            )
        return doc, leaves


    doc,leaves=material(1)
    doc["renewal"]=plan["renewal"]
    doc["planDigest"]=e._sha(e._canon(plan))
    home=trust/"founding"/op
    target=home/"approval.json"
    raw=e._canon(doc)
    put(target,raw)
    ok("verify issued material")
    with tx() as c:
        read_approval(raw,b"{}",trust,conn=c)
        receipt=register(c,doc,raw,"founding-begin")
    ok("founding registered")
    wait=(datetime.fromisoformat(receipt["notBefore"])-datetime.now(timezone.utc)).total_seconds()
    assert 590<wait<610
    time.sleep(wait+1)
    ok("founding notBefore reached")
    fixture.approve_single(db,tenant,receipt["requestId"])
    def cli(action):
        ok(action)
        # As in pg_founding_crash, there is no external writer on the test host.
        bootstrap=("import node_writer_window as w;w.load_window=lambda *a:{};w.check_window=lambda *a:None;"
                   "import node_fleet_founding as f;f.main()")
        call=[sys.executable,"-c",bootstrap,action,"--approval",target,"--state",state,"--dsn-file",state/"admin.dsn"]
        r=subprocess.run(call,env=env,capture_output=True)
        if r.returncode:
            for f,n in re.findall(rb'File "[^"]*/([a-zA-Z0-9_]+\.py)", line (\d+)',r.stderr):
                ok(f.decode()+" "+n.decode())
            raise ValueError()
    for action in ("begin","enroll","resume","challenge"):
        cli(action)
    folder=state/"founding"/op
    def observe(where,nonce,version):
        for slot,entry in doc["members"].items():
            data = dict(
                schemaVersion="saintvision-node-peer-policy-floor:2",
                tenantId=tenant,
                nodeId=entry["id"],
                recoveryEpoch=epoch,
                nonce=nonce,
                observedAt=int(time.time()),
                certificateDER_SHA256=entry["leaf"],
                peerPolicyVersion=2*version-1,
                peerPolicySHA256=entry["policy"],
                floorSHA256="1" * 64,
                journalIdentitySHA256="2" * 64,
                journalUID=0,
                servingPID=1,
                servingProcessSHA256="3" * 64,
                servingExecutableSHA256=entry["executable"],
                plainServingProcess=True,
            )
            data["nodeSignature"] = keys[slot].sign(peer.DOMAIN + peer.floor_canonical(data)).hex()
            put(where / (entry["id"] + ".json"), e._canon(data))

    for slot in ids:
        start(slot)
    observe(folder/"observations",json.loads((folder/"challenge.json").read_bytes())["nonce"],1)
    cli("close")
    ok("founding closed")
    put(tmp/"revocations",b"[]")
    for slot,n in ids.items():
        put(tmp/"workers"/(n+".pem"),private_pem(keys[slot]))
    from recovery import once,canon
    prior=backup.snapshot(1,op,"0"*64)
    anchor=tmp/"independent-receipts"
    anchor.mkdir()
    regular=trust/"issuance/regular"/tenant
    put(regular/"ca.pem",chain)
    pilot_env=dict(os.environ,PYTHONPATH=str(src))
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import PublicFormat
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    bus=Path("/mnt/c/bus/private")
    operator,enable=[load_pem_private_key((bus/(n+".pk8")).read_bytes(),password[n].encode()) for n in ("operator","enable")]
    put(trust/"approval-mode/owner.pub",enable.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
    put(trust/"approval-mode/owner.spki-sha256",spki(enable.public_key()).encode())
    put(trust/"operator.pub",operator.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
    put(trust/"operator.spki-sha256",spki(operator.public_key()).encode())
    old_request=None
    for turn,version in (("one",1),("two",2)):
        if version==1:
            # Everything the recovery needs is prepared with the field tools before the first renewal.
            plan_sha=e._sha(e._canon(plan))
            assert (trust/"issuance/spent"/(plan_sha+"-CP")).is_file()
            (trust/"issuance/recovery"/tenant).mkdir(parents=True)
            (trust/"issuance/rescue").mkdir()
            put(trust/"issuance/founding-plan"/tenant,plan_sha.encode())
            put(trust/"layout-state",str(state).encode())
            put(trust/"issuance/renewal-ca.pem",chain)
            wire("ready",tenant=tenant,epoch=epoch,plan=plan_sha)
            wire("custody")
        once(anchor/(str(version)+".pending"),canon(dict(tenant=tenant,epoch=epoch,seq=version+1)))
        work=tmp/turn
        work.mkdir()
        span="14400" if version==1 else "21600"
        args=dict(RequestOverlap=span,ImportOverlap=span,Round="first" if version==1 else "regular",State=str(state),Work=str(work),Rev=str(tmp/"revocations"),
                  Seconds="172800" if version==1 else "518400",
                  **{"C"+s[-1]:str(k/(s+".csr")) for s in ids})
        def command(name,inputs,fail=False):
            ok(turn+" "+name)
            nonce=secrets.token_hex(32)
            obs=work/nonce
            observe(obs,source_nonce(nonce),version)
            r=subprocess.run(["bash","-ec",cmd[name]],env=dict(pilot_env,Obs=str(obs),Nonce=nonce,**inputs),
                             cwd=normal,capture_output=True)
            if fail:
                assert r.returncode!=0 and b"failed" in r.stderr
                ok("stale import refused")
                return
            if r.returncode:
                for tag in ("ImportError","ModuleNotFoundError","ValueError","PermissionError","OperationalError","TypeError","AttributeError","KeyError","NameError","FileNotFoundError","AssertionError","usage:"):
                    if tag.encode() in r.stderr:ok(tag.rstrip(":"))
                raise ValueError()
            return json.loads(r.stdout)
        if old_request:
            command("import",old_request,True)
        command("request",dict(args,ImportOverlap="3600"),True)
        info=command("request",args)
        raw=(work/"request.json").read_bytes()
        assert info["requestHash"]==e._sha(raw)
        pin=regular/"current.sha256"
        if version==1:put(pin,info["currentSHA256"].encode())
        import issuance_transfer as tr
        import owner_recovery as custody
        from owner_recovery import retired,latest
        token=info["operation"]
        slot=tr.EX/token
        slot.mkdir()
        put(slot/"request.json",raw)
        ledger_home=trust/"issuance/recovery"/tenant
        if version==1:
            assert (ledger_home/"origin.json").is_file()
        assert custody.note(tr,token,raw)==b"NOTED"
        assert json.loads(raw)["request"]["overlapSeconds"]==int(args["RequestOverlap"])
        ok(turn+" overlap "+args["RequestOverlap"])
        if version==2:
            wire("renew-two",job=token,digest=info["requestHash"],pin=info["currentSHA256"])
            wire("signed")
            approval,response=[(slot/n).read_bytes() for n in ("approval.json","response.json")]
            put(work/"approval.json",approval)
            put(work/"response.json",response)
        else:
            wire("renew-"+turn,request=raw.decode(),digest=info["requestHash"],pin=info["currentSHA256"],chain=chain.decode())
            packet=wire("proof-"+turn)
            approval=packet["proof"].encode()
            assert e._sha(approval)==packet["digest"]
            put(work/"approval.json",approval)
            ok(turn+" signed approval")
        def hashes(name,expected):
            out=subprocess.check_output(["bash","-ec",cmd[name]],env=dict(os.environ,Work=str(work)))
            assert [line.split()[0].decode() for line in out.splitlines()]==list(map(e._sha,expected))
            ok(turn+" "+name+" matched")
        def sign(stop=False):
            hashes("beforeSign",[raw,approval])
            child=pexpect.spawn("bash",["-ec",cmd["sign"]],env=dict(os.environ,Work=str(work)),encoding="utf8",echo=False,timeout=40)
            if stop or turn in ("fresh","two"):
                child.expect_exact("Key passphrase:")
                if stop:
                    os.killpg(os.getpgid(child.pid),signal.SIGKILL)
                    child.close()
                    assert child.signalstatus==signal.SIGKILL
                    return
                child.sendline(password["issuer"])
            child.expect(pexpect.EOF)
            out=child.before
            child.close()
            assert child.exitstatus==0 and "Renewal sign complete" in out
            assert e._sha((work/"response.json").read_bytes()) in out
        if turn=="one":
            sign(True)
            assert not (work/"response.json").exists()
            assert (regular/("issue-"+info["operation"])).exists()
            probe=pexpect.spawn("bash",["-ec",cmd["sign"]],env=dict(os.environ,Work=str(work)),encoding="utf8",echo=False,timeout=12)
            probe.expect(pexpect.EOF)
            probe.close()
            assert probe.exitstatus==1 and "Renewal stopped" in probe.before and "Key passphrase:" not in probe.before
            ok("spent request after kill refused")
            failed=(token,raw,approval,b"spent")
            turn="fresh"
            work=tmp/turn
            work.mkdir()
            args["Work"]=str(work)
            info=command("request",args)
            raw=(work/"request.json").read_bytes()
            assert info["requestHash"]==e._sha(raw)
            pin=regular/"current.sha256"
            if version==2:
                assert pin.read_text()!=info["currentSHA256"]
                pin.rename(regular/"first.sha256")
            assert pin.read_text()==info["currentSHA256"]
            token=info["operation"]
            slot=tr.EX/token
            slot.mkdir()
            put(slot/"request.json",raw)
            assert custody.note(tr,token,raw)==b"HOLD"
            ok("pending warning retry allowed")
            wire("renew-"+turn,request=raw.decode(),digest=info["requestHash"],pin=info["currentSHA256"],chain=chain.decode())
            packet=wire("proof-"+turn)
            approval=packet["proof"].encode()
            assert e._sha(approval)==packet["digest"]
            put(work/"approval.json",approval)
            ok(turn+" signed approval")

        if version==1:sign()
        response=(work/"response.json").read_bytes()
        assert json.loads(response)["requestHash"]==info["requestHash"]
        put(slot/"approval.json",approval)
        put(slot/"response.json",response)
        todo=custody.missing(tr,token,raw)
        if version==1:
            assert todo==[failed[0],token]
            custody.archive(tr,*failed,custody.live(tr,*failed[1:],"node2"))
            ok("spent history archived without reissue")
        else:assert todo==[token]
        if version==1:custody.archive(tr,token,raw,approval,response,custody.live(tr,raw,approval,response,"node2"))
        assert (slot/"backup-ledger.json").exists()
        try:custody.compare_local(tr,ledger_home,state)
        except ValueError:ok("unclosed history blocks recovery")
        else:raise AssertionError()
        hashes("beforeImport",[approval,response])
        command("import",dict(args,RequestOverlap="3600"),True)
        batch=command("import",args)
        assert batch["prepared"] and batch["nodeCount"]==5 and not batch["privateKeyTransferred"]
        assert command("import",args)["idempotentReplay"]
        ok(turn+" imported and replayed")
        old_request=args.copy()
        bundle=work/"batch"
        with tx() as c:
            for slot,n in ids.items():
                cert=x509.load_pem_x509_certificate((bundle/"nodes"/n/"node-cert.pem").read_bytes())
                provision_channel(c,NodePrincipal(tenant,n),epoch=epoch,endpoint=doc["members"][slot]["endpoint"],
                                  certificate_der=cert.public_bytes(Encoding.DER),expected_version=version)
        for server in servers.values():
            server.shutdown()
            server.server_close()
        r=subprocess.run([sys.executable,"-I",str(base/"tests/issuance_pair/retire_fixture.py"),str(tmp),str(folder),str(src),"retire",str(bundle)],input=private_pem(operator),capture_output=True)
        if r.returncode:
            for f,n in re.findall(rb'File "[^"]*/([a-zA-Z0-9_]+\.py)", line (\d+)',r.stderr):
                ok(f.decode()+" "+n.decode())
            raise ValueError()
        with tx() as c:
            assert c.execute("SELECT count(*) FROM sv_transition.closed_node_steps WHERE operation=%s AND channel_version=%s",(op,version+1)).fetchone()==(5,)
        seq,tip=custody.finalize(tr,state,token)
        assert seq==version+1 and latest(tr,raw,seq,tip)==ledger_home
        assert (seq,tip)==custody.finalize(tr,state,token)
        ok("actual retire matched ledger "+str(seq))
        if version==1:
            assert (ledger_home/"1.spent").is_file()
            first_tip=tip
        if version==2:
            try:latest(tr,raw,2,first_tip)
            except ValueError:ok("old receipt refused after recovery")
            else:raise AssertionError()
            removed=anchor/"detached"
            removed.mkdir()
            for f in list(ledger_home.glob("3.*")):
                f.rename(removed/f.name)
            try:latest(tr,raw,seq,tip)
            except ValueError:ok("entire latest cycle missing refused")
            else:raise AssertionError()
            for f in list(removed.glob("3.*")):
                f.rename(ledger_home/f.name)
            assert latest(tr,raw,seq,tip)==ledger_home
        ok(turn+" closed all five channel "+str(version+1))
        if version==1:
            wire("closed",seq=str(seq),tip=tip)
            wire("recovered")
            doc["controlCertificate"]=fingerprint(x509.load_pem_x509_certificate((state/"control-cert.pem").read_bytes()))
            for slot,n in ids.items():
                leaves[slot]=x509.load_pem_x509_certificate((bundle/"nodes"/n/"node-cert.pem").read_bytes())
                policy=(bundle/"nodes"/n/"peer-policy-final.json").read_bytes()
                doc["members"][slot].update(policy=e._sha(policy),leaf=fingerprint(leaves[slot]))
                servers[slot]=listener(slot)
                start(slot)
    wire("finished",seq=str(seq),tip=tip)
