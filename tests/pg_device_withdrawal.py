"""Disposable PostgreSQL 16, installed operator keys, real delivery and lease rows."""
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
import json

import psycopg
from psycopg.conninfo import make_conninfo
import pytest
from pg_full_schema import upgrade
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.types.json import Jsonb

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
sys.path.insert(0,str(ROOT/"services/control-plane/src"))
import node_departure_receipt as receipt
import node_device_withdrawal as tool
import withdrawal_departure_fixture as departures


def test_committed_chain_and_unknown_work(record_testsuite_property):
    record_testsuite_property("isolationOnly", os.environ.get("OVERLAP_ISOLATION_ONLY", "0"))
    assert os.environ.get("WITHDRAWAL_DISPOSABLE")=="1"
    dsn=os.environ["TRANSITION_FIXTURE_DSN"]
    tenant,epoch,requester=[str(uuid4()) for _ in range(3)]
    fleet={"node"+str(i):"nod_"+str(i)*26 for i in range(1, int(os.environ["WITHDRAWAL_FLEET_SIZE"]) + 1)}
    keys={}
    for _ in range(2):
        person=str(uuid4())
        key=Ed25519PrivateKey.generate()
        keys[person]=key
        base=receipt.TRUST/"withdrawal-approvers"/person
        base.mkdir(parents=True)
        pub=key.public_key()
        (base/"approver.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
        der=pub.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
        (base/"approver.spki-sha256").write_text(receipt.digest(der))
        (base/"custody").write_text("offline-independent")
    from node_requester_identity import request_message
    from cryptography.exceptions import InvalidSignature
    requester_key = Ed25519PrivateKey.generate()
    def register_requester(person, key):
        folder = receipt.TRUST / "requesters" / person
        folder.mkdir(parents=True)
        pub = key.public_key()
        (folder / "requester.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        (folder / "requester.spki-sha256").write_text(receipt.digest(pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)))
    register_requester(requester, requester_key)
    def sign(raw, request_key=requester_key):
        purpose = json.loads(raw)["purpose"]
        return {"requester":request_key.sign(request_message(purpose, raw)).hex(),
                "approvals":{p:k.sign(purpose.encode()+b"\0"+raw).hex() for p,k in keys.items()}}
    # Only fixtures and installation run as the database owner.
    runtime_pass=uuid4().hex
    operator_pass=uuid4().hex
    runtime_dsn=make_conninfo(dsn,user="withdrawal_fixture_runtime",password=runtime_pass)
    operator_dsn=make_conninfo(dsn,user="withdrawal_fixture_operator",password=operator_pass)
    upgrade(dsn)
    with psycopg.connect(dsn,autocommit=True) as setup:
        from install_transition_guards import install
        setup.execute("CREATE ROLE withdrawal_ledger NOLOGIN NOINHERIT")
        setup.execute("GRANT CREATE ON DATABASE postgres TO withdrawal_ledger")
        install(setup,"withdrawal_ledger")
        from psycopg import sql
        from node_first_record import roles
        _, reader, _ = roles(setup)
        observed = setup.execute("""SELECT c.relkind,c.relname,
            CASE WHEN c.relkind='S' THEN has_sequence_privilege(%s,c.oid,'SELECT')
                 ELSE has_table_privilege(%s,c.oid,'SELECT') END,
            CASE WHEN c.relkind='S' THEN has_sequence_privilege(%s,c.oid,'USAGE,UPDATE')
                 ELSE has_table_privilege(%s,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE') END
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='sv_transition' AND c.relkind IN ('S','r','p')""",(reader,)*4).fetchall()
        assert {"overlap_attempts","overlap_clock_us","membership_withdrawals","overlap_withdrawal_closures",
                "withdrawal_clock_us","withdrawal_releases"} <= {row[1] for row in observed}
        assert all(can_read and not can_write for _,_,can_read,can_write in observed)
        for role,secret in (("withdrawal_fixture_runtime",runtime_pass),("withdrawal_fixture_operator",operator_pass)):
            setup.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(sql.Identifier(role),sql.Literal(secret)))
        setup.execute("GRANT inv_kernel TO withdrawal_fixture_runtime,withdrawal_fixture_operator")
        setup.execute("GRANT USAGE ON SCHEMA sv_transition TO withdrawal_fixture_operator")
        setup.execute("GRANT SELECT,INSERT ON sv_transition.membership_withdrawals,sv_transition.withdrawal_releases TO withdrawal_fixture_operator")
        setup.execute("GRANT SELECT(withdrawal_id,grant_id,node_id,certificate) ON sv_transition.replacement_enrollments TO withdrawal_fixture_operator")
        setup.execute("GRANT SELECT(grant_id,floor_sha) ON sv_transition.replacement_readiness TO withdrawal_fixture_operator")
        setup.execute("GRANT SELECT ON sv_transition.overlap_withdrawal_closures TO withdrawal_fixture_operator")
        departures.allow_reading(setup,"withdrawal_fixture_operator")
        setup.execute("GRANT EXECUTE ON FUNCTION sv_transition.withdrawal_now() TO withdrawal_fixture_operator")
        setup.execute("GRANT INSERT, UPDATE ON inv.node_channels TO withdrawal_fixture_operator")
        setup.execute("GRANT INSERT ON inv.node_channel_audit TO withdrawal_fixture_operator")
        setup.execute("INSERT INTO inv.control_epoch VALUES(true,%s)",(epoch,))
        setup.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
        setup.execute("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s",(tenant,))
        now=datetime.now(timezone.utc)
        for person in ("owner", "voter1", "voter2"):
            setup.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_resume,can_approve) VALUES(%s,%s,%s,%s,%s)",
                          (tenant,person,uuid4(),person=="owner",person!="owner"))
        beat=now-timedelta(hours=4)
        for slot,node in fleet.items():
            setup.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at,recovery_epoch) VALUES(%s,%s,%s,%s,%s)",
                          (tenant,node,"quarantined" if slot=="node2" else "online",beat,epoch))
            setup.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,2,'https://fixture.invalid',%s,%s,%s,true)",
                          (tenant,node,epoch,"a"*64,now+timedelta(days=3),slot!="node2"))
        run="run_"+"1"*26
        project="prj_"+"1"*26
        resource="res_"+"1"*26
        lease="lse_"+"1"*26
        setup.execute("INSERT INTO inv.projects VALUES(%s,%s)",(tenant,project))
        setup.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                      (tenant,project,fleet["node2"]))
        setup.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)",(tenant,project,run))
        setup.execute("INSERT INTO inv.resources VALUES(%s,%s,%s,'cpu',2,2)",(tenant,resource,fleet["node2"]))
        setup.execute("""INSERT INTO inv.resource_leases(tenant_id,project_id,run_id,resource_id,lease_id,amount,expires_at,recovery_epoch)
            VALUES(%s,%s,%s,%s,%s,1,now()+interval '1 hour',%s)""",(tenant,project,run,resource,lease,epoch))
        command=uuid4()
        worker_token=uuid4()
        approval="apr_"+"2"*26
        setup.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,'fixture-requester',true)",(tenant,project))
        setup.execute("""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,
            action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,expires_at)
            VALUES(%s,%s,%s,%s,'fixture-requester',%s,'fixture','v1',%s,1,2,now()+interval '1 hour')""",
            (tenant,project,run,approval,"a"*64,epoch))
        setup.execute("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)",(tenant,approval,command))
        setup.execute("""INSERT INTO inv.tool_claims(tenant_id,project_id,run_id,command_id,claim_id,node_id,request_hash,
            action_digest,plan_digest,policy_version,profile_version,policy_decision_id,recovery_epoch,not_after)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'v1','v1','fixture',%s,now()+interval '1 hour')""",
            (tenant,project,run,command,uuid4(),fleet["node2"],"a"*64,"b"*64,"c"*64,epoch))
        setup.execute("""INSERT INTO inv.execution_deliveries(tenant_id,project_id,run_id,node_id,command_id,envelope)
            VALUES(%s,%s,%s,%s,%s,'{}')""",(tenant,project,run,fleet["node2"],command))
        setup.execute("""UPDATE inv.execution_deliveries SET phase='uncertain',operation='execute',attempts=1,
            worker_token=%s,lease_until=now()+interval '30 seconds' WHERE command_id=%s""",(worker_token,command))
    with psycopg.connect(operator_dsn) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,false)",(tenant,))
        db.commit()
        node=fleet["node2"]
        records={}
        for k,t in [("firstProbe",now-timedelta(hours=2)),("secondProbe",now-timedelta(minutes=1)),("onsiteEvidence",now-timedelta(minutes=2))]:
            records[k]=receipt.canonical(dict(tenant=tenant,epoch=epoch,node=node,certificate="a"*64,channelVersion=2,
                utc=t.isoformat(),result="hardware-failure" if k=="onsiteEvidence" else "no-authenticated-response",
                author=str(uuid4()),hostBoot="inactive-disabled",physicalOrNetworkIsolationConfirmed=True))
        import node_overlap_recovery as recovery
        from pg_withdrawal_cp_fixture import signed_fleet
        batch, bundles, cp_receipts, control = signed_fleet(tenant, epoch, fleet)
        origin, versions = recovery.committed_fleet(batch, bundles, cp_receipts, control)
        assert recovery.remaining_fleet(db, tenant, epoch, origin, versions) == (versions, None)
        commits = [dict(nodeId=n, receiptSha256=receipt.digest(cp_receipts[n])) for n in sorted(bundles)]
        checkpoint = dict(purpose="saintvision/committed-fleet/v1", tenant=tenant, epoch=epoch,
                          batchSha256=receipt.digest(batch), commits=commits)
        assert origin == receipt.digest(receipt.canonical(checkpoint))
        r=dict(tenant=tenant,epoch=epoch,generation=1,previousReceiptSha256=None,originalCommitSha256=origin,
               removedNodeId=node,removedSlot="node2",remaining=[dict(slot=s,nodeId=n,channelVersion=2) for s,n in sorted(fleet.items()) if n!=node])
        doc=dict(purpose=receipt.PURPOSE,authorization=str(uuid4()),tenant=tenant,epoch=epoch,requester=requester,
                 clockAnchor=tool.clock_anchor(db), expires=(now+timedelta(minutes=10)).isoformat(),receipt=r,certificate="a"*64,channelVersion=2,
                 lastHeartbeat=beat.isoformat(),isolatedAt=(now-timedelta(hours=3)).isoformat(),
                 original=fleet,previouslyRemoved={},workDigest=receipt.digest(receipt.canonical(tool.snapshot(db,tenant,node))),
                 **{k:receipt.digest(v) for k,v in records.items()})
        db.commit()  # The helpers below write on their own connections.
        # The interrupted scenario ends in its own withdrawal and has no regular departure.
        interrupted = departures.installed(db) and os.environ.get("OVERLAP_ISOLATION_ONLY") == "1"
        checks = departures.without_departure(dsn) if interrupted else nullcontext()
        if departures.installed(db) and not interrupted:
            doc["departure"] = departures.close_departure(dsn, departures.record_departure(
                dsn, tenant=tenant, epoch=epoch, node=node, version=2, certificate="a"*64,
                remaining={n:2 for n in fleet.values() if n!=node}, batch=batch, requester=requester,
                keys={requester:requester_key, **keys}))
        checks.__enter__()
        raw=receipt.canonical(doc)
        signatures=sign(raw)
        args=dict(tenant=tenant,epoch=epoch,original_commit_sha256=origin,original_members=fleet,records=records)
        with pytest.raises(ValueError):
            tool.apply(db,raw,dict(signatures, approvals=dict(list(signatures["approvals"].items())[:1])),**args)
        db.rollback()
        # Every case runs through the production apply transaction. Missing evidence
        # must not create a withdrawal even when the caller commits after refusal.
        def denied(document, signature, error, match=None):
            with pytest.raises(error, match=match):
                tool.apply(db,receipt.canonical(document),signature,**args)
            db.commit()
            assert db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone()==(0,)
        original_onsite = records["onsiteEvidence"]
        incomplete = json.loads(original_onsite)
        del incomplete["hostBoot"]
        records["onsiteEvidence"] = receipt.canonical(incomplete)
        unsigned_stop = dict(doc, onsiteEvidence=receipt.digest(records["onsiteEvidence"]))
        denied(unsigned_stop,sign(receipt.canonical(unsigned_stop)),ValueError,"host supervision")
        records["onsiteEvidence"] = original_onsite
        fake_doc=dict(doc,requester=str(uuid4()))
        denied(fake_doc,sign(receipt.canonical(fake_doc)), FileNotFoundError)
        denied(doc,sign(raw,next(iter(keys.values()))), InvalidSignature)
        approver, approver_key=next(iter(keys.items()))
        register_requester(approver,approver_key)
        conflict=dict(doc,requester=approver)
        denied(conflict,sign(receipt.canonical(conflict),approver_key), ValueError,"independent approver")
        alias=str(uuid4())
        register_requester(alias,approver_key)
        conflict=dict(doc,requester=alias)
        denied(conflict,sign(receipt.canonical(conflict),approver_key), ValueError,"distinct pinned")
        # Reproduce rollback using the same sequence state a future DB observation leaves.
        # Use an isolated sequence state only on the disposable CI database.
        db.commit()
        with psycopg.connect(dsn,autocommit=True) as clock_setup:
            prior=clock_setup.execute("SELECT last_value FROM sv_transition.withdrawal_clock_us").fetchone()[0]
            high=int((receipt.stamp(doc["expires"])+timedelta(seconds=1)).timestamp()*1000000)
            clock_setup.execute("SELECT setval('sv_transition.withdrawal_clock_us',%s,true)",(high,))
            try:
                with pytest.raises(psycopg.errors.RaiseException,match="clock moved backwards"):
                    tool.apply(db,raw,signatures,**args)
                db.commit()
                assert clock_setup.execute("SELECT last_value FROM sv_transition.withdrawal_clock_us").fetchone()==(high,)
            finally:
                clock_setup.execute("SELECT setval('sv_transition.withdrawal_clock_us',%s,true)",(prior,))
        # Even without a post-expiry database observation, elapsed boot time fences a wall rollback.
        past=dict(doc["clockAnchor"],bootNs=doc["clockAnchor"]["bootNs"]-int(10e9))
        expiry=receipt.stamp(past["utc"])+timedelta(seconds=8)
        rewound=dict(doc,clockAnchor=past,expires=expiry.isoformat())
        denied(rewound,sign(receipt.canonical(rewound)),ValueError,"expired on database or elapsed clock")
        changed_commits = [*commits[:-1], dict(commits[-1], receiptSha256="d"*64)]
        for wrong_origin in (
            checkpoint["batchSha256"],
            receipt.digest(receipt.canonical(dict(checkpoint, commits=changed_commits))),
        ):
            with pytest.raises(ValueError, match="trusted CP checkpoint differs"):
                tool.apply(db, raw, signatures, **dict(args, original_commit_sha256=wrong_origin))
            db.rollback()
        tool.apply(db,raw,signatures,**args)
        db.rollback()
        assert db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone()==(0,)
        checks.__exit__(None,None,None)
        if os.environ.get("OVERLAP_ISOLATION_ONLY") == "1":
            from pg_overlap_isolation import check_isolated_replacement
            row = check_isolated_replacement(db, dsn, doc, raw, signatures, args, versions, sign)
            db.commit()
            from pg_withdrawal_survivors import verify_survivors
            verify_survivors(db, dsn, operator_dsn, runtime_dsn, tenant, epoch, origin, versions, row)
            return
        row=tool.apply(db,raw,signatures,**args)
        db.commit()
        assert tool.apply(db,raw,signatures,**args)==row
        origin, versions = recovery.committed_fleet(batch, bundles, cp_receipts, control)
        assert recovery.remaining_fleet(db, tenant, epoch, origin, versions) == (
            {n:v for n,v in versions.items() if n != node}, row["receiptSha256"])
        assert receipt.read_chain(db,tenant=tenant,epoch=epoch,original_commit_sha256=origin)==[row]
        with pytest.raises(ValueError, match="different committed fleet"):
            receipt.read_chain(db, tenant=tenant, epoch=epoch,
                               original_commit_sha256=checkpoint["batchSha256"])
        assert db.execute("SELECT state FROM inv.runs WHERE run_id=%s",(run,)).fetchone()==("failed",)
        removed_project_link=db.execute("SELECT enabled FROM inv.project_nodes WHERE project_id=%s AND node_id=%s",
                                        (project,node)).fetchone()[0]
        failure_events=db.execute("SELECT count(*) FROM inv.outbox WHERE run_id=%s AND event_type='inv.run.state_changed' AND payload->>'state'='failed'",
                                  (run,)).fetchone()[0]
        assert (removed_project_link,failure_events)==(False,1)
        assert db.execute("SELECT stop_receipt,released_at IS NOT NULL FROM inv.resource_leases WHERE lease_id=%s",(lease,)).fetchone()==(None,True)
        assert db.execute("SELECT envelope->>'reason' FROM inv.evidence WHERE run_id=%s",(run,)).fetchone()==("device_withdrawn_outcome_unknown",)
        db.commit()
        for sql,params in [("UPDATE inv.node_channels SET enabled=true,version=version+1 WHERE node_id=%s",(node,)),
                           ("UPDATE inv.nodes SET status='online' WHERE node_id=%s",(node,)),
                           ("UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s",(tenant,))]:
            with pytest.raises(psycopg.Error):
                db.execute(sql,params)
            db.rollback()

        from inv.db import Database
        from inv.dispatch import DeliveryQueue, DeliveryAttempt
        from inv.tooling import NodePrincipal
        queue=DeliveryQueue(Database(runtime_dsn,recovery_epoch=epoch))
        late=DeliveryAttempt(NodePrincipal(tenant,node),project,run,str(command),str(worker_token),"execute",{})
        for not_sent in (False,True):
            assert queue.finish(late,not_sent=not_sent)=="withdrawn"
        current=db.execute("SELECT phase,attempts,withdrawal_authorization FROM inv.execution_deliveries WHERE command_id=%s",(command,)).fetchone()
        assert current==("withdrawn",1,UUID(doc["authorization"]))
        assert db.execute("SELECT count(*) FROM inv.node_stop_receipts WHERE command_id=%s",(command,)).fetchone()==(0,)
        from pg_withdrawal_survivors import verify_survivors
        verify_survivors(db, dsn, operator_dsn, runtime_dsn, tenant, epoch, origin, versions, row)
