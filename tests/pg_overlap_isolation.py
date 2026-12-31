"""Determine whether isolated re-enrollment can retire a device with an unsettled attempt."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

import node_device_withdrawal
from node_departure_receipt import INTERRUPTED_PURPOSE, canonical, digest
from node_overlap_authorization import attempt_record_sha256
from node_overlap_attempt import admit, resume_live
from pg_overlap_attempts import OBSERVED, envelope, setup_keys


def check_isolated_replacement(operator, admin_dsn, document, raw, signatures, args, members, sign):
    tenant,epoch = args["tenant"],args["epoch"]
    node = document["receipt"]["removedNodeId"]
    origin = args["original_commit_sha256"]
    # Begin at the crash boundary: no final archive exists. This test covers
    # the DB prerequisite for replacement, not the preceding host transition.
    with psycopg.connect(admin_dsn,autocommit=True) as setup:
        oid = setup.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        for kind in ("fence","fleet"):
            owner_role = f"sv_overlap_{kind}_{oid}"
            assert setup.execute("""SELECT attname FROM pg_attribute
                WHERE attrelid='inv.node_channels'::regclass AND attnum>0 AND NOT attisdropped
                  AND has_column_privilege(%s,attrelid,attnum,'UPDATE')""",
                (owner_role,)).fetchall()==[("lock_sentinel",)]
        login = "sv_overlap_operator_" + str(oid)
        password = uuid4().hex
        setup.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
    with TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(
            make_conninfo(admin_dsn,user=login,password=password)) as recovery:
        recovery.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
        active = recovery.execute("SELECT node_id,version FROM sv_transition.overlap_lock_fleet(%s,%s)",
                                  (tenant,epoch)).fetchall()
        assert dict(active)=={n:v for n,v in members.items() if n!=node}
        recovery.commit()
        trust = Path(home)
        keys = setup_keys(trust)
        scope = (tenant,epoch,origin,None)
        grant, sig = envelope(keys, node, scope, ttl=8)
        recovery.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
        admit(recovery,grant,sig,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,
              tip=None,members=members,observed_state=OBSERVED)
        recovery.commit()
        def snapshot():
            return (operator.execute("SELECT kill_switch,version FROM inv.tenant_controls WHERE tenant_id=%s",
                                     (tenant,)).fetchone(),
                    operator.execute("SELECT node_id,enabled,version FROM inv.node_channels WHERE tenant_id=%s "
                                     "ORDER BY node_id",(tenant,)).fetchall(),
                    recovery.execute("SELECT grant_bytes,archive_sha,superseded_by FROM sv_transition.overlap_attempts "
                                     "WHERE node_id=%s",(node,)).fetchone())
        before = snapshot()
        assert before[0][0] and before[2] == (grant,None,None)
        assert (node,False,members[node]) in before[1]
        # The ordinary path requires a closed departure first. The interrupted
        # path below independently exercises the unsettled publication guard.
        with pytest.raises(ValueError, match="^DEPARTURE_NOT_CLOSED:"):
            node_device_withdrawal.apply(operator,raw,signatures,**args)
        operator.commit()
        assert snapshot() == before
        assert operator.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone() == (0,)
        recovery.commit()
        operator.commit()
        parent = json.loads(grant)
        stop = dict(attemptId=parent["attemptId"],grantSha256=digest(grant),
                    stoppedInterval="after-container-stop-without-floor")
        original_files = {}

        def withdraw(binding, *, onsite=None):
            records = dict(args["records"])
            observation = json.loads(records["onsiteEvidence"])
            observation.update(result="isolated-interrupted-publication",
                               overlapTermination=binding if onsite is None else onsite)
            records["onsiteEvidence"] = canonical(observation)
            updated = dict(document, purpose=INTERRUPTED_PURPOSE, overlapTermination=binding,
                           onsiteEvidence=digest(records["onsiteEvidence"]))
            payload = canonical(updated)
            signatures = sign(payload)
            original_files.update(raw=payload, signatures=signatures, records=records)
            return node_device_withdrawal.apply(operator,payload,signatures,**dict(args,records=records))

        with pytest.raises(psycopg.errors.RaiseException,match="unsettled final publication"):
            withdraw(stop)
        operator.commit()
        until = datetime.fromisoformat(parent["expiresAt"])
        time.sleep(max(0,(until-datetime.now(timezone.utc)).total_seconds())+0.1)
        # A killed SSH client does not prove the remote worker has stopped.
        import subprocess
        import sys
        from node_overlap_command import _exchange
        with psycopg.connect(admin_dsn,autocommit=True) as other:
            lock = "SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE NOWAIT"
            with pytest.raises(subprocess.TimeoutExpired), recovery.transaction():
                recovery.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
                recovery.execute("SELECT * FROM sv_transition.overlap_lock_fleet(%s,%s)",(tenant,epoch))
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    other.execute(lock,(tenant,))
                _exchange([sys.executable,"-c","import time; time.sleep(10)"],{},timeout=0.25)
            assert other.execute(lock,(tenant,)).fetchone()==(True,)
            with pytest.raises(psycopg.errors.RaiseException,match="unsettled overlap"):
                other.execute("UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s",(tenant,))
            assert other.execute(lock,(tenant,)).fetchone()==(True,)
        for wrong in (dict(stop,attemptId=str(uuid4())), dict(stop,grantSha256="a"*64)):
            with pytest.raises(psycopg.errors.RaiseException,match="unsettled final publication"):
                withdraw(wrong)
            operator.commit()
        with pytest.raises(ValueError, match="onsite interruption evidence differs"):
            withdraw(stop, onsite=dict(stop,stoppedInterval="after-policy-replacement-without-floor"))
        operator.commit()
        link = dict(attemptId=parent["attemptId"],recordSha256=attempt_record_sha256(grant,sig),
                    hostStateSha256=OBSERVED)
        successor = envelope(keys,node,scope,supersedes=link)
        def succeed():
            recovery.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
            admit(recovery,*successor,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,
                  tip=None,members=members,observed_state=OBSERVED)

        # Test both lock orders with independent operating sessions. A refused
        # writer must leave the other's uncommitted records intact.
        succeed()
        with pytest.raises(ValueError,match="membership writer busy"):
            withdraw(stop)
        operator.rollback()
        recovery.rollback()
        assert operator.execute("SELECT count(*) FROM sv_transition.overlap_withdrawal_closures").fetchone()==(0,)
        # Force the deferred check immediately at INSERT, before the channel
        # update. A later unrelated increment must not be usable as evidence.
        operator.execute("SET CONSTRAINTS sv_transition.interrupted_channel_fenced IMMEDIATE")
        with pytest.raises(psycopg.errors.RaiseException,match="not fenced in this transaction"):
            withdraw(stop)
        operator.rollback()
        terminal = withdraw(stop)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            succeed()
        recovery.rollback()
        operator.commit()
        assert recovery.execute("SELECT attempt_id::text,withdrawal_id::text,grant_sha FROM "
                                "sv_transition.overlap_withdrawal_closures").fetchall()==[
                                    (parent["attemptId"],document["authorization"],digest(grant))]
        assert recovery.execute("SELECT channel_before,channel_after,channel_certificate FROM "
                                "sv_transition.overlap_withdrawal_closures").fetchall()==[
                                    (members[node],members[node]+1,document["certificate"])]
        # TRUNCATE needs ACCESS EXCLUSIVE before its statement trigger runs.
        # Release the verifier's ACCESS SHARE, and fail on a lock timeout
        # instead of mistaking contention for an immutable-audit refusal.
        recovery.commit()
        with psycopg.connect(admin_dsn,autocommit=True) as owner:
            owner.execute("SET lock_timeout = '3s'")
            for action in ("UPDATE sv_transition.overlap_withdrawal_closures SET channel_after=channel_after+1",
                           "UPDATE sv_transition.overlap_withdrawal_closures SET channel_certificate=repeat('b',64)",
                           "DELETE FROM sv_transition.overlap_withdrawal_closures",
                           "TRUNCATE sv_transition.overlap_withdrawal_closures"):
                with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
                    owner.execute(action)
            assert owner.execute("SELECT channel_before,channel_after,channel_certificate FROM "
                                 "sv_transition.overlap_withdrawal_closures").fetchall()==[
                                     (members[node],members[node]+1,document["certificate"])]
        assert snapshot()[2] == before[2]
        with pytest.raises(ValueError,match="unfinished"):
            resume_live(recovery,parent,grant,sig)
        with pytest.raises(ValueError,match="parent missing"):
            succeed()
        with pytest.raises(psycopg.errors.RaiseException,match="target has departed"):
            recovery.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=%s WHERE attempt_id=%s",
                             ("b"*64,parent["attemptId"]))
        recovery.rollback()
        assert operator.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(tenant,)).fetchone()==(True,)
        assert operator.execute("SELECT enabled,version FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                (tenant,node)).fetchone()==(False,members[node]+1)
        assert receipt_chain(operator,tenant,epoch,origin)[-1]["removedNodeId"]==node
        from node_withdrawal_command import stored_receipt
        replay = stored_receipt(operator, dict(tenantId=tenant, epoch=epoch), **original_files)
        assert replay["receiptSha256"] == terminal["receiptSha256"]
        return terminal


def receipt_chain(conn, tenant, epoch, origin):
    from node_departure_receipt import read_chain
    return read_chain(conn,tenant=tenant,epoch=epoch,original_commit_sha256=origin)


def check_approved_clear(dsn, tenant, epoch, survivor, tip, try_clear):
    """The two votes and verified restore remain usable only after the last head settles."""
    node, version, certificate = survivor
    origin = digest(uuid4().bytes)
    scope = tenant, epoch, origin, tip
    with TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(dsn) as conn:
        trust = Path(home)
        keys = setup_keys(trust)
        oid, = conn.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(f"sv_overlap_operator_{oid}")))
        conn.execute("SELECT set_config('inv.tenant_id',%s,false)", (tenant,))
        conn.commit()

        def attempt(**options):
            pair = envelope(keys, node, scope, fields=dict(channelVersion=version,
                            certificateSha256=certificate), **options)
            admit(conn,*pair,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,
                  tip=tip,members={node:version},observed_state=OBSERVED)
            conn.commit()
            with pytest.raises(psycopg.errors.RaiseException, match="unsettled overlap"):
                try_clear()
            return pair

        parent = attempt(ttl=3)
        doc = json.loads(parent[0])
        until = datetime.fromisoformat(doc["expiresAt"])
        time.sleep(max(0,(until-datetime.now(timezone.utc)).total_seconds())+0.1)
        child = attempt(supersedes=dict(attemptId=doc["attemptId"],
                        recordSha256=attempt_record_sha256(*parent),hostStateSha256=OBSERVED))
        assert conn.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=%s WHERE attempt_id=%s",
                            (digest(child[0]),json.loads(child[0])["attemptId"])).rowcount == 1
