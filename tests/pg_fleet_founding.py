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
                fleet.approved_kill(conn,tenant,epoch)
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
