"""PG16 with a real inv-node process, signed floor and mTLS challenge."""

from datetime import datetime, timezone, timedelta
from pathlib import Path
import json, os, time, subprocess, socket, hashlib
from uuid import uuid4
from types import SimpleNamespace
import pytest, psycopg
from psycopg import sql
from inv.node_channels import node_uri, provision_channel
from inv.node_transport import NodeTLSClient
from inv.node_renewal import Renewal
from inv.tooling import NodePrincipal
from inv.errors import DomainError
from inv.ids import new_id
from pki_support import issue, authority, credentials
from test_postgres import planned, reserve, release
from test_containment import operators
from test_approvals import approval
from test_regular_renewal_fence import scope, blocked
from tools.node_renewal_stop import Challenge, binding, issue as sign_stop

pytestmark = pytest.mark.postgres


def test_two_person_quarantine(approval):
    a = operators(approval)
    r, _ = scope(a.e)
    r.hold()
    r.begin_restart()
    evidence = dict(
        mode="quarantine-before-revoke",
        stoppedInterval="after-container-stop-without-floor",
        certificate=r.status()["certificate_sha256"],
        channelVersion=1,
    )
    data = dict(
        nodeId=a.e.node,
        operation="quarantine",
        expectedVersion=0,
        reasonCode="incident",
        quarantine=evidence,
    )
    requester = a.people["requester"]
    aid = a.control_approvals.propose(requester, data, "request")["approvalId"]
    for voter in ("alice", "carol"):
        with pytest.raises(ValueError):
            r.handoff()
        person = a.people[voter]
        challenge = a.control_approvals.challenge(person, aid)
        a.control_approvals.decide(person, aid, dict(challenge, decision="approve"), voter)
    a.ops.change(
        requester,
        "quarantine",
        dict(expectedVersion=0, reasonCode="incident", quarantine=evidence, approvalId=aid),
        "execute",
        a.e.node,
    )
    assert r.handoff() == "isolated" and blocked(a.e)
    other, _ = scope(a.e, new_id("nod"))
    assert other.hold() == "waiting"


