"""Real PostgreSQL admission races. The Node transport below is a fixture."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from threading import Barrier
from uuid import uuid4
import time
import pytest
import psycopg
from psycopg import sql
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID
from inv.node_channels import provision_channel, node_uri
from inv.tooling import NodePrincipal
from inv.node_renewal import Renewal, admission_closed
from inv.ids import new_id
from inv.errors import DomainError
from test_postgres import planned, reserve, release
from deploy.lan.peer_policy_phase import INSTANCE_DOMAIN as DOMAIN, floor_canonical

pytestmark = pytest.mark.postgres


def scope(e, node=None, *, prior_version=0):
    n = NodePrincipal(e.tenant, node or e.node)
    key = Ed25519PrivateKey.generate()
    cert = fixture_leaf(e, n, key, 123)
    digest = cert.fingerprint(hashes.SHA256()).hex()
    attempt = uuid4()
    with psycopg.connect(e.owner) as c:
        c.execute(
            sql.SQL("GRANT inv_renewal_worker TO {} WITH INHERIT FALSE").format(
                sql.Identifier(e.runtime_role)
            )
        )
        if node:
            c.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES (%s,%s,'online',%s,0)",
                (e.tenant, node, e.epoch),
            )
        provision_channel(
            c,
            n,
            epoch=e.epoch,
            endpoint="https://192.0.2.1",
            certificate_der=cert.public_bytes(serialization.Encoding.DER),
            expected_version=prior_version,
        )
        c.execute(
            """INSERT INTO inv.node_renewal_scopes VALUES
            (%s,%s,%s,%s,%s,'finalize',3,%s,%s,%s,%s::regrole::oid,repeat('1',64),repeat('2',64))""",
            (attempt, e.tenant, n.node_id, e.epoch, "a" * 64, digest, "b" * 64, prior_version + 1, e.runtime_role),
        )

    def floor(nonce,prior=False):
        f = dict(
            schemaVersion="saintvision-node-peer-policy-floor:3",
            tenantId=e.tenant,
            nodeId=n.node_id,
            recoveryEpoch=e.epoch,
            nonce=nonce,
            observedAt=int(time.time()),
            certificateDER_SHA256=digest,
            peerPolicyVersion=2 if prior else 3,
            peerPolicySHA256="b" * 64,
            floorSHA256="c" * 64,
            journalIdentitySHA256="d" * 64,
            journalUID=1000,
            servingPID=1,
            servingProcessSHA256="e"*64,servingInstanceSHA256=("9" if prior else "8")*64,
            servingExecutableSHA256="f" * 64,
            plainServingProcess=True,
        )
        return dict(f, nodeSignature=key.sign(DOMAIN + floor_canonical(f)).hex())

    class Transport:
        def probe(self, proof, request):
            return dict(
                request,
                tenantId=e.tenant,
                nodeId=n.node_id,
                recoveryEpoch=e.epoch,
                profileVersion="lan-workspace-v1",
                observedAt=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )

    return Renewal(e.db, n, attempt, "a" * 64, "finalize"), (
        floor,
        cert.public_bytes(serialization.Encoding.PEM),
        Transport(),
    )


def stop_window(r,proof):
    from tools.node_renewal_stop import Challenge,binding,issue
    key=Ed25519PrivateKey.generate()
    q=Challenge(binding(*r.key,"1"*64,"2"*64),lambda nonce:proof[0](nonce,True))
    reply=issue(r,q.request,proof[1],key)
    q.consume(reply,key.public_key())
    with pytest.raises(ValueError,match="spent"):
        q.consume(reply,key.public_key())
    with pytest.raises(ValueError,match="window"):
        r.verify(*proof)
    time.sleep(max(0,reply["body"]["expiresAt"]-time.time()+0.1))

def blocked(e):
    with e.db.transaction(e.tenant) as c:
        return admission_closed(c, e.tenant, e.node)


def test_gap_failure_and_same_attempt_recovery(env):
    e = env
    r, proof = scope(e)
    run = planned(e)

    def restart(*key):
        assert key == r.key
        with pytest.raises(DomainError, match="RES-0006"):
            reserve(e, run)
        raise RuntimeError("restart failed")

    with pytest.raises(RuntimeError, match="restart failed"):
        r.publish(restart, client=proof[2])
    assert blocked(e)
    with pytest.raises(ValueError, match="quarantine"):
        r.handoff()
    stop_window(r,proof)
    with pytest.raises(ValueError):
        r.verify(lambda nonce: proof[0]("0" * 64), *proof[1:])
    assert blocked(e)
    assert Renewal(e.db, r.node, *[r.key[i] for i in (0, 4, 5)]).verify(*proof) == "verified"
    assert not blocked(e)
    release(e, reserve(e, run))


def test_timeout_preserves_active_lease(env):
    r, proof = scope(env)
    lease = reserve(env, planned(env))
    assert r.publish(lambda *_: pytest.fail("busy restart"), client=proof[2], seconds=1) == "abandoned"
    assert not blocked(env)
    release(env, lease)


def test_quarantine_frees_tenant_slot_but_never_opens_device(env):
    r, _ = scope(env)
    other, _ = scope(env, new_id("nod"))
    r.hold()
    r.begin_restart()
    with psycopg.connect(env.owner) as c:
        c.execute("UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s", (env.node,))
    assert r.handoff() == "isolated"
    assert other.hold() == "waiting"
    assert blocked(env)
    with pytest.raises(ValueError):
        r.begin_restart()


def test_revoked_restart_requires_handoff_before_survivor_hold(env):
    from inv.node_channels import NodeChannels, revoke_channel

    removed, _ = scope(env)
    survivor, _ = scope(env, new_id("nod"))
    removed.hold()
    removed.begin_restart()
    with psycopg.connect(env.owner) as conn:
        conn.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
                     (env.tenant, env.node))
        assert revoke_channel(conn, removed.node, expected_version=1) == 2
    with pytest.raises(psycopg.errors.UniqueViolation):
        survivor.hold()
    assert removed.status()["phase"] == "restarting"
    assert removed.handoff() == "isolated"
    assert survivor.hold() == "waiting"
    assert blocked(env)
    with pytest.raises(DomainError, match="NODE-0033"):
        NodeChannels(env.db).snapshot(removed.node, observation_only=True)


def test_concurrent_renewals(env):
    first, _ = scope(env)
    second, _ = scope(env, new_id("nod"))
    b = Barrier(2)

    def start(r):
        b.wait(timeout=10)
        try:
            return r.hold()
        except psycopg.errors.UniqueViolation:
            return "busy"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(start, [first, second])) == ["busy", "waiting"]


def test_no_forged_phase_or_history_loss(env):
    r, _ = scope(env)
    with psycopg.connect(env.owner, autocommit=True) as c:
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute(
                """INSERT INTO inv.node_renewal_fences(attempt_id,tenant_id,node_id,wait_until,phase)
                VALUES (%s,%s,%s,clock_timestamp()+interval '1 minute','restarting')""",
                r.key[:3],
            )
        r.hold()
        for stmt in [
            "DELETE FROM inv.node_renewal_fences",
            "UPDATE inv.node_renewal_fences SET held_at=clock_timestamp()",
        ]:
            with pytest.raises(psycopg.errors.RaiseException):
                c.execute(stmt + " WHERE attempt_id=%s", r.key[:1])
    with env.db.transaction(env.tenant) as c:
        c.execute("SET LOCAL ROLE inv_renewal_worker")
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute(
                "UPDATE inv.node_renewal_fences SET phase='restarting' WHERE attempt_id=%s",
                r.key[:1],
            )
    assert blocked(env)


@pytest.mark.parametrize("step", ["waiting", "restarting", "heartbeat", "verified"])
def test_process_exit_preserves_committed_phase(env, step):
    import os, subprocess, sys
    from pathlib import Path
    import json

    r, proof = scope(env)
    # Terminate the process without closing the transaction or running finally.
    script = """
