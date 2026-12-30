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

from node_overlap_attempt import admit
from node_overlap_authorization import PURPOSE, VOTE, attempt_record_sha256
from node_overlap_recovery import canonical, remaining_fleet
from node_transition_approval import digest

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ["TRANSITION_FIXTURE_DSN"]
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
    return issuer, voters


def envelope(keys, node, scope, *, ttl=120, supersedes=None):
    issuer, voters = keys
    tenant, epoch, origin, tip = scope
    now = datetime.now(timezone.utc)
    grant = dict(purpose=PURPOSE, requester=str(uuid4()), attemptId=str(uuid4()), tenant=tenant,
                 epoch=epoch, nodeId=node, originalCommitSha256=origin, withdrawalTip=tip,
                 approvalFloor={}, channelVersion=2, supersedes=supersedes,
                 issuedAt=now.isoformat(), expiresAt=(now+timedelta(seconds=ttl)).isoformat(),
                 certificateNotAfter=(now+timedelta(days=1)).isoformat())
    for field in ("proposalSha256","commitSha256","installationSha256","finalPolicySha256",
                  "certificateSha256","hostContextSha256"):
        grant[field] = digest((field+node).encode())
    raw = canonical(grant)
    signatures = canonical(dict(issuer=issuer.sign(PURPOSE.encode()+b"\0"+raw).hex(), approvals={
        person: key.sign(VOTE.encode()+b"\0"+raw).hex() for person,key in voters.items()}))
    return raw, signatures


@pytest.fixture(scope="module")
def scope():
    assert os.environ["WITHDRAWAL_DISPOSABLE"] == "1"
    with psycopg.connect(DSN) as conn:
        conn.execute((ROOT/"deploy/lan/transition/node_overlap_attempts.sql").read_text())
        row, = conn.execute("SELECT tenant::text,epoch::text,original_commit,receipt,removed_node "
                            "FROM sv_transition.membership_withdrawals").fetchall()
        tenant,epoch,origin,receipt,removed = row
        versions = {r["nodeId"]:r["channelVersion"] for r in receipt["remaining"]}
        versions[removed] = 2
        members, tip = remaining_fleet(conn,tenant,epoch,origin,versions)
        assert removed not in members and len(members) == 4
    return (tenant,epoch,origin,tip),versions,sorted(members),removed


def apply(conn, grant, trust, scope, versions, node, observation=OBSERVED):
    tenant,epoch,origin,expected_tip = scope
    members,tip = remaining_fleet(conn,tenant,epoch,origin,versions)
    assert tip == expected_tip
    admit(conn,*grant,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,tip=tip,
          members=members,observed_state=observation)


def test_scoped_authority_and_one_use(scope):
    identity, versions, nodes, departed = scope
    with tempfile.TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(DSN) as conn:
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
        before = envelope(keys,node,identity,ttl=3)
        parent = json.loads(before[0])["attemptId"]
        public_input = dict(scope=identity,versions=versions,node=node,
                            grant=[r.hex() for r in before],trust=home)
        child = subprocess.Popen([sys.executable,__file__,"holder"],stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE,text=True)
        try:
            child.stdin.write(json.dumps(public_input)+"\n")
            child.stdin.flush()
            assert child.stdout.readline().strip() == "RECORDED"
            child.kill()
            assert child.wait(timeout=15) != 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        expires = datetime.fromisoformat(json.loads(before[0])["expiresAt"])
        time.sleep(max(0,(expires-datetime.now(timezone.utc)).total_seconds()) + 0.05)
        link = dict(attemptId=parent,recordSha256=attempt_record_sha256(*before),hostStateSha256=OBSERVED)
        with psycopg.connect(DSN) as conn:
            with pytest.raises(ValueError), conn.transaction():
                apply(conn,envelope(keys,node,identity,supersedes=link),trust,identity,versions,node,"f"*64)
        grants = [envelope(keys,node,identity,supersedes=link) for _ in range(2)]
        sync = threading.Barrier(2)
        def contend(new):
            with psycopg.connect(DSN) as conn:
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
        with psycopg.connect(DSN) as conn:
            assert conn.execute("SELECT grant_bytes, signatures, superseded_by::text FROM "
                                "sv_transition.overlap_attempts WHERE attempt_id=%s",(parent,)).fetchone() == (*before,winner)
            assert conn.execute("SELECT predecessor::text,archive_sha FROM sv_transition.overlap_attempts "
                                "WHERE attempt_id=%s",(winner,)).fetchone() == (parent,None)


if __name__ == "__main__" and sys.argv[1:] == ["holder"]:
    args = json.loads(input())
    with psycopg.connect(DSN) as conn:
        apply(conn,[bytes.fromhex(x) for x in args["grant"]],Path(args["trust"]),
              args["scope"],args["versions"],args["node"])
        conn.commit()
        print("RECORDED",flush=True)
        sys.stdin.readline()