def test_stop_boundary(env, tmp_path):
    e = env
    n = NodePrincipal(e.tenant, e.node)
    ca = authority()
    leaf = issue(ca, node_uri(n, e.epoch), server=True)
    cp = issue(ca, f"spiffe://saintvision.ai/tenant/{e.tenant}/control-plane/epoch/{e.epoch}")
    client = NodeTLSClient(**credentials(tmp_path, ca, cp))
    state = tmp_path / "node"
    state.mkdir(mode=0o700)

    def write(name, body):
        path = state / name
        path.write_bytes(body)
        path.chmod(0o600)

    for name, body in [
        ("node-cert.pem", leaf.pem),
        ("node-key.pem", leaf.private),
        ("ca.pem", ca.pem),
        ("signer.pub", cp.key.public_key().public_bytes_raw()),
    ]:
        write(name, body)

    def policy(version):
        return json.dumps(
            dict(
                version=version,
                tenantId=e.tenant,
                nodeId=e.node,
                recoveryEpoch=e.epoch,
                expiresAt=(datetime.now(timezone.utc) + timedelta(hours=1))
                .isoformat()
                .replace("+00:00", "Z"),
                clientFingerprints=[cp.fingerprint],
            ),
            sort_keys=True,
            separators=(",", ":"),
        ).encode()

    target_policy = policy(2)
    current_policy = policy(1)
    write("peer-policy.json", current_policy)
    proposal = json.dumps(dict(tenantId=e.tenant, nodeId=e.node, recoveryEpoch=e.epoch,
        nextNodeCertificateSHA256=leaf.fingerprint, overlapPeerPolicyVersion=1,
        overlapPeerPolicySHA256=hashlib.sha256(current_policy).hexdigest(),
        overlapExpiresAt=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())).encode()
    proposal_sha = hashlib.sha256(proposal).hexdigest()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    def docker(*args):
        return subprocess.check_output(["docker", *args], text=True, timeout=35).strip()

    args = [
        "--tenant",
        e.tenant,
        "--node",
        e.node,
        "--epoch",
        e.epoch,
        "--state",
        "/state/journal",
        "--peer-policy",
        "/state/peer-policy.json",
        "--tls-cert",
        "/state/node-cert.pem",
        "--tls-key",
        "/state/node-key.pem",
    ]
    cid = docker(
        "run",
        "-d",
        "--network",
        "host",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--read-only",
        "-v",
        os.environ["INV_NODE_BINARY"] + ":/inv-node:ro",
        "-v",
        str(state) + ":/state",
        "alpine:3.21",
        "/inv-node",
        "--serve",
        *args,
        "--public-key",
        "/state/signer.pub",
        "--client-ca",
        "/state/ca.pem",
        "--profile",
        "lan-observe-v1",
        "--image",
        "sha256:" + "a" * 64,
        "--executable",
        "/fixture",
        "--listen",
        f"127.0.0.1:{port}",
    )

    def observe(nonce):
        return json.loads(
            docker(
                "exec",
                cid,
                "/inv-node",
                "--observe-peer-policy-floor",
                *args,
                "--peer-floor-nonce",
                nonce,
            )
        )

    def ready():
        for _ in range(100):
            if docker("logs", cid).count('"listening"') >= ready.count:
                return
            time.sleep(0.1)
        pytest.fail("Node readiness deadline")

    ready.count = 1
    try:
        ready()
        attempt = uuid4()
        with psycopg.connect(e.owner) as c:
            c.execute(
                sql.SQL("GRANT inv_renewal_worker TO {} WITH INHERIT FALSE").format(
                    sql.Identifier(e.runtime_role)
                )
            )
            provision_channel(
                c,
                n,
                epoch=e.epoch,
                endpoint=f"https://127.0.0.1:{port}",
                certificate_der=leaf.der,
                expected_version=0,
            )
            c.execute(
                """INSERT INTO inv.node_renewal_scopes VALUES (%s,%s,%s,%s,%s,'finalize',2,%s,%s,1,%s::regrole::oid,%s,%s)""",
                (
                    attempt,
                    e.tenant,
                    e.node,
                    e.epoch,
                    "a" * 64,
                    leaf.fingerprint,
                    hashlib.sha256(target_policy).hexdigest(),
                    e.runtime_role,
                    cid,
                    proposal_sha,
                ),
            )
        r = Renewal(e.db, n, attempt, "a" * 64, "finalize")
        hold = planned(e)
        r.hold()
        r.begin_restart()

        def request():
            q = Challenge(binding(*r.key, cid, proposal_sha), observe)
            return q, sign_stop(r, q.request, leaf.pem, cp.key, proposal=proposal)

        q, lost = request()
        assert blocked(e)
        with pytest.raises(ValueError, match="outstanding stop reply"):
            request()
        time.sleep(max(0, lost["body"]["expiresAt"] - time.time() + 0.1))
        with pytest.raises(ValueError):
            q.consume(lost, cp.key.public_key())
        assert r.verify(observe, leaf.pem, client) == "unchanged" and blocked(e)
        assert r.verify(observe, leaf.pem, client) == "unchanged" and blocked(e)
        with psycopg.connect(e.owner) as c:
            assert c.execute(
                "SELECT count(*) FROM inv.renewal_stop_events WHERE attempt_id=%s AND kind='unchanged'",
                (attempt,),
            ).fetchone() == (1,)
        stale = Challenge(binding(*r.key, cid, proposal_sha), observe)
        with pytest.raises(ValueError, match="original renewal proposal"):
            sign_stop(r, stale.request, leaf.pem, cp.key, proposal=b"changed")
        q, reply = request()
        assert q.request["nonce"] != lost["body"]["nonce"]
        with pytest.raises(DomainError, match="RES-0006"):
            reserve(e, hold)
        other, _ = scope(e, new_id("nod"))
        resource = new_id("res")
        with psycopg.connect(e.owner) as c:
            c.execute(
                "INSERT INTO inv.resources VALUES (%s,%s,%s,'cpu',10,10)",
                (e.tenant, resource, other.node.node_id),
            )
        alt = SimpleNamespace(**(vars(e) | dict(resource=resource, node=other.node.node_id)))
        release(alt, reserve(alt, planned(e)))
        q.consume(reply, cp.key.public_key())
        with pytest.raises(ValueError):
            q.consume(reply, cp.key.public_key())
        deadline = reply["body"]["expiresAt"]
        time.sleep(max(0, deadline - time.time() - 6))
        command = json.loads(docker("inspect", "--format", "{{json .Config.Cmd}}", cid))
        assert command[:2] == ["/inv-node", "--serve"]
        report = json.loads(docker("exec", cid, "/inv-node", "--adoption-check", *command[2:]))
        assert report["Ready"] is True and report["Items"] == []
        assert report["BinarySHA256"] == q.request["floor"]["servingExecutableSHA256"]
        q.before_stop(cid)
        with pytest.raises(ValueError):
            q.before_stop(cid)
        with pytest.raises(ValueError, match="window"):
            r.verify(observe, leaf.pem, client)
        # Keep the old service suspended through the expiry boundary. Docker
        # must finish the in-flight stop before we start the same container.
        docker("kill", "--signal", "STOP", cid)
        assert time.time() < deadline
        docker("stop", "--timeout", "8", cid)
        assert time.time() > deadline
        assert blocked(e)
        with pytest.raises(subprocess.CalledProcessError):
            r.verify(observe, leaf.pem, client)
        write("peer-policy.json", target_policy)
        docker("start", cid)
        ready.count = 2
        ready()

        class Lost:
            def probe(self, *args):
                raise TimeoutError

        with pytest.raises(TimeoutError):
            r.verify(observe, leaf.pem, Lost())
        assert blocked(e)
        assert r.verify(observe, leaf.pem, client) == "verified"
        assert not blocked(e)
        release(e, reserve(e, hold))
    finally:
        docker("rm", "-f", cid)


