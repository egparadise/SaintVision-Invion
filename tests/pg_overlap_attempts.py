"""Actual PostgreSQL ledger, pinned test-only signers and a real committed withdrawal."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from node_overlap_attempt import admit, resume_live
from node_overlap_authorization import PURPOSE, VOTE, attempt_record_sha256
from node_overlap_recovery import canonical, remaining_fleet
from node_transition_approval import digest

ROOT = Path(__file__).resolve().parents[1]
from psycopg.conninfo import make_conninfo
from psycopg import sql

ADMIN = os.environ["TRANSITION_FIXTURE_DSN"]
FULL = make_conninfo(ADMIN, dbname="overlap_full")
def runtime_dsn():
    # Only the fixture installer uses the DBA login.
    return Path(os.environ["OVERLAP_LOGIN_FILE"]).read_text()

OBSERVED = digest(b"synthetic stable device observation")


def keypair(directory, name, pin):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    (directory / name).write_bytes(public.public_bytes(serialization.Encoding.PEM, fmt))
    (directory / pin).write_text(digest(public.public_bytes(serialization.Encoding.DER, fmt)))
    return private


def setup_keys(path):
    issuer = keypair(path, "operator.pub", "operator.spki-sha256")
    voters = {}
    for _ in range(2):
        person = str(uuid4())
        directory = path / "overlap-approvers" / person
        voters[person] = keypair(directory, "approver.pub", "approver.spki-sha256")
        (directory / "custody").write_text("offline-independent")
    (path / "operator.person-id").write_text(str(uuid4()))
    requester = str(uuid4())
    key = keypair(path/"requesters"/requester, "requester.pub", "requester.spki-sha256")
    return issuer, voters, requester, key


def envelope(keys, node, scope, *, ttl=120, supersedes=None, fields=None):
    from node_requester_identity import request_message
    issuer, voters, requester, requester_key = keys
    tenant, epoch, origin, tip = scope
    now = datetime.now(timezone.utc)
    grant = dict(purpose=PURPOSE, requester=requester, approvalStateSha256=OBSERVED, attemptId=str(uuid4()), tenant=tenant,
                 epoch=epoch, nodeId=node, originalCommitSha256=origin, withdrawalTip=tip,
                 approvalFloor={}, channelVersion=2, supersedes=supersedes,
                 issuedAt=now.isoformat(), expiresAt=(now+timedelta(seconds=ttl)).isoformat(),
                 certificateNotAfter=(now+timedelta(days=1)).isoformat())
    for field in ("proposalSha256","commitSha256","installationSha256","finalPolicySha256",
                  "certificateSha256","hostContextSha256"):
        grant[field] = digest((field+node).encode())
    grant.update(fields or {})
    raw = canonical(grant)
    signatures = canonical(dict(requester=requester_key.sign(request_message(PURPOSE,raw)).hex(), issuer=issuer.sign(PURPOSE.encode()+b"\0"+raw).hex(), approvals={
        person: key.sign(VOTE.encode()+b"\0"+raw).hex() for person,key in voters.items()}))
    return raw, signatures


@pytest.fixture(scope="module")
def scope():
    assert os.environ["WITHDRAWAL_DISPOSABLE"] == "1"
    from pg_full_schema import upgrade
    from install_transition_guards import install
    with psycopg.connect(ADMIN,autocommit=True) as source:
        source.execute("CREATE DATABASE overlap_full")
        upgrade(FULL)
        row, = source.execute("SELECT tenant::text,epoch::text,original_commit,receipt,removed_node "
                              "FROM sv_transition.membership_withdrawals").fetchall()
        with psycopg.connect(FULL,autocommit=True) as setup:
            setup.execute("CREATE ROLE overlap_setup LOGIN NOINHERIT")
            setup.execute("GRANT CREATE ON DATABASE overlap_full TO overlap_setup")
            # Copy only disposable, signed fixture records. The transition installer
            # sees the same pre-existing registrations that an installed CP would see.
            tenant,epoch = row[:2]
            setup.execute("INSERT INTO inv.tenants VALUES (%s,'synthetic')",(tenant,))
            setup.execute("INSERT INTO inv.control_epoch VALUES (true,%s)",(epoch,))
            for rel in ("inv.nodes","inv.node_channels"):
                with source.cursor().copy("COPY "+rel+" TO STDOUT") as src:
                    with setup.cursor().copy("COPY "+rel+" FROM STDIN") as dest:
                        for chunk in src:
                            dest.write(chunk)
            install(setup,"overlap_setup")
            with source.cursor().copy("COPY sv_transition.membership_withdrawals TO STDOUT") as src:
                with setup.cursor().copy("COPY sv_transition.membership_withdrawals FROM STDIN") as dest:
                    for chunk in src:
                        dest.write(chunk)
            oid = setup.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
            role = "sv_overlap_operator_" + str(oid)
            secret = uuid4().hex
            setup.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role),sql.Literal(secret)))
            path = Path(os.environ["OVERLAP_LOGIN_FILE"])
            with open(path,"x",opener=lambda name, flags: os.open(name,flags,0o600)) as stream:
                stream.write(make_conninfo(FULL,user=role,password=secret))
    with psycopg.connect(runtime_dsn()) as conn:
        assert conn.execute("""SELECT NOT rolsuper AND NOT rolbypassrls AND NOT rolinherit AND
            NOT has_table_privilege(current_user,'sv_transition.overlap_attempts','DELETE') AND
            NOT has_table_privilege(current_user,'inv.node_channels','UPDATE') AND
            NOT has_sequence_privilege(current_user,'sv_transition.overlap_clock_us','UPDATE')
            FROM pg_roles WHERE rolname=current_user""").fetchone() == (True,)
        tenant,epoch,origin,receipt,removed = row
        versions = {r["nodeId"]:r["channelVersion"] for r in receipt["remaining"]}
        versions[removed] = 2
        members, tip = remaining_fleet(conn,tenant,epoch,origin,versions,recovery_login=True)
        assert removed not in members and len(members) == 4
    return (tenant,epoch,origin,tip),versions,sorted(members),removed


def apply(conn, grant, trust, scope, versions, node, observation=OBSERVED):
    tenant,epoch,origin,expected_tip = scope
    members,tip = remaining_fleet(conn,tenant,epoch,origin,versions,recovery_login=True)
    assert tip == expected_tip
    admit(conn,*grant,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,tip=tip,
          members=members,observed_state=observation)


@pytest.mark.parametrize("unfinished", [1,2])
def test_original_finalizations_are_preserved(scope, unfinished):
    from node_overlap_attempt import require_unfinished

    identity, _, nodes, _ = scope
    tenant,epoch,_,_ = identity
    operation = str(uuid4())
    certificate = digest(str(unfinished).encode())
    with psycopg.connect(FULL) as setup:
        setup.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                      "VALUES(%s,%s,%s,%s,%s,'complete')",(operation,tenant+"/"+epoch,"b"*64,"c"*64,"d"*64))
        for node in nodes[unfinished:]:
            setup.execute("INSERT INTO sv_transition.closed_node_steps VALUES (%s,%s,%s,2,%s)",
                          (operation,node,certificate,"f"*64))
    with psycopg.connect(runtime_dsn()) as conn:
        for node in nodes[:unfinished]:
            require_unfinished(conn,tenant,epoch,node,2,certificate)
        for node in nodes[unfinished:]:
            with pytest.raises(ValueError,match="already closed"):
                require_unfinished(conn,tenant,epoch,node,2,certificate)
        assert conn.execute("SELECT count(*) FROM sv_transition.closed_node_steps WHERE operation=%s",
                            (operation,)).fetchone() == (len(nodes)-unfinished,)



def test_scoped_authority_and_one_use(scope):
    identity, versions, nodes, departed = scope
    with tempfile.TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(runtime_dsn()) as conn:
        trust = Path(home)
        keys = setup_keys(trust)
        for target, signed, ttl in [(departed,departed,120),(nodes[0],nodes[1],120),(nodes[0],nodes[0],-1)]:
            with pytest.raises(ValueError), conn.transaction():
                apply(conn,envelope(keys,signed,identity,ttl=ttl),trust,identity,versions,target)
        single = envelope(keys,nodes[0],identity)
        with conn.transaction():
            apply(conn,single,trust,identity,versions,nodes[0])
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            apply(conn,single,trust,identity,versions,nodes[0])
        # A second unfinished device has its own independently signed authority.
        with conn.transaction():
            apply(conn,envelope(keys,nodes[1],identity),trust,identity,versions,nodes[1])
        assert conn.execute("SELECT count(*) FROM sv_transition.overlap_attempts "
                            "WHERE node_id=ANY(%s) AND archive_sha IS NULL",(nodes[:2],)).fetchone() == (2,)


def test_killed_owner_and_concurrent_successor(scope):
    identity,versions,nodes,_ = scope
    node = nodes[2]
    with tempfile.TemporaryDirectory(dir="/var/lib") as home:
        trust = Path(home)
        keys = setup_keys(trust)
        before = envelope(keys,node,identity,ttl=8)
        parent = json.loads(before[0])["attemptId"]
        public_input = dict(scope=identity,versions=versions,node=node,
                            grant=[r.hex() for r in before],trust=home)
        child = subprocess.Popen([sys.executable,__file__,"holder"],stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE,text=True)
        try:
            child.stdin.write(json.dumps(public_input)+"\n")
            child.stdin.flush()
            signal, pid = child.stdout.readline().split()
            assert signal == "RECORDED" and pid.isdecimal()
            child.kill()
            assert child.wait(timeout=15) != 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        with psycopg.connect(runtime_dsn(),autocommit=True) as observer:
            deadline = time.monotonic() + 5
            while observer.execute("SELECT 1 FROM pg_stat_activity WHERE pid=%s",(int(pid),)).fetchone():
                assert time.monotonic() < deadline, "killed DB session still holds admission"
                time.sleep(0.05)
        with psycopg.connect(runtime_dsn()) as conn:
            resume_live(conn,json.loads(before[0]),*before)
            with pytest.raises(ValueError), conn.transaction():
                resume_live(conn,json.loads(before[0]),before[0],b"other signature")
        expires = datetime.fromisoformat(json.loads(before[0])["expiresAt"])
        time.sleep(max(0,(expires-datetime.now(timezone.utc)).total_seconds()) + 0.05)
        with psycopg.connect(runtime_dsn()) as conn:
            with pytest.raises(ValueError,match="expired"), conn.transaction():
                resume_live(conn,json.loads(before[0]),*before)
        link = dict(attemptId=parent,recordSha256=attempt_record_sha256(*before),hostStateSha256=OBSERVED)
        with psycopg.connect(runtime_dsn()) as conn:
            with pytest.raises(ValueError), conn.transaction():
                apply(conn,envelope(keys,node,identity,supersedes=link),trust,identity,versions,node,"f"*64)
        grants = [envelope(keys,node,identity,ttl=4,supersedes=link) for _ in range(2)]
        sync = threading.Barrier(2)
        def contend(new):
            with psycopg.connect(runtime_dsn()) as conn:
                sync.wait(timeout=10)
                try:
                    apply(conn,new,trust,identity,versions,node)
                except (ValueError,psycopg.errors.LockNotAvailable,psycopg.errors.UniqueViolation):
                    conn.rollback()
                    return False
                conn.commit()
                return True
        with ThreadPoolExecutor(2) as pool:
            won = list(pool.map(contend,grants))
        assert sorted(won) == [False,True]
        winner = json.loads(grants[won.index(True)][0])["attemptId"]
        winning_grant = grants[won.index(True)]
        deadline = datetime.fromisoformat(json.loads(winning_grant[0])["expiresAt"])
        time.sleep(max(0,(deadline-datetime.now(timezone.utc)).total_seconds()) + 0.05)
        second_link = dict(attemptId=winner, recordSha256=attempt_record_sha256(*winning_grant),
                           hostStateSha256=OBSERVED)
        with psycopg.connect(runtime_dsn()) as db, pytest.raises(ValueError, match="predecessor|superseded"):
            apply(db,envelope(keys,node,identity,supersedes=second_link),trust,identity,versions,node)

        with psycopg.connect(runtime_dsn()) as conn:
            assert conn.execute("SELECT grant_bytes, signatures, superseded_by::text FROM "
                                "sv_transition.overlap_attempts WHERE attempt_id=%s",(parent,)).fetchone() == (*before,winner)
            assert conn.execute("SELECT predecessor::text,archive_sha FROM sv_transition.overlap_attempts "
                                "WHERE attempt_id=%s",(winner,)).fetchone() == (parent,None)


def test_expired_attempt_needs_its_archive_and_live_signed_final_floor(scope, monkeypatch):
    import peer_policy_phase as phase
    import node_overlap_command as cp
    from lan_pki import ca_pair, fingerprint, issue, pem
    from cryptography.exceptions import InvalidSignature

    identity, versions, nodes, _ = scope
    tenant, epoch, _, _ = identity
    node = nodes[3]
    leaf = Ed25519PrivateKey.generate()
    cert = issue(*ca_pair(),leaf.public_key(),f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}",
                 address="192.0.2.10")
    manifest = dict(tenantId=tenant,recoveryEpoch=epoch,nodeId=node,nextNodeCertificateSHA256=fingerprint(cert),
                    finalPeerPolicySHA256="c"*64,finalPeerPolicyVersion=3)
    journal = dict(phase="finalized",proposalDigest=digest(b"proposal"),receipt={"installed":"fixture"},
                   targetContext={"identity":"fixture"})
    archive = digest(b"completed archive")
    mode = "good"

    def inspect_only(config, requested_node, request):
        assert requested_node == node and request["action"] == "settle"
        proof = dict(schemaVersion="saintvision-node-peer-policy-floor:2",tenantId=tenant,nodeId=node,
                     recoveryEpoch=epoch,nonce=request["nonce"],observedAt=int(time.time()),
                     certificateDER_SHA256=fingerprint(cert),peerPolicyVersion=3,
                     peerPolicySHA256="c"*64,floorSHA256="d"*64,journalIdentitySHA256="e"*64,
                     journalUID=1000,servingPID=1,servingProcessSHA256="f"*64,
                     servingExecutableSHA256="a"*64,plainServingProcess=True)
        if mode == "overlap":
            proof["peerPolicyVersion"] -= 1
        proof["nodeSignature"] = leaf.sign(phase.DOMAIN+phase.floor_canonical(proof)).hex()
        if mode == "unsigned":
            proof["nodeSignature"] = "00"*64
        return dict(attemptId=str(uuid4()) if mode=="other-archive" else request["attemptId"],
                    grantSha256=request["grantSha256"],archiveSHA256=archive,journal=journal,floor=proof)

    monkeypatch.setattr(cp,"remote",inspect_only)
    with tempfile.TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(runtime_dsn()) as conn:
        trust = Path(home)
        raw,sig = envelope(setup_keys(trust),node,identity,ttl=2,fields=dict(
            proposalSha256=journal["proposalDigest"],installationSha256=digest(phase.canonical(journal["receipt"])),
            hostContextSha256=digest(phase.canonical(journal["targetContext"])),
            approvalFloor=dict(journalIdentitySHA256="e"*64,servingExecutableSHA256="a"*64)))
        doc = json.loads(raw)
        apply(conn,(raw,sig),trust,identity,versions,node)
        conn.commit()
        until = datetime.fromisoformat(doc["expiresAt"])
        time.sleep(max(0,(until-datetime.now(timezone.utc)).total_seconds())+0.05)
        def inspect():
            return cp.settled({},conn,doc,raw,sig,manifest,{"node-cert.pem":pem(cert)},node)
        for mode in ("other-archive","unsigned","overlap"):
            with pytest.raises((ValueError,InvalidSignature)), conn.transaction():
                inspect()
            assert conn.execute("SELECT archive_sha FROM sv_transition.overlap_attempts WHERE attempt_id=%s",
                                (doc["attemptId"],)).fetchone() == (None,)
        mode = "good"
        assert inspect() == inspect() == {"attemptId":doc["attemptId"],"archiveSHA256":archive}


if __name__ == "__main__" and sys.argv[1:] == ["holder"]:
    args = json.loads(input())
    with psycopg.connect(runtime_dsn()) as conn:
        apply(conn,[bytes.fromhex(x) for x in args["grant"]],Path(args["trust"]),
              args["scope"],args["versions"],args["node"])
        conn.commit()
        raw,sig = [bytes.fromhex(x) for x in args["grant"]]
        resume_live(conn,json.loads(raw),raw,sig)
        print("RECORDED",conn.info.backend_pid,flush=True)
        sys.stdin.readline()

