"""Run only on a dedicated migrated and freshly guard-installed PostgreSQL fixture."""
import os
import sys
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"tools"))
import node_fleet_founding as fleet
import node_founding_approval as approval
from node_founding_approval import canonical, digest, PURPOSE
from node_founding_legacy import snapshot, pins, verified_legacy_ids


def uid():
    return str(uuid4())


def h(i):
    return digest(str(i).encode())


def node(i):
    return "nod_"+str(i).zfill(26)


def member(i):
    return dict(id=node(i),endpoint=f"https://192.0.2.{i}:443",csr=h(i),spki=h(i+10),leaf=h(i+20),
                policy=h(i+30),executable=h(i+40),layout=dict(directory="/config",ca="ca",leaf="cert",policy="policy"))


def keys(trust, monkeypatch):
    import node_overlap_authorization as votes
    import node_requester_identity as requests
    monkeypatch.setattr(votes, "secure", lambda path:path)
    monkeypatch.setattr(requests, "secure", lambda path:path)
    people = {}
    for i in range(3):
        person = uid()
        directory = trust/("requesters" if not i else "overlap-approvers")/person
        directory.mkdir(parents=True)
        key = Ed25519PrivateKey.generate()
        people[person] = key
        prefix = "approver" if i else "requester"
        pub = key.public_key()
        fmt = serialization.PublicFormat.SubjectPublicKeyInfo
        (directory/(prefix+".pub")).write_bytes(pub.public_bytes(serialization.Encoding.PEM,fmt))
        (directory/(prefix+".spki-sha256")).write_text(digest(pub.public_bytes(serialization.Encoding.DER,fmt)))
        (directory/"custody").write_text("offline-independent")
    return people


def signed(doc, people):
    raw = canonical(doc)
    purpose = doc["purpose"].encode()
    return raw, canonical(dict(requester=people[doc["requester"]].sign(purpose+b"/request\0"+raw).hex(),
                               approvals={person:k.sign(purpose+b"/approve\0"+raw).hex()
                                          for person,k in people.items() if person != doc["requester"]}))


def materials(doc, root):
    home = root/"founding"/doc["operation"]
    home.mkdir(parents=True)
    expiry = "2031-01-01T00:00:00Z"
    doc["renewal"] = dict(controlExpiry=expiry,nodeExpiries={s:expiry for s in doc["members"]})
    (home/"search.md").write_bytes(b"synthetic census")
    for name in ("search","provenance","backup","restore"):
        data = canonical(dict(tenant=doc["tenant"],epoch=doc["epoch"],originalLedger="not-found",
                              completed=True,reportDigest=digest(b"synthetic census"))) if name=="search" else canonical(dict(kind=name))
        (home/(name+".json")).write_bytes(data)
        doc[("restoreReceipt" if name=="restore" else name)+"Digest"] = digest(data)
    for slot,row in doc["members"].items():
        path = home/"material"/slot/"peer-policy.json"
        path.parent.mkdir(parents=True)
        data = canonical(dict(tenantId=doc["tenant"],nodeId=row["id"],version=1,recoveryEpoch=doc["epoch"],
                              expiresAt=expiry,clientFingerprints=[doc["controlCertificate"]]))
        path.write_bytes(data)
        row["policy"] = digest(data)
    return home


def windows_lock_fixture(monkeypatch):
    """Exercise the POSIX marker code with a native byte lock on Windows."""
    if os.name != "nt":
        return
    import msvcrt
    from types import SimpleNamespace
    from contextlib import contextmanager
    import node_transition as transition
    def exclusive(fd, mode):
        msvcrt.locking(fd.fileno(),msvcrt.LK_NBLCK,1)
    monkeypatch.setitem(sys.modules,"fcntl",SimpleNamespace(LOCK_EX=2,LOCK_NB=4,flock=exclusive))
    original = transition.transition_lock
    unlink = Path.unlink

    @contextmanager
    def locked(target, **kw):
        deferred = []
        def remove(path, *args, **kwargs):
            if path == target:
                deferred.append(path)
            else:
                unlink(path,*args,**kwargs)
        try:
            with monkeypatch.context() as patch:
                patch.setattr(Path,"unlink",remove)
                with original(target,**kw):
                    yield
        finally:
            for path in deferred:
                unlink(path)
    monkeypatch.setattr(transition,"transition_lock",locked)