from inv.db import Database
from inv.node_renewal import Renewal
from inv.tooling import NodePrincipal
import json,os,sys
dsn,key,step=json.load(sys.stdin)
attempt,tenant,node,epoch,batch,pub=key
r=Renewal(Database(dsn,recovery_epoch=epoch),NodePrincipal(tenant,node),attempt,batch,pub)
if step in ('waiting','restarting'):
    r.hold()
    if step=='restarting':
        r.begin_restart()
elif step=='heartbeat':
    with r.db.transaction(tenant) as c:
        c.execute("INSERT INTO inv.node_renewal_checks(attempt_id,kind,floor_sha256,heartbeat_at) VALUES(%s,'healthy',%s,clock_timestamp())",(attempt,'a'*64))
        os._exit(37)
else:
    assert r.status()["phase"]=="verified"
os._exit(37)
"""
    if step in ("heartbeat", "verified"):
        r.hold()
        r.begin_restart()
        if step == "verified":
            stop_window(r,proof)
            r.verify(*proof)
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", script],
        input=json.dumps([env.runtime, r.key, step], default=str),
        text=True,
        env=dict(os.environ, PYTHONPATH=str(root / "services/control-plane/src")),
        timeout=30,
    )
    assert result.returncode == 37
    assert r.status()["phase"] == ("restarting" if step == "heartbeat" else step)
    assert blocked(env) == (step != "verified")
    if step == "waiting":
        r.begin_restart()
    if step != "verified":
        stop_window(r,proof)
        assert r.verify(*proof) == "verified"


def test_existing_drain_is_preserved(env):
    r, proof = scope(env)
    with psycopg.connect(env.owner) as c:
        c.execute("UPDATE inv.nodes SET status='draining' WHERE node_id=%s", (env.node,))
    r.hold()
    r.begin_restart()
    stop_window(r,proof)
    r.verify(*proof)
    with env.db.transaction(env.tenant) as c:
        assert (
            c.execute("SELECT status FROM inv.nodes WHERE node_id=%s", (env.node,)).fetchone()[
                "status"
            ]
            == "draining"
        )


def test_channel_provision_serializes_with_stop_observation(env, monkeypatch):
    """The stop issuer holds the Node. A concurrent CAS must not hold its channel."""
    from pathlib import Path
    from inv.containment import require_idle_node

    # Match python tools/lan_pilot.py even when no other test has imported its siblings.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import lan_pilot

    e = env
    renewal, (_, cert, _) = scope(e)
    der = x509.load_pem_x509_certificate(cert).public_bytes(serialization.Encoding.DER)
    state = {"tenantId": e.tenant, "epoch": e.epoch}
    node = {"nodeId": e.node}

    with psycopg.connect(e.owner) as writer, ThreadPoolExecutor(max_workers=1) as pool:
        writer.execute("SET LOCAL deadlock_timeout = '1s'")
        writer.execute("SET LOCAL lock_timeout = '5s'")
        writer.execute("SELECT set_config('inv.tenant_id', %s, true)", (e.tenant,))

        def provision():
            try:
                return stage()
            except BaseException:
                writer.rollback()
                raise

        def stage():
            row = lan_pilot._provision_row(writer, state, node)
            return provision_channel(
                writer, renewal.node, epoch=e.epoch, endpoint=row[4],
                certificate_der=der, expected_version=row[0],
            )

        with e.db.transaction(e.tenant) as stop:
            # For this diagnostic only, let the server detect a cycle before
            # the runtime's shorter lock budget masks it as ordinary contention.
            stop.execute("SET LOCAL lock_timeout = '4s'")
            stop.execute("SET LOCAL statement_timeout = '6s'")
            require_idle_node(stop, e.node, statuses=("online", "draining"))
            pending = pool.submit(provision)
            deadline = time.monotonic() + 5
            while not stop.execute(
                "SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s)) AS blocked",
                (writer.info.backend_pid,),
            ).fetchone()["blocked"]:
                if pending.done():
                    pytest.fail(f"provision did not wait for the node: {pending.result()}")
                assert time.monotonic() < deadline
                time.sleep(0.01)
            channel = stop.execute(
                "SELECT version FROM inv.node_channels WHERE node_id=%s AND enabled FOR SHARE",
                (e.node,),
            ).fetchone()
            assert channel["version"] == 1
        assert pending.result(timeout=6) == 2


def _offline(e):
    with psycopg.connect(e.owner) as c:
        c.execute("UPDATE inv.nodes SET status='offline' WHERE tenant_id=%s AND node_id=%s",
                  (e.tenant, e.node))


def _observation(e):
    with e.db.transaction(e.tenant) as c:
        return c.execute(
            """SELECT status,heartbeat_at,probe_started_at,
            (SELECT count(*) FROM inv.node_probes WHERE node_id=%s) AS probes
            FROM inv.nodes WHERE node_id=%s""", (e.node, e.node)
        ).fetchone()


def test_offline_authenticated_resume(env):
    r, proof = scope(env)
    _offline(env)
    before = _observation(env)
    assert r.hold(90) == "waiting"  # interrupted prior release
    deadline = r.status()["wait_until"]
    assert r.publish(lambda *_: None, client=proof[2], seconds=90) == "restarting"
    assert r.status()["wait_until"] == deadline
    after = _observation(env)
    assert after["status"] == "online" and after["heartbeat_at"] != before["heartbeat_at"]
    assert after["probes"] == before["probes"] + 1
    with pytest.raises(ValueError, match="expired waiting"):
        r.abandon()
    assert blocked(env)


def test_offline_refusal_atomic_and_abandon(env):
    r, proof = scope(env)
    _offline(env)
    before = _observation(env)

    class Unreachable:
        def probe(self, *_):
            raise TimeoutError()

    class WrongNonce:
        def probe(self, channel, request):
            return dict(proof[2].probe(channel, request), nonce="0" * 64)

    for client in (Unreachable(), WrongNonce()):
        with pytest.raises(DomainError, match="NODE-0050") as err:
            r.publish(lambda *_: pytest.fail("stop"), client=client)
        if isinstance(client, Unreachable):
            assert "recovery" in str(err.value)
        assert _observation(env) == before and r.status()["phase"] is None
        assert not blocked(env)
    assert r.hold(1) == "waiting"
    with pytest.raises(ValueError, match="expired waiting"):
        r.abandon()
    with pytest.raises(DomainError, match="recovery"):
        r.publish(lambda *_: pytest.fail("stop"), client=Unreachable())
    assert blocked(env)
    time.sleep(1.05)
    assert r.abandon() == "abandoned"
    assert not blocked(env) and _observation(env) == before


def test_offline_during_authenticated_probe(env):
    r, proof = scope(env)
    before = _observation(env)

    class Lost:
        def probe(self, channel, request):
            result = proof[2].probe(channel, request)
            _offline(env)
            return result

    with pytest.raises(DomainError, match="NODE-0062"):
        r.publish(lambda *_: pytest.fail("stop"), client=Lost())
    assert _observation(env) == dict(before, status="offline")
    assert not blocked(env) and r.status()["phase"] is None


def fixture_leaf(e, n, key, serial):
    now = datetime.now(timezone.utc)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "fixture")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(serial)
        .not_valid_before(now - timedelta(minutes=2))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(False, None), True)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(node_uri(n, e.epoch))]),
            False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .sign(key, None)
    )
    return cert