def test_0076_roundtrip_and_history(postgres):
    from pg_full_schema import upgrade, migrate
    from psycopg.conninfo import make_conninfo

    admin = os.environ["INV_TEST_ADMIN_DSN"]
    dbname = "fixture_renewal_" + uuid4().hex
    dsn = make_conninfo(admin, dbname=dbname)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(dbname)))
    try:
        upgrade(dsn, "0076_node_renewal_fence")
        migrate(dsn, "downgrade", "0075_long_running_executions")
        with psycopg.connect(dsn) as c:
            assert c.execute(
                "SELECT to_regclass('inv.node_renewal_fences'),has_schema_privilege('inv_renewal_worker','inv','USAGE')"
            ).fetchone() == (None, False)
        upgrade(dsn, "0076_node_renewal_fence")
        with psycopg.connect(dsn) as c:
            tenant, epoch, node, attempt = uuid4(), uuid4(), new_id("nod"), uuid4()
            c.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
            c.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                (tenant, node, epoch),
            )
            c.execute(
                """INSERT INTO inv.node_renewal_scopes VALUES (%s,%s,%s,%s,repeat('a',64),'install',1,repeat('b',64),repeat('c',64),1,current_user::regrole::oid)""",
                (attempt, tenant, node, epoch),
            )
        with pytest.raises(subprocess.CalledProcessError) as error:
            migrate(dsn, "downgrade", "0075_long_running_executions")
        assert b"renewal scope or evidence requires preservation" in error.value.stderr
        with psycopg.connect(dsn) as c:
            assert c.execute("SELECT attempt_id FROM inv.node_renewal_scopes").fetchall() == [
                (attempt,)
            ]
        upgrade(dsn)
        migrate(dsn, "downgrade", "0077_operator_quarantine")
        upgrade(dsn)
        from tools.collect_rls_evidence import TABLE_QUERY, SCHEMAS

        census = json.loads(
            (Path(__file__).resolve().parents[2] / "tools/rls-table-census.json").read_bytes()
        )
        with psycopg.connect(dsn) as c:
            actual = sorted(a + "." + b for a, b, *_ in c.execute(TABLE_QUERY, (list(SCHEMAS),)))
            assert actual == census["tables"]
            assert c.execute(
                "SELECT relrowsecurity,relforcerowsecurity FROM pg_class WHERE oid='inv.renewal_stop_events'::regclass"
            ).fetchone() == (True, True)
            c.execute(
                "INSERT INTO inv.node_renewal_fences(attempt_id,tenant_id,node_id,wait_until) VALUES(%s,%s,%s,clock_timestamp()+interval '1 minute')",
                (attempt, tenant, node),
            )
            c.execute(
                """INSERT INTO inv.renewal_stop_events(attempt_id,nonce,kind,process_sha256,executable_sha256,evidence_sha256,expires_at)
                VALUES(%s,repeat('a',64),'issued',repeat('b',64),repeat('c',64),repeat('d',64),clock_timestamp()+interval '20 seconds')""",
                (attempt,),
            )
        with pytest.raises(subprocess.CalledProcessError) as error:
            migrate(dsn, "downgrade", "0077_operator_quarantine")
        assert b"preserve renewal stop history" in error.value.stderr
        with psycopg.connect(dsn) as c:
            assert c.execute(
                "SELECT attempt_id,kind,evidence_sha256 FROM inv.renewal_stop_events"
            ).fetchall() == [(attempt, "issued", "d" * 64)]
    finally:
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