def leave_lock(marker,identity):
    import subprocess
    crash = subprocess.run([sys.executable,"-c", """
import os, sys, pytest
from pathlib import Path
from pg_fleet_founding import windows_lock_fixture
windows_lock_fixture(pytest.MonkeyPatch())
from node_transition import transition_lock
with transition_lock(Path(sys.argv[1]),operation_id=sys.argv[2]):
    os._exit(27)
""",str(marker),identity],cwd=ROOT/"tests",timeout=30)
    assert crash.returncode == 27 and marker.read_bytes() == ("node-transition/v1 "+identity+"\n").encode()


def test_found_disposable(tmp_path, monkeypatch):
    dsn = os.environ["FOUNDING_TEST_DSN"]
    tenant, epoch, op, kill, req = (uid() for _ in range(5))
    people = keys(tmp_path,monkeypatch)
    from contextlib import ExitStack
    windows_lock_fixture(monkeypatch)
    monkeypatch.setattr(approval,"secure",lambda p:p)
    # This suite exercises PG and real approval signatures, not signer storage, Docker or issuance.
    monkeypatch.setattr(approval, "check_material", lambda *args:None)
    monkeypatch.setattr(fleet, "load_window", lambda *args:{})
    monkeypatch.setattr(fleet, "check_window", lambda *args:None)
    with psycopg.connect(dsn,autocommit=True) as db:
        assert db.info.dbname == "founding_fixture" and db.info.host == "127.0.0.1"
        rights = (ROOT/"deploy/lan/transition/SUCCESSION.md").read_text("utf-8").split(
            "-- transition operator rights")[1].split("```")[0]
        db.execute(rights.replace(':"operator"', 'founding_ops'))
        db.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
        db.execute("INSERT INTO inv.tenants VALUES(%s,'sample')",(tenant,))
        db.execute("UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s",(tenant,))
        db.execute("SELECT set_config('inv.tenant_id',%s,false)",(tenant,))
        for i in range(6,9):
            db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                       (tenant,node(i),epoch))
            if i == 8:
                continue
            db.execute("""INSERT INTO inv.node_channels
              (tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled)
              VALUES(%s,%s,%s,1,'https://192.0.2.6:443',%s,now()-interval '3 days',%s)""",
                       (tenant,node(i),epoch,h(i),i==6))
            db.execute("""INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256)
                         VALUES(%s,%s,1,'provision',%s)""",(tenant,node(i),h(i)))
        db.execute("INSERT INTO inv.resources VALUES(%s,%s,%s,'cpu',10,10)",(tenant,"res_"+"9"*26,node(6)))
        db.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",(tenant,"prj_"+"9"*26))
        db.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                   (tenant,"prj_"+"9"*26,node(6)))
        with psycopg.connect(dsn,user="founding_ops") as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
            with pytest.raises(ValueError,match="kill"):
                from node_writer_window import approved_kill
                approved_kill(conn,tenant,epoch)
        db.execute("""INSERT INTO inv.containment_requests
            (tenant_id,operation,key,request_id,subject_id,reason_code,request_hash,response)
            VALUES(%s,'kill','test',%s,'req','maintenance',%s,jsonb_build_object('approvalId',%s::text))""",
            (tenant,req,h(0),kill))
        db.execute("""INSERT INTO inv.containment_approvals
            (tenant_id,approval_id,key,requester_id,requester_person_id,operation,expected_version,gate_version,
             recovery_epoch,reason_code,content_digest,request_hash,status,expires_at,consumed_request_id)
            VALUES(%s,%s,'test','req',%s,'kill',0,0,%s,'maintenance',%s,%s,'consumed',now()+interval '1 minute',%s)""",
            (tenant,kill,uid(),epoch,h(0),h(0),req))
        for i in range(2):
            db.execute("""INSERT INTO inv.containment_votes
                (tenant_id,approval_id,actor_id,person_id,key,decision,request_hash)
                VALUES(%s,%s,%s,%s,%s,'approve',%s)""",(tenant,kill,str(i),uid(),str(i),h(i)))
        db.execute("SET TIME ZONE 'UTC'")
        before = pins(snapshot(db,tenant))
        doc = dict(purpose=PURPOSE,approvalMode="independent-two",approvalModeVersion=0,operation=op,tenant=tenant,epoch=epoch,
                   requester=next(iter(people)),expires=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),
                   predecessor=None,kill=[1,kill],legacy=before,renewal={},serverIP="192.0.2.5",
                   members={f"node{i}":member(i) for i in range(1,6)},
                   **{k:h(k) for k in ("searchDigest","provenanceDigest","backupDigest","restoreReceiptDigest",
                       "controlExecutable","planDigest","caDigest","controlCertificate","controlSpki","signerSpki")})

        deadline = doc["expires"]
        doc["expires"] = "2001-01-01T00:00:00Z"
        home = materials(doc,tmp_path)
        identity = op+"/"+digest(canonical(doc))
        marker = tmp_path/"leaf-rotation.lock"
        leave_lock(marker,identity)
        with psycopg.connect(dsn,user="founding_ops") as conn:
            fleet.reclaim_lock(conn,tmp_path,*signed(doc,people),tmp_path)
        assert not marker.exists()
        doc["expires"] = deadline
        doc["operation"] = op = uid()
        home = materials(doc,tmp_path)
        identity = op+"/"+digest(canonical(doc))
        def run(action, proposal):
            with ExitStack() as locks, psycopg.connect(dsn,user="founding_ops") as conn:
                return fleet.execute_locked(conn,action,tmp_path,*signed(proposal,people),tmp_path,locks=locks)

        with pytest.raises(ValueError,match="census"):
            run("begin",dict(doc,legacy=before[:-1]))
        with psycopg.connect(dsn,user="founding_ops") as other:
            fleet.lock_scope(other,doc)
            with pytest.raises(ValueError,match="another writer"):
                run("begin",doc)
        with monkeypatch.context() as bad:
            bad.setattr(fleet,"verified_legacy_ids",lambda *args:set())
            with pytest.raises(ValueError,match="incomplete"):
                run("begin",doc)
        assert pins(snapshot(db,tenant)) == before
        with db.transaction(force_rollback=True):
            db.execute("""INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase)
                VALUES(%s,%s,%s,%s,%s,'prepared')""",(uid(),tenant+"/"+uid(),h(31),h(32),h(33)))
            with pytest.raises(ValueError,match="existing fleet history"):
                fleet.begin(db,doc,*signed(doc,people),snapshot(db,tenant))
        run("begin",doc)
        def target(operation, phase, plan, fresh, **changes):
            args = dict(tenant=tenant, epoch=epoch, previous=operation["operation"],
                        digest=digest(canonical(operation)), phase=phase, plan_digest=plan, new_leaf=fresh)
            args.update(changes)
            with db.transaction():
                db.execute("SET LOCAL ROLE inv_kernel")
                db.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
                return db.execute("SELECT sv_transition.approval_target_matches(%s,%s,%s,%s,%s,%s,%s)",
                                  tuple(args.values())).fetchone()[0]
        same = doc["planDigest"]
        assert target(doc,"prepared",same,False)
        assert target(doc,"prepared",h("next"),True)
        assert not target(doc,"prepared",same,True)
        assert not target(doc,"prepared",h("next"),False)
        for key,value in (("tenant",uid()),("epoch",uid()),("previous",uid()),("digest",h("bad")),
                          ("digest",""),("plan_digest",""),("new_leaf",None)):
            assert target(doc,"prepared",same,False,**{key:value}) is False
        for phase in ("",None,"unknown","complete","switched","superseded"):
            assert target(doc,phase,same,False) is False
        with psycopg.connect(dsn,user="founding_ops") as other:
            fleet.lock_scope(other,doc)
            assert target(doc,"prepared",same,False) is False
        with db.transaction(force_rollback=True):
            db.execute("""INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase)
                VALUES(%s,%s,%s,%s,%s,'complete')""",(uid(),fleet.scope(doc),h(31),h(32),h(33)))
            assert target(doc,"prepared",same,False) is False
        with db.transaction(force_rollback=True):
            db.execute("UPDATE sv_transition.operations SET phase='switched' WHERE operation=%s",(op,))
            assert target(doc,"switched",h("next"),True)
            assert not target(doc,"switched",same,False)
        assert verified_legacy_ids(db,tenant,epoch) == {node(i) for i in range(6,9)}
        assert db.execute("SELECT count(*) FROM inv.node_channel_audit WHERE action='revoke'").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM sv_transition.founding_members").fetchone() == (5,)
        assert db.execute("SELECT count(*) FROM inv.resources WHERE offered<>0").fetchone() == (0,)
        for statement in (
            "UPDATE inv.nodes SET status='online'", "DELETE FROM inv.nodes",
            "UPDATE inv.resources SET offered=1", "UPDATE inv.project_nodes SET enabled=true",
            "UPDATE inv.node_channels SET enabled=true, version=version+1",
            "TRUNCATE sv_transition.legacy_registrations", "DELETE FROM sv_transition.founding_members",
            "UPDATE sv_transition.fleet_foundings SET scope='other'",
        ):
            with pytest.raises(psycopg.Error):
                db.execute(statement)
        prior = fleet.inspect_scope
        def next_doc(parent,action):
            with psycopg.connect(dsn,user="founding_ops") as conn:
                checkpoint = prior(conn,parent)["predecessor"]
            return dict(parent,operation=uid(),purpose=PURPOSE+"/"+action,predecessor=checkpoint)
        # A dead writer leaves the same lock as the stable founding origin.
        from node_transition import transition_lock
        marker = tmp_path/"leaf-rotation.lock"
        cancel = next_doc(doc,"cancel")
        with transition_lock(marker,operation_id=identity):
            with pytest.raises(OSError):
                run("cancel",cancel)
            assert marker.exists()
        marker.write_bytes(b"unrelated")
        with pytest.raises(ValueError,match="another writer"):
            run("cancel",cancel)
        assert marker.read_bytes() == b"unrelated"
        marker.unlink()
        leave_lock(marker,identity)
        bad = dict(cancel,predecessor=dict(cancel["predecessor"],checkpoint=h("changed")))
        with pytest.raises(ValueError,match="checkpoint"):
            run("cancel",bad)
        assert marker.exists()
        expired = datetime.now(timezone.utc)+timedelta(minutes=6)
        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return expired
        monkeypatch.setattr(approval,"datetime",Later)
        for action in ("resume","enroll","close"):
            with pytest.raises(ValueError,match="expired"):
                run(action,doc)
        cancel["expires"] = (expired+timedelta(minutes=5)).isoformat()
        run("cancel",cancel)
        assert target(cancel,"superseded",same,False)
        assert not target(doc,"superseded",same,False)
        with pytest.raises(ValueError):
            run("cancel",cancel)
        following = next_doc(cancel,"succeed")
        materials(following,tmp_path)
        run("succeed",following)
        assert db.execute("SELECT count(*) FROM sv_transition.legacy_registrations").fetchone() == (3,)
        with psycopg.connect(dsn,user="founding_ops") as conn:
            fleet.lock_scope(conn,following)
            with pytest.raises(psycopg.Error), conn.transaction():
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                             (tenant,node(9),epoch))
            for i in range(1,6):
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                             (tenant,node(i),epoch))
            assert verified_legacy_ids(conn,tenant,epoch) == {node(i) for i in range(6,9)}

        with db.transaction():
            final = following["operation"]
            db.execute("UPDATE sv_transition.operations SET phase='switched' WHERE operation=%s",(final,))
            db.execute("INSERT INTO sv_transition.transition_closures VALUES(%s,%s,%s,%s)",
                       (final,h(88),b"fixture",digest(b"fixture")))
            for m in following["members"].values():
                db.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,1,%s)",
                           (final,m["id"],m["leaf"],digest(b"fixture")))
            db.execute("UPDATE sv_transition.operations SET phase='complete' WHERE operation=%s",(final,))
        leave_lock(marker,identity)
        with psycopg.connect(dsn,user="founding_ops") as conn:
            fleet.reclaim_lock(conn,tmp_path,*signed(doc,people),tmp_path)
        from lan_pilot import exclusive_file
        with exclusive_file(marker):
            assert marker.exists()

        import node_writer_evidence as evidence
        # No password, no login attempt. A disposable member makes the cluster inventory explicit.
        db.execute("CREATE ROLE evidence_fixture LOGIN NOINHERIT")
        db.execute("GRANT inv_kernel TO evidence_fixture")
        row = ["a"*64, "exited", 0, False, False, "2026-01-01T00:00:00Z",
               "2026-01-01T00:00:01Z", 0, "unless-stopped"]
        monkeypatch.setattr(evidence, "inventory", lambda _: {evidence.API:row, evidence.WORKER:row})
        monkeypatch.setattr(evidence.window, "inspect_stopped", lambda _:row)
        with psycopg.connect(dsn,user="founding_ops") as conn:
            with pytest.raises(ValueError,match="database session exists"):
                evidence.evidence(conn,tenant)
    with psycopg.connect(dsn,user="founding_ops") as conn:
        grant = evidence.evidence(conn,tenant)
        assert grant["epoch"] == epoch and "evidence_fixture" in grant["logins"]
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        if int(conn.execute("SHOW max_prepared_transactions").fetchone()[0]) > 0:
            spec = {key: grant[key] for key in ("writers", "logins")}
            with psycopg.connect(dsn) as writer:
                xid = writer.xid(17, uuid4().hex, "writer")
                writer.tpc_begin(xid)
                writer.execute("SELECT pg_current_xact_id()")
                writer.tpc_prepare()
                writer.close()  # Disconnect without committing the prepared transaction.
            try:
                with pytest.raises(ValueError, match="unsettled transaction"):
                    evidence.window.check_window(conn, spec)
            finally:
                with psycopg.connect(dsn) as cleanup:
                    cleanup.tpc_rollback(xid)
            evidence.window.check_window(conn, spec)


