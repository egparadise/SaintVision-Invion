"""Real command(), ledger, channels and signatures. Device proofs, file ownership and pilot file layout are stand-ins."""

import io, json, time
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4
import psycopg, pytest
from psycopg import sql
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.ids import new_id
from inv.node_channels import provision_channel, revoke_channel
from inv.tooling import NodePrincipal
from test_regular_renewal_fence import fixture_leaf
from test_tool_admission import gateway  # noqa: F401
from test_approvals import approval  # noqa: F401

pytestmark = pytest.mark.postgres
PEM, DER = serialization.Encoding.PEM, serialization.Encoding.DER
SPKI = serialization.PublicFormat.SubjectPublicKeyInfo


class Cut(Exception):
    pass


class World:
    def __init__(s, c, env, root, trust, mp):
        import node_transition_approval as auth, node_departure_receipt as rec, node_renewal_survivors as dep
        import peer_policy_phase as phase, node_transition_closure as closure

        s.c, s.env, s.dep, s.phase, s.auth = c, env, dep, phase, auth
        s.root = root
        root.mkdir()
        s.canon = lambda v: rec.canonical(v) + b"\n"
        s.ids = sorted(new_id("nod") for _ in range(5))
        s.keys = {n: Ed25519PrivateKey.generate() for n in s.ids}
        s.signing = Ed25519PrivateKey.generate()
        s.leaves = {n: {} for n in s.ids}
        s.ctl = {}
        s.now = datetime.now(timezone.utc)
        s.bundles_at = {}
        s.revoked = set()
        s.cut = None
        s.state = dict(
            tenantId=env.tenant,
            epoch=env.epoch,
            caBundleSHA256="e" * 64,
            adminDSN=env.owner,
            nodes=[dict(nodeId=n) for n in s.ids],
        )
        c.execute(
            "INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'zz') ON CONFLICT DO NOTHING", (env.tenant,)
        )
        c.execute(
            "INSERT INTO inv.tenant_controls(tenant_id,kill_switch) VALUES(%s,true) ON CONFLICT (tenant_id) DO UPDATE SET kill_switch=true",
            (env.tenant,),
        )
        for n in s.ids:
            c.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)",
                (env.tenant, n, env.epoch),
            )
            s.provision(n, 1)
        s.people = {}
        s.requester = str(uuid4())
        for who in (s.requester, str(uuid4()), str(uuid4())):
            asking = who == s.requester
            label = "requester" if asking else "approver"
            f = trust / ("requesters" if asking else "withdrawal-approvers") / who
            f.mkdir(parents=True)
            k = s.people[who] = Ed25519PrivateKey.generate()
            pub = k.public_key().public_bytes
            (f / (label + ".pub")).write_bytes(pub(PEM, SPKI))
            (f / (label + ".spki-sha256")).write_text(auth.digest(pub(DER, SPKI)))
            if not asking:
                (f / "custody").write_text("offline-independent")
        (root / "control-key.pem").write_bytes(
            s.signing.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        )
        s.set_ctl(1)
        (root / "arch").mkdir()

        @contextmanager
        def lock(p):
            yield

        def immutable(loc, data, publish):
            if loc.exists():
                assert loc.read_bytes() == data, "archive collision"
            else:
                loc.write_bytes(data)

        def atomic(p, data):
            if s.cut == "journal":
                s.cut = None
                raise Cut("journal")
            p.write_bytes(data)

        def load(p):
            s.loads += 1
            if s.cut == "between" and s.loads == 2:
                s.cut = None
                raise Cut("between")
            return s.state

        jp = lambda p: root / "journal.json"
        s.pilot = NS(
            leaf_writer=lock,
            load=load,
            _load_batch_journal=lambda p: json.loads(jp(p).read_bytes()),
            _batch_journal_path=jp,
            _batch_material=lambda p: s.bundles_at[str(p)],
            _assert_batch_journal=lambda *a, **k: None,
            _canonical_json=s.canon,
            configured_nodes=lambda st: st["nodes"],
            active_configured_nodes=lambda st: [n for n in st["nodes"] if not n.get("credentialRevoked")],
            node_by_id=lambda st, n: next(r for r in st["nodes"] if r["nodeId"] == n),
            _load_revocations=lambda p: s.revoked,
            _batch_archive_path=lambda p, b: root / "arch" / (b["batchId"] + ".json"),
            node_certificate_path=lambda p, st, n: root / (n["nodeId"] + ".pem"),
            fingerprint=lambda x: x.fingerprint(hashes.SHA256()).hex(),
            atomic_write=atomic,
            _current_finalized_batch=lambda *a: s.signing,
            _plain_cp_floor=lambda *a: None,
            _channel_row=lambda *a, **k: None,
            peer_phase=NS(
                strict=phase.strict, verify_floor=lambda *a, **k: None, match_floor=phase.match_floor
            ),
            worker_rotation=NS(
                _regular=Path.read_bytes,
                _require_settled_archive=lambda p: p.stat(),
                _history_bytes=lambda p, limit: p.read_bytes(),
                _immutable=immutable,
                _utc=lambda v: datetime.fromisoformat(v),
            ),
        )
        mp.setattr(closure, "verify_device_finalization", lambda *a: None)
        s.op = uuid4()
        c.execute(
            "INSERT INTO sv_transition.operations VALUES (%s,%s,repeat('a',64),'fixture',NULL,repeat('b',64),'complete')",
            (s.op, env.tenant + "/" + env.epoch),
        )

    def leaf(s, n, v):
        if v not in s.leaves[n]:
            s.leaves[n][v] = fixture_leaf(s.env, NodePrincipal(s.env.tenant, n), s.keys[n], v)
        return s.leaves[n][v]

    def control(s, v):
        if v not in s.ctl:
            s.ctl[v] = fixture_leaf(s.env, NodePrincipal(s.env.tenant, s.env.node), s.signing, 70 + v)
        return s.ctl[v]

    def set_ctl(s, v):
        (s.root / "control-cert.pem").write_bytes(s.control(v).public_bytes(PEM))

    def pin(s, x):
        return x.fingerprint(hashes.SHA256()).hex()

    def provision(s, n, v):
        provision_channel(
            s.c,
            NodePrincipal(s.env.tenant, n),
            epoch=s.env.epoch,
            endpoint="https://192.0.2.3",
            certificate_der=s.leaf(n, v).public_bytes(DER),
            expected_version=v - 1,
        )
        (s.root / (n + ".pem")).write_bytes(s.leaf(n, v).public_bytes(PEM))

    def batch(s, cur, ids, phase, staged, overlap=3600):
        bid = uuid4().hex
        ph = s.phase
        members = {}
        nxt = s.control(cur + 1)
        b = dict(
            tenantId=s.env.tenant,
            recoveryEpoch=s.env.epoch,
            caBundleSHA256="e" * 64,
            schemaVersion=ph.BATCH_SCHEMA,
            batchId=bid,
            nodes=[],
            overlapExpiresAt=(datetime.now(timezone.utc) + timedelta(seconds=overlap)).isoformat(),
            currentControlCertificateSHA256=s.pin(s.control(cur)),
            nextControlCertificateSHA256=s.pin(nxt),
        )
        for n in ids:
            sp = dict(
                schemaVersion=ph.SCHEMA,
                nodeId=n,
                rotationId=bid,
                tenantId=s.env.tenant,
                recoveryEpoch=s.env.epoch,
                currentChannelVersion=cur,
                targetChannelVersion=cur + 1,
                currentPeerPolicyVersion=2 * cur - 1,
                overlapPeerPolicyVersion=2 * cur,
                finalPeerPolicyVersion=2 * cur + 1,
                currentNodeCertificateSHA256=s.pin(s.leaf(n, cur)),
                nextNodeCertificateSHA256=s.pin(s.leaf(n, cur + 1)),
                nextControlCertificateSHA256=b["nextControlCertificateSHA256"],
            )
            for k in ph.PEER_FIELDS:
                sp.setdefault(k, "c" * 64)
            raw = s.canon(sp)
            members[n] = (
                raw,
                sp,
                {
                    "previous-node-cert.pem": s.leaf(n, cur).public_bytes(PEM),
                    "node-cert.pem": s.leaf(n, cur + 1).public_bytes(PEM),
                    "control-cert.pem": nxt.public_bytes(PEM),
                    "previous-peer-policy.json": b"p%d" % cur,
                    "peer-policy-final.json": b"p%d" % (cur + 1),
                },
            )
            b["nodes"].append(dict(nodeId=n, proposalDigest=s.auth.digest(raw)))
        for n in staged:
            s.provision(n, cur + 1)
        f = s.root / bid
        f.mkdir()
        s.bundles_at[str(f)] = (s.canon(b), b, members)
        s.cur = f
        s.journal(phase, staged)
        return f

    def journal(s, phase, staged):
        (s.root / "journal.json").write_bytes(
            s.canon(
                dict(
                    phase=phase,
                    stagedNodeIds=sorted(staged),
                    bundlePath=str(s.cur),
                    batchId=s.bundles_at[str(s.cur)][1]["batchId"],
                )
            )
        )

    def finalize(s, cur):
        raw, b, m = s.bundles_at[str(s.cur)]
        s.set_ctl(cur + 1)
        j = json.loads((s.root / "journal.json").read_bytes())
        term = s.canon(dict(j, phase="finalized"))
        fin = {n: "{}" for n in m}
        body = dict(
            schemaVersion="saintvision-lan-finalized-batch:3",
            batchManifest=raw.decode(),
            journalRaw=s.canon(dict(j, phase="switched")).decode(),
            terminalJournalRaw=term.decode(),
            nodeFinalizations=fin,
        )
        a = s.root / "arch" / (b["batchId"] + ".json")
        a.write_bytes(s.canon(dict(body, controlSignature=s.signing.sign(s.canon(body)).hex())))
        (s.root / "journal.json").write_bytes(term)
        for n in m:
            s.c.execute(
                "INSERT INTO sv_transition.closed_node_steps VALUES (%s,%s,%s,%s,%s)",
                (s.op, n, m[n][1]["nextNodeCertificateSHA256"], cur + 1, s.auth.digest(b"{}")),
            )
        return a

    def revoke(s, n):
        v = s.c.execute(
            "SELECT version FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s", (s.env.tenant, n)
        ).fetchone()[0]
        s.c.execute(
            "UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s", (s.env.tenant, n)
        )
        revoke_channel(s.c, NodePrincipal(s.env.tenant, n), expected_version=v)
        s.pilot.node_by_id(s.state, n).update(
            credentialRevoked=True, credentialRevocationReason="cessation-of-operation"
        )
        s.revoked |= {s.pin(s.leaf(n, i)) for i in range(1, 5)}

    def cmd(s, folder, mode, **k):
        s.loads = 0
        a = dict(
            state=s.root,
            bundle=s.cur,
            departure=folder,
            revocations=s.root,
            previous_archive=None,
            peer_floor_observations=None,
            confirm=None,
            requester=s.requester,
            automatic_cause="fixture",
            inspect=False,
            check=False,
            apply=False,
        )
        a.update({mode: True}, **k)
        if a["apply"]:
            a["confirm"] = s.auth.digest((folder / "approval.json").read_bytes())
        out = io.StringIO()
        with redirect_stdout(out):
            s.dep.command(s.pilot, NS(**a))
        return json.loads(out.getvalue())

    def request(s, life=900, **k):
        f = s.root / uuid4().hex
        f.mkdir()
        if s.phase_now()[0] == "finalized" and "previous_archive" not in k:
            for n, v in s.dep.commit_bytes(
                s.pilot, s.root, f, s.bundles_at[str(s.cur)][2], {}, installing=True
            ).items():
                (f / (n + ".json")).write_bytes(v)
        d = s.cmd(f, "inspect", **k)
        d["expires"] = (datetime.fromisoformat(d["issuedAt"]) + timedelta(seconds=life)).isoformat()
        s.sign(f, d)
        return f, d

    def sign(s, f, d):
        import node_requester_identity as rq
        from node_departure_receipt import canonical

        raw = canonical(d)
        (f / "approval.json").write_bytes(raw)
        (f / "signatures.json").write_bytes(
            s.canon(
                dict(
                    requester=s.people[s.requester].sign(rq.request_message(d["purpose"], raw)).hex(),
                    approvals={
                        w: k.sign(d["purpose"].encode() + b"\0" + raw).hex()
                        for w, k in s.people.items()
                        if w != s.requester
                    },
                )
            )
        )

    def floors(s, f):
        src = s.root / uuid4().hex
        src.mkdir()
        m = s.bundles_at[str(s.cur)][2]
        for n in [r["nodeId"] for r in s.pilot.active_configured_nodes(s.state)]:
            sp = m[n][1]
            (src / (n + ".json")).write_bytes(
                s.canon(
                    dict(
                        peerPolicyVersion=sp["currentPeerPolicyVersion"],
                        peerPolicySHA256=sp["currentPeerPolicySHA256"],
                        certificateDER_SHA256=sp["currentNodeCertificateSHA256"],
                        observedAt=int(time.time()) + 1,
                    )
                )
            )
        return src

    def ledger(s):
        return s.c.execute(
            "SELECT count(*),count(z.archive) FROM inv.renewal_departures a LEFT JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id) WHERE a.tenant=%s",
            (s.env.tenant,),
        ).fetchone()

    def phase_now(s):
        return (
            s.pilot._load_batch_journal(0)["phase"],
            Path(s.pilot._load_batch_journal(0)["bundlePath"]) == s.cur,
        )


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
def test_departure_cut_and_install_deadline(postgres, monkeypatch, tmp_path, env, capsys):
    base = Path(__file__).resolve().parents[2]
    for p in ("tools", "deploy/lan"):
        monkeypatch.syspath_prepend(str(base / p))
    import install_renewal_departures as ext, install_transition_guards as guards
    import node_transition_approval as auth, node_departure_receipt as rec, node_requester_identity as rq

    for m in (auth, rec, rq):
        monkeypatch.setattr(m, "secure", lambda p: p)
    trust = tmp_path / "trust"
    monkeypatch.setattr(auth, "TRUST", trust)
    with psycopg.connect(postgres.owner, autocommit=True) as c:
        op = "renewal_" + uuid4().hex
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(op)))
        c.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(c.info.dbname), sql.Identifier(op)
            )
        )
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(op)))
        guards.install(c, op)
        ext.install(c)

        def world():
            t = str(uuid4())
            c.execute("SELECT set_config('inv.tenant_id',%s,false)", (t,))
            return World(c, NS(**{**vars(env), "tenant": t}), tmp_path / t, trust, monkeypatch)

        w = world()
        w.batch(1, w.ids, "switched", w.ids)
        prior = w.finalize(1)
        w.batch(2, w.ids, "prepared", [], overlap=-5)
        w.revoke(w.ids[0])
        folder, _ = w.request(previous_archive=prior)
        options = dict(previous_archive=prior, peer_floor_observations=w.floors(folder))
        w.cut = "journal"
        with pytest.raises(Cut, match="journal"):
            w.cmd(folder, "apply", **options)
        assert w.ledger() == (1, 1)
        assert w.phase_now() == ("prepared", True)
        saved = {p: p.read_bytes() for p in (w.root / "arch").iterdir()}
        assert len(saved) == 2
        result = w.cmd(folder, "apply", **options)
        assert result["applied"] and result["retainedLeases"] == []
        assert not result["projectLimitReviewRequired"]
        assert w.ledger() == (1, 1)
        assert w.phase_now() == ("finalized", False)
        assert saved == {p: p.read_bytes() for p in (w.root / "arch").iterdir()}
        from node_work_preflight import before_regular_batch

        before_regular_batch(
            w.state, w.ids[1:], pilot=w.pilot, path=w.root, revocations=w.root, leaf_seconds=7200
        )

        w = world()
        w.batch(1, w.ids, "staging", [w.ids[1]])
        w.revoke(w.ids[0])
        folder, _ = w.request()
        for mode in ("inspect", "check", "apply"):
            if mode != "inspect":
                w.cmd(folder, mode)
            output = capsys.readouterr().err
            assert "Installation overlap ends" in output and "seconds remaining" in output

        w = world()
        w.batch(1, w.ids, "staging", [w.ids[1]], overlap=-5)
        w.revoke(w.ids[0])
        with pytest.raises(ValueError, match="Installation overlap expired"):
            w.request()
        assert "Do not collect signatures" in capsys.readouterr().err
        assert w.ledger() == (0, 0)

def test_project_limit_report(gateway, monkeypatch):
    from test_dispatch_queue import queued

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    from node_renewal_survivors import retained_limits

    e = gateway.e
    queued(gateway)
    with psycopg.connect(e.owner) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (e.tenant,))
        doc = dict(tenant=e.tenant, removedNodeId=e.node)
        result = retained_limits(conn, doc)
        assert result["projectLimitReviewRequired"] and result["projectLimitNotice"]
        assert len(result["retainedLeases"]) == 2
        assert all(row["projectId"] == e.project and row["count"] == 1 and row["amount"] > 0
                   for row in result["retainedLeases"])
        assert {row["kind"] for row in result["retainedLeases"]} == {"cpu", "memory"}
        assert retained_limits(conn, dict(doc, removedNodeId=new_id("nod")))["retainedLeases"] == []