@pytest.mark.parametrize(
    "field",
    [
        "nonce",
        "tenant",
        "epoch",
        "node",
        "batch",
        "attempt",
        "publication",
        "container",
        "proposal",
        "expiresAt",
        "domain",
    ],
)
def test_wrong_stop_authority(field):
    from tools.node_renewal_stop import canonical, DOMAIN, TTL
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signer = Ed25519PrivateKey.generate()
    q = Challenge(
        binding(uuid4(), uuid4(), "node1", uuid4(), "a" * 64, "install", "b" * 64, "c" * 64),
        lambda _: {},
    )
    now = int(time.time())
    body = dict(q.request, issuedAt=now, expiresAt=now + TTL)
    if field != "domain":
        body[field] = "different" if field != "expiresAt" else now - 1
    signature = signer.sign((b"other" if field == "domain" else DOMAIN) + canonical(body))
    with pytest.raises(ValueError):
        q.consume(dict(body=body, signature=signature.hex()), signer.public_key())
    with pytest.raises(ValueError):
        q.before_stop("b" * 64)


from test_long_run_sessions_real_pg import session
from test_tool_admission import gateway


def test_session_outlives_delivery(session, monkeypatch):
    """A contradictory delivery must not hide the still-open 0075 session."""
    from db_integrity import suspended_triggers
    from tools.node_work_preflight import check_pending_work, PendingWorkError
    from inv import containment
    from psycopg.rows import dict_row

    e = session.e
    with psycopg.connect(e.owner) as c:
        with c.transaction(force_rollback=True):
            with suspended_triggers(c, "inv.execution_deliveries", "delivery_guard"):
                assert (
                    c.execute(
                        "UPDATE inv.execution_deliveries SET phase='stopped' WHERE command_id=%s",
                        (session.command_id,),
                    ).rowcount
                    == 1
                )
            with pytest.raises(PendingWorkError, match="execution session"):
                check_pending_work(c, e.tenant, [e.node])
            # Isolate the session count from all the ordinary lease/run checks.
            monkeypatch.setattr(
                containment,
                "pending",
                lambda *_: dict(activeLeases=0, pendingDeliveries=0, unsettledRuns=0),
            )
            c.row_factory = dict_row
            with pytest.raises(DomainError, match="LEASE-0003"):
                containment.require_idle_node(c, e.node, statuses=("online", "draining"))