def test_single_consumption_and_receipt(tmp_path, monkeypatch, capsys):
    """A real local 0091 transaction and product receipt, synthetic identities and elapsed wait."""
    from contextlib import ExitStack
    from types import SimpleNamespace
    from psycopg.rows import dict_row
    from inv import single_receipt
    import single_operator_db as fixture
    import node_authority as authority
    import node_issuance_authority as issuer
    import node_overlap_authorization as keys_module

    dsn = os.environ["FOUNDING_TEST_DSN"]
    tenant,actor,person,kill,req = (uid() for _ in range(5))
    product,transfer,bootstrap = (Ed25519PrivateKey.generate() for _ in range(3))
    role = "founding_ops"
    windows_lock_fixture(monkeypatch)
    for module in (approval,keys_module,issuer):
        monkeypatch.setattr(module,"secure",lambda p:p)
    import node_bootstrap_windows as windows
    folder = tmp_path/"issuance"
    def fixture_issuance_path(path):
        if path.resolve() == folder.resolve()/"spent" and path.is_dir():
            return path
        assert path.resolve().parent == folder.resolve() and path.is_file()
        assert path.suffix in {".pub",".spki-sha256"}
        return path
    monkeypatch.setattr(windows,"secure",fixture_issuance_path)
    folder.mkdir()
    for name,key in (("product",product),("transfer",transfer),("bootstrap",bootstrap)):
        (folder/(name+".pub")).write_bytes(key.public_key().public_bytes(
            serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
        (folder/(name+".spki-sha256")).write_text(single_receipt.fingerprint(key))
    with psycopg.connect(dsn,autocommit=True) as db:
        assert db.info.dbname == "founding_fixture" and db.info.host == "127.0.0.1"
        epoch = db.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchone()[0]
        db.execute("INSERT INTO inv.tenants VALUES(%s,'single-test')",(tenant,))
        fixture.tenant_scope(db,tenant)
        db.execute("""INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
                    VALUES(%s,%s,%s,true,true,true,true)""",(tenant,actor,person))
        db.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'synthetic')",(tenant,h(8),h(9)))
        measurement,result = fixture.measure_login(db,tenant,actor)
        db.execute("""SELECT inv.change_approval_mode(%s,'single-operator',0,%s,%s,%s,%s,%s,%s,%s,'synthetic','fixture','test')""",
            (tenant,person,actor,fixture.CLIENT,measurement,result,single_receipt.fingerprint(product),b"{}"))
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
        import json
        from contextlib import contextmanager
        from unittest.mock import Mock
        from inv.single_approval import Operations
        import node_transition_approval

        @contextmanager
        def transaction(scope):
            assert scope == tenant
            with psycopg.connect(dsn,row_factory=dict_row) as kernel:
                kernel.execute("SET LOCAL ROLE inv_kernel")
                fixture.tenant_scope(kernel,tenant)
                yield kernel

        service = Operations(SimpleNamespace(transaction=transaction,receipt_key=product,recovery_epoch=epoch))
        reader = SimpleNamespace(principal=SimpleNamespace(tenant_id=tenant,subject_id=actor))
        def approve(doc,purpose):
            source = tmp_path/"register.json"
            source.write_bytes(canonical(doc))
            # Supply the disposable operator connection in memory, without a credentials file.
            private = Mock()
            private.stat.return_value.st_mode = 0o600
            private.read_text.return_value = psycopg.conninfo.make_conninfo(dsn,user=role)
            with monkeypatch.context() as cli:
                cli.setattr(node_transition_approval,"secure",lambda p: private if p == tmp_path/"dsn" else p)
                cli.setattr(sys,"argv",["node_authority","register","--document",str(source),
                    "--dsn-file",str(tmp_path/"dsn"),"--confirm",digest(canonical(doc))])
                capsys.readouterr()
                authority.main()
                result = json.loads(capsys.readouterr().out)
            request_id = result["requestId"]
            assert result["documentId"] != request_id and authority.PURPOSES[doc["purpose"]] == purpose
            view = service.document(reader,result["documentId"],"read")
            assert view["requestId"] == request_id and view["documentId"] == result["documentId"]
            assert view["document"].encode() == canonical(doc) and view["contentDigest"] == result["sha256"]
            fixture.pass_wait(db,tenant,request_id)
            fixture.approve_single(db,tenant,request_id)
            return result["documentId"]

        common = dict(approvalMode="single-operator",approvalModeVersion=1,tenant=tenant,epoch=epoch,
            requester=person,operation=uid(),expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
        monkeypatch.syspath_prepend(str(ROOT))
        from test_founding_issuance import Fleet, gate
        issued = Fleet(monkeypatch)
        issued.trust = tmp_path
        issued.plan.update(common)
        issued.history([])
        plan = issued.plan
        plan_id = approve(plan,"leaf-issuance")
        raw = canonical(plan)
        with psycopg.connect(dsn,user=role) as c:
            fixture.tenant_scope(c,tenant)
            authority.authorize_operation(c,plan,raw,None,None,"leaf-issuance",None)
        proof = service.document(reader,plan_id,"receipt")
        signatures = issuer.transfer(plan,raw,proof,transfer,tmp_path)
        issued.files[issued.home/"plan.json"] = raw
        issued.files[issued.home/"plan-signatures.json"] = signatures
        assert gate.verify_founding(raw,signatures,tmp_path,datetime.now(timezone.utc)) == plan
        assert authority.verify_authority(plan,raw,signatures,tmp_path) == {
            single_receipt.fingerprint(k) for k in (product,transfer)}
        with pytest.raises(psycopg.Error), psycopg.connect(dsn,user=role) as c:
            fixture.tenant_scope(c,tenant)
            authority.authorize_operation(c,plan,raw,None,None,"leaf-issuance",None)

        monkeypatch.setattr(approval,"secure",lambda p:p)
        import node_transition_approval
        from test_founding_issuance import leaf, ca
        from node_transition_material import fingerprint
        from cryptography import x509
        import shutil
        monkeypatch.setattr(node_transition_approval,"secure",lambda path:path)
        (folder/"spent").mkdir()
        (tmp_path/"executables").mkdir()
        login = Ed25519PrivateKey.generate()
        (tmp_path/"login-ca.pem").write_bytes(leaf.pem(ca(login,login,issued.now,True)))
        monkeypatch.setattr(fleet,"load_window",lambda *args:{})
        monkeypatch.setattr(fleet,"check_window",lambda *args:None)
        with psycopg.connect(dsn,user=role) as c:
            census = fleet.inspect_scope(c,common)["legacy"]
        doc = dict(common,purpose=PURPOSE,predecessor=None,kill=[1,kill],legacy=census,
                   serverIP="192.0.2.5",members={f"node{i}":member(i) for i in range(1,6)})
        doc.update({k:h(k) for k in approval.FIELDS-doc.keys()})
        home = materials(doc,tmp_path)
        for path,data in issued.files.items():
            if path.parent == home:
                path.write_bytes(data)
        doc.update(planDigest=digest(raw),controlSpki=plan["control"]["spki"],signerSpki=plan["signerSpki"],
                   caDigest=plan["caDigest"],renewal=plan["renewal"])
        (home/"material/ca.pem").write_bytes(issued.chain)
        for slot in ["CP",*sorted(gate.SLOTS)]:
            cert = leaf.issue_checked(issued.issuer,slot,issued.csrs[slot],issued.chain,raw,signatures,
                                      tmp_path,datetime.now(timezone.utc))
            pin = fingerprint(x509.load_pem_x509_certificates(cert)[0])
            program = ("synthetic-"+slot).encode()
            (tmp_path/"executables"/slot.lower()).write_bytes(program)
            if slot == "CP":
                doc.update(controlExecutable=digest(program),controlCertificate=pin)
                (home/"material/control-cert.pem").write_bytes(cert)
                continue
            row = doc["members"][slot]
            row.update(plan["members"][slot],leaf=pin,executable=digest(program))
            policy = canonical(dict(version=1,tenantId=tenant,nodeId=row["id"],recoveryEpoch=epoch,
                expiresAt=plan["renewal"]["nodeExpiries"][slot].replace("+00:00","Z"),
                clientFingerprints=[doc["controlCertificate"]]))
            row["policy"] = digest(policy)
            (home/"material"/slot/"node-cert.pem").write_bytes(cert)
            (home/"material"/slot/"peer-policy.json").write_bytes(policy)
        def apply(action,doc):
            with ExitStack() as locks, psycopg.connect(dsn,user=role) as c:
                fleet.execute_locked(c,action,tmp_path,canonical(doc),b"{}",tmp_path,locks=locks)
        for action in ("begin","cancel","succeed"):
            if action != "begin":
                with psycopg.connect(dsn,user=role) as c:
                    checkpoint = fleet.inspect_scope(c,doc)["predecessor"]
                doc = dict(doc,purpose=PURPOSE+"/"+action,operation=uid(),predecessor=checkpoint)
                if action=="succeed":
                    successor_home = home.parent/doc["operation"]
                    shutil.copytree(home,successor_home,ignore=shutil.ignore_patterns("plan*.json","legacy.json","use01b.json"))
            with pytest.raises(psycopg.Error):
                apply(action,doc)
            approve(doc,"founding-"+action)
            apply(action,doc)
            with psycopg.connect(dsn,user=role) as c:
                fixture.tenant_scope(c,tenant)
                authority.verify_document_use(c,doc,canonical(doc),"founding-"+action)
        assert db.execute("SELECT count(*) FROM inv.single_document_works WHERE tenant_id=%s",(tenant,)).fetchone()==(3,)
        assert db.execute("SELECT count(*) FROM inv.containment_votes WHERE tenant_id=%s",(tenant,)).fetchone()==(0,)
