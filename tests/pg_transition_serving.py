"""Real product CAS, recovery journal and registration guard in a disposable CI database."""
from datetime import datetime,timedelta,timezone
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
sys.path.insert(0,str(ROOT/"contracts/proposed/fleet5-node-ca-r3"))


@pytest.mark.skipif(not os.getenv("TRANSITION_FIXTURE_DSN"),reason="dedicated synthetic PostgreSQL required")
def test_serving_transition(tmp_path,monkeypatch,request):
    import psycopg
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.x509.oid import NameOID
    from node_transition_approval import DOMAIN,PURPOSE,digest
    from node_transition_material import spki
    import node_transition as adapter
    from node_transition import pilot
    from rehearse import authority

    dsn=os.environ["TRANSITION_FIXTURE_DSN"]
    state_path=tmp_path/"pilot"
    bundle=tmp_path/"batch"
    trust=tmp_path/"installed"
    state_path.mkdir()
    (trust/"executables").mkdir(parents=True)
    rawjson=pilot._canonical_json
    utc=pilot._utc_z
    now=datetime.now(timezone.utc).replace(microsecond=0)
    epoch,tenant,op=map(str,(uuid4(),uuid4(),uuid4()))
    import ssl
    import threading
    from http.server import BaseHTTPRequestHandler,HTTPServer
    listeners={}
    delayed = not os.getenv("TRANSITION_BREAK_STAGE")
    def listen(i,cert,key):
        nid=identity(i)
        class Probe(BaseHTTPRequestHandler):
            def do_POST(self):
                assert self.path=="/v1/heartbeats"
                assert digest(self.connection.getpeercert(binary_form=True))==doc["newControl"]
                nonce=json.loads(self.rfile.read(int(self.headers["Content-Length"])))["nonce"]
                body=rawjson(dict(nonce=nonce,tenantId=tenant,nodeId=nid,recoveryEpoch=epoch,
                                  profileVersion="fixture",observedAt=utc(datetime.now(timezone.utc))))
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.end_headers()
                self.wfile.write(body)
        server=HTTPServer((address(i),0),Probe,bind_and_activate=False)
        server.server_bind()
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cf=tmp_path/f"fixture-{i}.pem"; kf=tmp_path/f"fixture-{i}.key"
        cf.write_bytes(pilot.pem(cert)+pilot.pem(issuer[1])); kf.write_bytes(pilot.private_pem(key))
        ctx.load_cert_chain(cf,kf)
        ctx.verify_mode=ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=chain.decode())
        server.socket=ctx.wrap_socket(server.socket,server_side=True)
        def activate():
            server.server_activate()
            threading.Thread(target=server.serve_forever,daemon=True).start()
            request.addfinalizer(server.shutdown)
        request.addfinalizer(server.server_close)
        if i==5 and delayed:
            listeners[i]=activate
        else:
            activate()
        return server.server_port

    def identity(i): return "nod_"+str(i)*26
    def address(i): return f"127.0.0.{i}"
    nodes=[dict(nodeId=identity(i),nodeIP=address(i),nodePort=8443) for i in (2,3,4)]
    old=authority("old",20,expired=True)
    root=authority("next-root",320)
    issuer=authority("next-issuer",300,signer=root)
    chain=pilot.pem(issuer[1])+pilot.pem(root[1])
    old_chain=pilot.pem(old[1])
    (state_path/"ca.pem").write_bytes(old_chain)
    state=dict(tenantId=tenant,epoch=epoch,adminDSN=dsn,nodes=nodes,
               caMode="external-intermediate",caBundleSHA256=digest(old_chain))
    pilot.save(state_path,state)
    new_key=Ed25519PrivateKey.generate
    cpkey=new_key()
    prefix=f"spiffe://saintvision.ai/tenant/{tenant}/"
    def leaf(ca,key,role,ip=None,when=now):
        return pilot.issue(*ca,key.public_key(),prefix+role+"/epoch/"+epoch,address=ip,now=when,
                           valid_for=timedelta(hours=72,minutes=-5) if ca is issuer else None)
    oldtime=old[1].not_valid_before_utc+timedelta(hours=1)
    oldcp=leaf(old,cpkey,"control-plane",when=oldtime)
    newcp=leaf(issuer,cpkey,"control-plane")
    (state_path/"control-key.pem").write_bytes(pilot.private_pem(cpkey))
    (state_path/"control-key.pem").chmod(0o600)
    (state_path/"control-cert.pem").write_bytes(pilot.pem(oldcp))
    signer=new_key().public_key()
    (state_path/"signer.pub").write_bytes(signer.public_bytes_raw())
    operator=new_key()
    (trust/"operator.pub").write_bytes(operator.public_key().public_bytes(serialization.Encoding.PEM,
                                                                           serialization.PublicFormat.SubjectPublicKeyInfo))
    (trust/"operator.spki-sha256").write_text(spki(operator.public_key()))
    (trust/"login-ca.pem").write_bytes(pilot.pem(authority("other-role",90)[1]))
    from node_workspace_profile_digest import fingerprint
    scope = trust / "workspace-profiles" / tenant / epoch
    scope.mkdir(parents=True)
    profile = dict(version="synthetic", images=["sha256:" + "c"*64], executables=["/job"])
    source = scope / "synthetic-config.json"
    source.write_text(json.dumps({"workspace": {"profile": profile}}))
    (scope / "source.path").write_text(str(source))
    (scope / "baseline.sha256").write_text(fingerprint(dict(default=profile, destinations=[])))
    # An actual disposable Docker process has exited. Pin daemon-owned lifecycle metadata.
    from node_writer_window import PURPOSE as WINDOW_PURPOSE, inspect_stopped
    fixture_writer = "fixture-writer-"+uuid4().hex
    writer_login = "fixture_writer_"+uuid4().hex
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute(psycopg.sql.SQL("CREATE ROLE {} LOGIN").format(psycopg.sql.Identifier(writer_login)))
    subprocess.run(["docker","create","--name",fixture_writer,"--entrypoint","/bin/true","postgres:16"],
                   capture_output=True,check=True)
    request.addfinalizer(lambda: subprocess.run(["docker","rm","-f",fixture_writer],capture_output=True,check=True))
    subprocess.run(["docker","start","--attach",fixture_writer],capture_output=True,check=True)
    window_path = trust / "writer-windows" / tenant / epoch
    window_path.mkdir(parents=True)
    evidence = rawjson(dict(purpose=WINDOW_PURPOSE, tenant=tenant, epoch=epoch,
                            expires=utc(now+timedelta(hours=4)), writers={fixture_writer:inspect_stopped(fixture_writer)},
                            logins=[writer_login]))
    (window_path/"stopped.json").write_bytes(evidence)
    (window_path/"stopped.sig").write_bytes(operator.sign(WINDOW_PURPOSE.encode()+b"\0"+evidence))

    roles=["cp"]+["node"+str(i) for i in range(1,6)]
    binary=Path(os.environ["TRANSITION_FIXTURE_BINARY"]).resolve()
    for role in roles: shutil.copyfile(binary,trust/"executables"/role)
    doc=dict(deviceFiles={"node"+str(i):dict(directory="/config",ca="client-ca.pem",leaf="node-cert.pem",policy="peer-policy.json") for i in range(1,6)},purpose=PURPOSE,operation=op,tenant=tenant,epoch=epoch,expires=utc(now+timedelta(hours=1)),
             oldChain=digest(old_chain),newChain=digest(chain),oldControl=pilot.fingerprint(oldcp),
             newControl=pilot.fingerprint(newcp),policySigner=spki(signer),nodes={},enrollments={},
             executables={r:digest((trust/"executables"/r).read_bytes()) for r in roles})
    rotation=uuid4().hex
    common=dict(tenantId=tenant,recoveryEpoch=epoch,createdAt=utc(now),overlapExpiresAt=utc(now+timedelta(hours=2)),
                certificateNotAfter=utc(newcp.not_valid_after_utc),currentControlCertificateSHA256=doc["oldControl"],
                nextControlCertificateSHA256=doc["newControl"],caBundleSHA256=digest(chain))
    batch=dict(common,schemaVersion=pilot.BATCH_ROTATION_SCHEMA,batchId=rotation,nodes=[])
    commands={}
    receipts={}
    enrollments={}
    with psycopg.connect(dsn,autocommit=True) as conn:
        from pg_full_schema import upgrade
        upgrade(dsn)
        from install_transition_guards import install, install_kill_reader
        if os.getenv("TRANSITION_BREAK_STAGE"):
            conn.execute((ROOT/"deploy/lan/transition/ledger.sql").read_text(encoding="utf-8-sig"))
            conn.execute((ROOT/"deploy/lan/transition/registration_guard.sql").read_text(encoding="utf-8-sig"))
            from node_first_record_install import install as install_first_record
            with conn.transaction():
                install_first_record(conn,conn.info.user)
                install_kill_reader(conn,conn.info.user)
        else:
            conn.execute("CREATE ROLE transition_owner LOGIN NOINHERIT PASSWORD 'fixture' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS")
            conn.execute(psycopg.sql.SQL("GRANT CREATE ON DATABASE {} TO transition_owner").format(
                psycopg.sql.Identifier(conn.info.dbname)))
            install(conn,"transition_owner")
            assert conn.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton").fetchone() == ("transition_owner",)
        conn.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
        conn.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s)",(epoch,))
        for i in range(1,6):
            key=new_key()
            nid=identity(i)
            role="node"+str(i)
            newleaf=leaf(issuer,key,"node/"+nid,address(i))
            port=listen(i,newleaf,key)
            if i in (2,3,4):
                nodes[i-2]["nodePort"]=port
            after=pilot.fingerprint(newleaf)
            if i in (1,5):
                csr=(x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,nid)]))
                     .sign(key,None).public_bytes(serialization.Encoding.PEM))
                csrfile=tmp_path/(role+".csr")
                csrfile.write_bytes(csr)
                leaffile=tmp_path/(role+".pem")
                leaffile.write_bytes(pilot.pem(newleaf))
                enrollments[role]=dict(slot=role,csr=csrfile,leaf=leaffile,output=tmp_path/(role+".delivery"))
                doc["enrollments"][role]=dict(id=nid,before=None,version=0,nextVersion=1,csr=digest(csr),leaf=after,endpoint=f"https://{address(i)}:{port}")
                continue
            node=pilot.node_by_id(state,nid)
            oldleaf=leaf(old,key,"node/"+nid,address(i),oldtime)
            before=pilot.fingerprint(oldleaf)
            adapter.register_offline_pilot_node(conn,dict(tenantId=tenant,epoch=epoch,nodeId=nid))
            conn.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,"
                         "certificate_not_after,enabled) VALUES(%s,%s,%s,1,%s,%s,%s,true)",
                         (tenant,nid,epoch,f"https://{address(i)}:{port}",before,oldleaf.not_valid_after_utc))
            pilot.node_certificate_path(state_path,state,node).write_bytes(pilot.pem(oldleaf))
            policy=dict(tenantId=tenant,nodeId=nid,recoveryEpoch=epoch,version=1,expiresAt=utc(oldleaf.not_valid_after_utc),
                        clientFingerprints=[doc["oldControl"]])
            pilot.node_policy_path(state_path,state,node).write_bytes(rawjson(policy))
            final=dict(policy,version=2,expiresAt=common["certificateNotAfter"],clientFingerprints=[doc["newControl"]])
            material={"ca.pem":chain,"node-cert.pem":pilot.pem(newleaf)+pilot.pem(issuer[1]),
                      "control-cert.pem":pilot.pem(newcp)+pilot.pem(issuer[1]),"peer-policy-final.json":rawjson(final),
                      "peer-policy-overlap.json":rawjson(dict(final,expiresAt=common["overlapExpiresAt"]))}
            doc["nodes"][role]=dict(id=nid,before=before,after=after,version=1,nextVersion=2,floor=1,nextPolicy=2,
                                    policy=digest(material["peer-policy-final.json"]))
            path=bundle/"nodes"/nid
            path.mkdir(parents=True)
            for name,data in material.items(): (path/name).write_bytes(data)
            proposal=dict(common,schemaVersion=pilot.ROTATION_SCHEMA,rotationId=rotation,nodeId=nid,nodeIP=address(i),
                          currentChannelVersion=1,targetChannelVersion=2,currentNodeCertificateSHA256=before,
                          nextNodeCertificateSHA256=after,files={k:digest(v) for k,v in material.items()})
            raw=rawjson(proposal)
            (path/"rotation.json").write_bytes(raw)
            batch["nodes"].append(dict(nodeId=nid,bundlePath="nodes/"+nid,proposalDigest=digest(raw),
                                       currentChannelVersion=1,targetChannelVersion=2,nextNodeCertificateSHA256=after))
            active=tmp_path/("active-"+role)
            active.mkdir()
            for name,payload in (("client-ca.pem",old_chain),("node-cert.pem",pilot.pem(oldleaf)),
                                 ("peer-policy.json",rawjson(policy)),("node-key.pem",pilot.private_pem(key))):
                (active/name).write_bytes(payload)
    if not os.getenv("TRANSITION_BREAK_STAGE"):
        # Run the adapter with a restricted operations owner; fixture setup and
        # external assertions use the disposable service administrator.
        with psycopg.connect(dsn,autocommit=True) as conn:
            conn.execute("GRANT USAGE ON SCHEMA inv TO transition_owner")
            conn.execute("GRANT pg_read_all_stats TO transition_owner WITH INHERIT TRUE, SET FALSE")
            for table, columns in {
                "resources": "tenant_id,resource_id,node_id",
                "resource_leases": "tenant_id,resource_id,released_at",
                "tool_claims": "tenant_id,project_id,run_id,node_id,command_id,claim_id",
                "node_stop_receipts": "tenant_id,command_id,claim_id",
                "execution_deliveries": "tenant_id,node_id,phase",
                "runs": "tenant_id,project_id,run_id,state",
            }.items():
                conn.execute(f"GRANT SELECT ({columns}) ON inv.{table} TO transition_owner")
            conn.execute("GRANT SELECT,INSERT,UPDATE ON inv.nodes,inv.node_channels TO transition_owner")
            # Same two insertion columns used by the installed containment_seed trigger.
            conn.execute("GRANT INSERT(tenant_id,node_id) ON inv.node_controls TO transition_owner")
            conn.execute("GRANT SELECT,UPDATE(singleton) ON inv.control_epoch TO transition_owner")
            conn.execute("GRANT INSERT ON inv.node_channel_audit TO transition_owner")
            conn.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA inv TO transition_owner")
        state["adminDSN"]=dsn.replace("//postgres:", "//transition_owner:")
    pilot.save(state_path,state)
    from node_transition_pack import pack
    material=tmp_path/"approved-public-material"
    material.mkdir()
    (material/"ca.pem").write_bytes(chain)
    (material/"control-cert.pem").write_bytes(pilot.pem(newcp)+pilot.pem(issuer[1]))
    for row in doc["nodes"].values():
        nid=row["id"]
        shutil.copyfile(bundle/"nodes"/nid/"node-cert.pem",material/(nid+".pem"))
    if delayed:
        deferred_pins = doc["enrollments"]["node5"].copy()
        doc["enrollments"]["node5"].update(csr=None, leaf=None)
    draft=tmp_path/"draft"
    draft.write_bytes(rawjson(doc))
    bundle=tmp_path/"assembled"
    if os.getenv("TRANSITION_BREAK_STAGE")=="stage3" and os.getenv("TRANSITION_BREAK_BOUNDARY")=="database":
        import node_transition_pack
        class EarlyPreparation(datetime):
            @classmethod
            def now(cls,tz):
                return datetime.now(tz)-timedelta(hours=4)+timedelta(seconds=45)
        with monkeypatch.context() as patch:
            patch.setattr(node_transition_pack,"datetime",EarlyPreparation)
            pack(state_path,material,draft,bundle)
    else:
        pack(state_path,material,draft,bundle)
    doc=json.loads((bundle/"unsigned-approval.json").read_bytes())
    approval=tmp_path/"approval"
    signature=tmp_path/"signature"
    initial_interruption = (os.getenv("TRANSITION_BREAK_STAGE"),os.getenv("TRANSITION_BREAK_BOUNDARY")) == ("begin","before")
    if initial_interruption:
        doc["expires"] = utc(datetime.now(timezone.utc)+timedelta(seconds=90))
    approval.write_bytes(rawjson(doc)); signature.write_bytes(operator.sign(DOMAIN+approval.read_bytes()))
    from five_fleet_containment import change_gate
    change_gate(dsn,tenant,epoch,"kill")
    if not os.getenv("TRANSITION_BREAK_STAGE"):
        from node_writer_window import approved_kill
        with psycopg.connect(state["adminDSN"]) as reader, psycopg.connect(dsn) as independent:
            reader.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            assert not reader.execute(
                "SELECT has_any_column_privilege(current_user,'inv.tenant_controls','UPDATE')"
            ).fetchone()[0]
            assert reader.execute("SELECT pg_has_role(current_user,'pg_read_all_stats','USAGE'), "
                                  "pg_has_role(current_user,'pg_read_all_stats','SET')").fetchone() == (True,False)
            assert approved_kill(reader, tenant, epoch)[0] > 0
            with pytest.raises(psycopg.errors.LockNotAvailable):
                independent.execute("SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE NOWAIT", (tenant,))
    from pg_serving_admission import first_record
    first_record(tmp_path,doc,dsn,approval,signature,trust,operator)
    for role,row in doc["nodes"].items():
        active=tmp_path/("active-"+role)
        deployment=bundle/"nodes"/row["id"]
        (deployment/"approval.json").write_bytes(approval.read_bytes())
        (deployment/"approval.sig").write_bytes(signature.read_bytes())
        journal=tmp_path/("journal-"+role)
        journal.mkdir()
        command=["docker","run","--rm","--network","none","--user",f"{os.getuid()}:{os.getgid()}",
                 "-v",str(binary)+":/inv-node:ro","-v",str(trust)+":/etc/saintvision/node-transition-approval:ro",
                 "-v",str(active)+":/config:ro","-v",str(deployment)+":/proposal:ro","-v",str(journal)+":/journal",
                 "alpine:3.21","/inv-node","--transition-role",role,"--node",row["id"],"--tenant",tenant,
                 "--epoch",epoch,"--state","/journal","--client-ca","/config/client-ca.pem","--tls-cert","/config/node-cert.pem",
                 "--tls-key","/config/node-key.pem","--peer-policy","/config/peer-policy.json"]
        commands[role]=command
        subprocess.run(command+["--verify-transition","/proposal"],check=True)
        subprocess.run(command+["--verify-transition","/proposal"],check=True)  # exact claim replay
        for dest,src in (("client-ca.pem","ca.pem"),("node-cert.pem","node-cert.pem"),("peer-policy.json","peer-policy-final.json")):
            shutil.copyfile(deployment/src,active/dest)
        receipt=tmp_path/(role+".receipt")
        receipt.write_bytes(subprocess.check_output(command+["--transition-receipt","/proposal"]))
        receipts[role]=receipt
    # Only filesystem ownership is injected. Signature, material, CAS, receipts and DB access are real.
    # The disposable fixture roots live under pytest's temporary directory.
    monkeypatch.setattr("node_transition_approval.secure",lambda path:path)
    monkeypatch.setattr("node_fixed_backup.secure",lambda path:path)
    monkeypatch.setattr(adapter,"secure",lambda path:path)
    monkeypatch.setattr(adapter,"TRUST",trust)
    def run(action,bundle_override=None,**options):
        adapter.execute(SimpleNamespace(state=state_path,bundle=bundle_override or bundle,approval=approval,signature=signature,
                                        action=action,**options))
    if os.getenv("TRANSITION_BREAK_STAGE"):
        from transition_interruptions import run_matrix_case
        run_matrix_case(adapter, pilot, run, doc, tmp_path, state_path, trust, bundle, receipts,
                        enrollments, commands, approval, signature, operator, dsn, monkeypatch)
        return
    login_certificate = trust/"login-ca.pem"
    independent_login = login_certificate.read_bytes()
    for reused in (issuer[1],root[1],old[1]):
        login_certificate.write_bytes(pilot.pem(reused))
        with pytest.raises(ValueError,match="trust roles overlap"): run("begin")
    login_certificate.write_bytes(independent_login)
    # Both a separate administrator and a second connection by the maintenance
    # login must block admission even though neither is a listed writer.
    for connection in (dsn,state["adminDSN"]):
        with psycopg.connect(connection):
            with pytest.raises(ValueError, match="database session exists"):
                run("begin")
    evidence_path = window_path / "stopped.json"
    evidence_path.write_bytes(evidence + b" ")
    from cryptography.exceptions import InvalidSignature
    with pytest.raises(InvalidSignature):
        run("begin")
    evidence_path.write_bytes(evidence)
    run("begin")
    with pytest.raises(ValueError,match="consumed"): run("begin")
    lockfile=state_path/"leaf-rotation.lock"
    lockfile.write_text("unrelated lock")
    with pytest.raises(ValueError,match="another writer"): run("prepare")
    lockfile.unlink()
    # Simulate an unlinked process that held the legacy lock path at exit.
    lockfile.write_text("node-transition/v1 "+op+"\n")
    run("prepare")
    with psycopg.connect(dsn,autocommit=True) as other:
        with pytest.raises(psycopg.Error,match="reserved"):
            adapter.register_offline_pilot_node(other,dict(tenantId=tenant,epoch=epoch,nodeId=identity(1)))
        other.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp(),status='online' WHERE node_id=%s",(identity(2),))
        for statement in ("UPDATE inv.nodes SET node_id=%s WHERE node_id=%s",
                          "UPDATE inv.nodes SET recovery_epoch=%s WHERE node_id=%s"):
            value = identity(1) if "SET node_id" in statement else str(uuid4())
            with pytest.raises(psycopg.Error,match="reserved"):
                other.execute(statement,(value,identity(2)))
        with pytest.raises(psycopg.Error,match="reserved"):
            other.execute("DELETE FROM inv.nodes WHERE node_id=%s",(identity(2),))
    with pytest.raises(ValueError,match="stage"): run("commit",output=tmp_path/"output")
    with monkeypatch.context() as patch:
        def interrupt(*args,**kwargs): raise RuntimeError("interrupted after CAS")
        patch.setattr(pilot,"_write_batch_journal",interrupt)
        with pytest.raises(RuntimeError): run("stage",node_receipt=receipts["node2"])
    for receipt in receipts.values(): run("stage",node_receipt=receipt)
    run("commit",output=tmp_path/"output")
    assert (state_path/"ca.pem").read_bytes()==chain
    run("enroll", **enrollments["node1"])
    with pytest.raises(ValueError, match="publication incomplete"):
        run("complete")
    with pytest.raises(ValueError, match="awaits a signed credential binding"):
        run("enroll", **enrollments["node5"])
    def heartbeat_four():
        with psycopg.connect(dsn) as conn:
            rows = conn.execute("SELECT node_id,version,endpoint,certificate_sha256 FROM inv.node_channels "
                                "WHERE tenant_id=%s AND enabled ORDER BY node_id",(tenant,)).fetchall()
        assert {r[0] for r in rows} == {identity(i) for i in (1,2,3,4)}
        client = pilot.NodeTLSClient(**pilot.tls(state_path))
        for node, version, endpoint, pin in rows:
            adapter.verify_peer(client,doc,node,version,endpoint,pin)
    heartbeat_four()
    from node_transition_approval import read_approval
    from node_transition_succession import checkpoint
    later = datetime.fromisoformat(doc["expires"]) + timedelta(seconds=1)
    monkeypatch.setattr(adapter,"read_approval",lambda *a,**kw: read_approval(*a,now=later,**kw))
    with pytest.raises(ValueError,match="expired approval"):
        run("enroll", **enrollments["node5"])
    heartbeat_four()
    successor = json.loads(approval.read_bytes())
    successor.update(operation=str(uuid4()), expires=utc(later+timedelta(hours=1)))
    successor["enrollments"]["node5"] = deferred_pins
    # No PC5 mount or installed container exists during the handover.
    mounts=[]
    try:
        for slot in ("node1","node2","node3","node4"):
            source=tmp_path/("active-"+slot)
            source.mkdir(exist_ok=True)
            mount=trust/"device-views"/slot
            mount.mkdir(parents=True)
            subprocess.run(["sudo","mount","--bind",source,mount],check=True)
            mounts.append(mount)
            subprocess.run(["sudo","mount","-o","remount,bind,ro",mount],check=True)
        current=pilot.load(state_path)
        with psycopg.connect(dsn) as conn:
            successor["succession"]=checkpoint(conn,successor,op,current,adapter.inventory(state_path,current),trust/"device-views")
        approval.write_bytes(rawjson(successor))
        signature.write_bytes(operator.sign(DOMAIN+approval.read_bytes()))
        run("supersede")
        heartbeat_four()
        listeners[5]()
        run("enroll", **enrollments["node5"])
    finally:
        for mount in reversed(mounts):
            subprocess.run(["sudo","umount",mount],check=True)
    run("complete")
    with pytest.raises(ValueError,match="matching"): run("complete")
    with psycopg.connect(dsn,autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM inv.node_channel_audit WHERE tenant_id=%s",(tenant,)).fetchone()==(5,)
        assert conn.execute("SELECT count(*) FROM inv.node_channels WHERE tenant_id=%s AND version=2",(tenant,)).fetchone()==(3,)
        assert conn.execute("SELECT public_files->>'ca' FROM sv_transition.preimages WHERE operation=%s",(op,)).fetchone()[0]
    from transition_running_renewal import run_cycle
    run_cycle(tmp_path,pilot,Path(os.environ["TRANSITION_OLD_BINARY"]),binary,tenant,epoch,identity(2),
              signer,new_key(),cpkey,issuer,chain)

def test_installed_workspace_profile_filters_and_stops_on_drift(tmp_path, capsys):
    from node_workspace_profile_digest import check_installed, fingerprint
    tenant, epoch = str(uuid4()), str(uuid4())
    scope = tmp_path / "workspace-profiles" / tenant / epoch
    scope.mkdir(parents=True)
    profile = dict(version="synthetic", images=["sha256:" + "b"*64], executables=["/job"])
    config = {"workspace": {"profile": profile, "destinations": [{"profile": dict(profile)}]},
              "unrelated": "synthetic-projection-sentinel"}
    source = tmp_path / "fixture.json"
    source.write_text(json.dumps(config))
    (scope / "source.path").write_text(str(source))
    expected = fingerprint({"default": profile, "destinations": [profile]})
    (scope / "baseline.sha256").write_text(expected)
    def verify():
        return check_installed(tmp_path, tenant, epoch, protect=lambda path: path)
    assert verify() == expected
    config["unrelated"] += "-changed"
    source.write_text(json.dumps(config))
    assert verify() == expected
    config["workspace"]["destinations"][0]["profile"]["allow_terminal"] = True
    source.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="stop transition"):
        verify()
    source.write_text("{")
    with pytest.raises(ValueError, match="stop transition"):
        verify()
    output = capsys.readouterr()
    assert "synthetic-projection-sentinel" not in output.out + output.err
