"""Isolated PostgreSQL 16 fixture, run separately on an empty test cluster."""

import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from install_transition_guards import install
from node_transition_closure import record_renewed_devices
from node_work_preflight import before_regular_batch
from pg_full_schema import upgrade
from transition_operator_rights import operator_rights


@pytest.fixture(scope="module")
def database():
    dsn = os.environ["INV_TEST_ADMIN_DSN"]
    role = "founding_" + uuid4().hex[:16]
    password = uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as db:
        name = "inv_test_" + uuid4().hex[:28]
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        owner = psycopg.conninfo.make_conninfo(dsn, dbname=name)
        try:
            upgrade(owner)
            with psycopg.connect(owner, autocommit=True) as setup:
                setup.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
                setup.execute(
                    sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                        sql.Identifier(name), sql.Identifier(role)
                    )
                )
                install(setup, role)
                from node_first_record_install import sync_reader_access
                sync_reader_access(setup, role)
                for statement in operator_rights(role):
                    setup.execute(statement)
                epoch = str(uuid4())
                setup.execute("INSERT INTO inv.control_epoch(epoch) VALUES(%s)", (epoch,))
                runtime = psycopg.conninfo.make_conninfo(owner, user=role, password=password)
                yield setup, runtime, epoch
        finally:
            db.close()  # the power loss cases restart the server, which ends this early connection
            with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], autocommit=True) as last:
                last.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
                last.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def test_first_renewal_without_a_previous_batch(database, tmp_path):
    import lan_pilot as pilot

    db, runtime, epoch = database
    tenant, operation = str(uuid4()), str(uuid4())
    scope = tenant + "/" + epoch
    db.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
    nodes = [
        dict(nodeId="nod_" + str(i) * 26, nodeIP=f"127.0.0.{i}", nodePort=18443, provisioned=True)
        for i in range(1, 6)
    ]
    ids = [node["nodeId"] for node in nodes]
    pilot.save(
        tmp_path,
        dict(
            tenantId=tenant,
            epoch=epoch,
            initialized=True,
            nodes=nodes,
            adminDSN=runtime,
            origin="test",
            operation=operation,
            approvalDigest="a" * 64,
            createdAt="2027-01-01T00:00:00Z",
        ),
    )
    state = pilot.load(tmp_path)
    assert state["origin"] == "test" and pilot._load_batch_journal(tmp_path) is None
    for node in nodes:
        db.execute(
            "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
            (tenant, node["nodeId"], epoch),
        )
    with psycopg.connect(runtime) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        conn.execute(
            "INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
            "VALUES (%s,%s,%s,%s,%s,'complete')",
            (operation, scope, "a" * 64, "b" * 64, "a" * 64),
        )
        for i, node in enumerate(ids, 1):
            conn.execute(
                "INSERT INTO sv_transition.renewal_layouts VALUES(%s,%s,true,%s)", (scope, node, "a" * 64)
            )
            conn.execute(
                "INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,1,%s)",
                (operation, node, str(i) * 64, "c" * 64),
            )
            conn.execute(
                "INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,"
                "certificate_sha256,certificate_not_after,enabled) VALUES(%s,%s,%s,1,%s,%s,"
                "clock_timestamp()+interval '2 days',true)",
                (tenant, node, epoch, f"https://127.0.0.{i}:18443", str(i) * 64),
            )
    before_regular_batch(state, ids, pilot=pilot, path=tmp_path, leaf_seconds=86400)
    with psycopg.connect(runtime) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        bundles = {}
        for i, node in enumerate(ids, 1):
            pin = f"{i:064x}"
            conn.execute(
                "UPDATE inv.node_channels SET version=2,certificate_sha256=%s "
                "WHERE node_id=%s AND tenant_id=%s AND version=1",
                (pin, node, tenant),
            )
            bundles[node] = (None, dict(targetChannelVersion=2, nextNodeCertificateSHA256=pin))
        record_renewed_devices(conn, state, bundles, {n: "test-" + n for n in ids})
        assert conn.execute(
            "SELECT channel_version,count(*) FROM sv_transition.closed_node_steps "
            "WHERE operation=%s GROUP BY 1 ORDER BY 1",
            (operation,),
        ).fetchall() == [(1, 5), (2, 5)]


@pytest.mark.parametrize("succeed,single", [(False, False), (True, False), (False, True)])
def test_enrollment_to_regular_close(database, tmp_path, monkeypatch, request, succeed, single):
    """Start at the authorized transaction boundary. Only the Linux owner check is simulated."""
    import ssl
    import time
    import threading
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding
    import node_founding_enroll as e
    import node_fleet_founding as founding
    import node_transition_approval as approval
    from node_transition_material import spki
    from node_founding_legacy import snapshot, pins, verified_legacy_ids
    from rehearse import authority
    from lan_pki import issue, private_pem, pem, fingerprint
    import lan_pilot as pilot
    import peer_policy_phase as peer
    import inv.node_channels as channels

    db, runtime, epoch = database
    tenant = str(uuid4())
    legacy = "nod_" + "9" * 26
    db.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
    db.execute(
        "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
        (tenant, legacy, epoch),
    )
    state, trust = tmp_path / "state", tmp_path / "trust"

    def fixture_path(path):
        assert path.resolve().is_relative_to(tmp_path) and not path.is_symlink()
        return path

    monkeypatch.setattr(approval, "secure", fixture_path)
    import node_founding_approval

    monkeypatch.setattr(node_founding_approval, "secure", fixture_path)
    if os.name == "nt":
        # lstat on NTFS does not expose chmod(0600). Confine this substitute to the fixture.
        real_lstat = Path.lstat

        def synthetic_mode(path):
            info = real_lstat(path)
            if path.is_relative_to(tmp_path):
                return os.stat_result((info.st_mode & ~0o077, *info[1:]))
            return info

        monkeypatch.setattr(Path, "lstat", synthetic_mode)

    def put(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        return e._sha(data)

    root = authority("root", 320)
    issuer = authority("issuer", 300, signer=root)
    chain = pem(issuer[1]) + pem(root[1])
    keys = {s: Ed25519PrivateKey.generate() for s in (*e.SLOTS, "control", "signer")}
    for k in ("control", "signer"):
        put(state / (k + "-key.pem"), private_pem(keys[k]))
    put(state / "signer.pub", keys["signer"].public_key().public_bytes_raw())
    put(state / "admin.dsn", runtime.encode())
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def cert(slot, days):
        name = "control-plane" if slot == "control" else "node/" + ids[slot]
        return issue(
            *issuer,
            keys[slot].public_key(),
            f"spiffe://saintvision.ai/tenant/{tenant}/{name}/epoch/{epoch}",
            address=None if slot == "control" else hosts[slot],
            now=now,
            valid_for=timedelta(hours=days),
        )

    ids = {s: "nod_" + s[-1] * 26 for s in e.SLOTS}
    hosts = {s: "127.0.0." + s[-1] for s in e.SLOTS}
    servers = {}

    def listener(slot):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                assert self.path == "/v1/heartbeats"
                assert e._sha(self.connection.getpeercert(binary_form=True)) == doc["controlCertificate"]
                nonce = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["nonce"]
                body = e._canon(
                    dict(
                        nonce=nonce,
                        tenantId=tenant,
                        nodeId=ids[slot],
                        recoveryEpoch=epoch,
                        profileVersion="fixture",
                        observedAt=pilot._utc_z(datetime.now(timezone.utc)),
                    )
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer((hosts[slot], 0), Handler, bind_and_activate=False)
        server.server_bind()
        request.addfinalizer(server.server_close)
        return server

    servers = {s: listener(s) for s in e.SLOTS}

    def start(slot):
        server = servers[slot]
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cf = tmp_path / (slot + ".pem")
        kf = tmp_path / (slot + ".key")
        put(cf, pem(leaves[slot]) + pem(issuer[1]))
        put(kf, private_pem(keys[slot]))
        ctx.load_cert_chain(cf, kf)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=chain.decode())
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.server_activate()
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        request.addfinalizer(server.shutdown)

    def material(v, prior=None):
        op = str(uuid4())
        src = trust / "founding" / op / "material"
        leaves = {k: cert(k, 39 + v) for k in (*e.SLOTS, "control")}
        cp = leaves["control"]
        put(src / "control-cert.pem", pem(cp) + pem(issuer[1]))
        expiry = cp.not_valid_after_utc.isoformat().replace("+00:00", "Z")
        members = {}
        for s, n in ids.items():
            put(src / s / "node-cert.pem", pem(leaves[s]) + pem(issuer[1]))
            data = e._canon(
                dict(
                    version=v,
                    tenantId=tenant,
                    nodeId=n,
                    recoveryEpoch=epoch,
                    expiresAt=expiry,
                    clientFingerprints=[fingerprint(cp)],
                )
            )
            members[s] = dict(
                id=n,
                endpoint=f"https://{hosts[s]}:{servers[s].server_port}",
                policy=put(src / s / "peer-policy.json", data),
                leaf=fingerprint(leaves[s]),
                csr=e._sha(s.encode()),
                spki=spki(keys[s].public_key()),
                executable=put(trust / "executables" / s, b"node"),
                layout=dict(
                    directory="/config",
                    ca="client-ca.pem",
                    leaf="node-cert.pem",
                    policy="peer-policy.json",
                    policyDirectory="/state",
                ),
            )
        doc = dict(
            operation=op,
            tenant=tenant,
            epoch=epoch,
            approvalMode="single-operator" if single else "independent-two",
            approvalModeVersion=1 if single else 0,
            purpose="saintvision/node-fleet-founding/v1" + ("/succeed" if prior else ""),
            predecessor=prior,
            legacy=pins(rows),
            provenanceDigest="a" * 64,
            searchDigest="b" * 64,
            backupDigest="c" * 64,
            restoreReceiptDigest="d" * 64,
            planDigest=e._sha(op.encode()),
            expires=(
                datetime.now(timezone.utc) + timedelta(seconds=20 if succeed and not prior else 900)
            ).isoformat(),
            members=members,
            serverIP="127.0.0.6",
            caDigest=put(src / "ca.pem", chain),
            controlCertificate=fingerprint(cp),
            controlExecutable=put(trust / "executables" / "cp", b"cp"),
            controlSpki=spki(keys["control"].public_key()),
            signerSpki=spki(keys["signer"].public_key()),
            renewal=dict(
                controlExpiry=expiry, nodeExpiries=dict.fromkeys(ids, expiry), overlapSeconds=3600
            ),
        )
        return doc, e._canon(doc), leaves

    def tx():
        conn = psycopg.connect(runtime)
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        return conn

    with tx() as conn:
        rows = snapshot(conn, tenant)
        doc, raw, leaves = material(1)
        if single:
            from single_operator_db import enable_single, pass_wait, approve_single, change_mode
            from node_authority import verify_document_use

            subject = "fixture-operator"
            assert enable_single(db, tenant, subject, str(uuid4())) == 1
            ticket, checksum = db.execute(
                "SELECT request_id,sha256 FROM inv.register_single_document(%s,%s,%s,%s)",
                (tenant, "founding-begin", doc["operation"], raw),
            ).fetchone()
            pass_wait(db, tenant, ticket)
            approve_single(db, tenant, ticket)
            assert checksum == e._sha(raw)
            conn.execute(
                "SELECT * FROM inv.consume_single_document(%s,%s,%s,%s,%s)",
                (tenant, "founding-begin", doc["operation"], checksum, doc["operation"]),
            )
            verify_document_use(conn, doc, raw, "founding-begin", current=True)
        founding.begin(conn, doc, raw, b"{}", rows)
        assert verified_legacy_ids(conn, tenant, epoch) == {legacy}

    if single:
        assert change_mode(db, tenant, "independent-two", 1) == 2
        with tx() as conn:
            verify_document_use(conn, doc, raw, "founding-begin")

    def run(fn):
        with tx() as conn:
            return fn(conn, state, doc, raw, trust)

    with tx() as conn:
        assert e.status(conn, state, doc, raw, trust)["phase"] == "prepared"
        with pytest.raises(psycopg.errors.LockNotAvailable):
            run(e.enroll)
    original = channels.provision_channel

    def fail_third(conn, node, **kw):
        if node.node_id == ids["node3"]:
            raise RuntimeError("third device")
        return original(conn, node, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(channels, "provision_channel", fail_third)
        with pytest.raises(RuntimeError, match="third device"):
            run(e.enroll)
    with tx() as conn:
        assert snapshot(conn, tenant) == rows
    assert not (state / "private-state.json").exists()
    run(e.resume)  # kill after DB commit, before publication
    if succeed:
        # The DB clock, not a bypass of the expiry check, closes this approval.
        with tx() as conn:
            conn.execute(
                "SELECT pg_sleep(greatest(0,extract(epoch FROM (%s::timestamptz-clock_timestamp()))))",
                (doc["expires"],),
            )
        with pytest.raises(ValueError, match="expired"):
            run(e.resume)
        pending = e._journal(state, doc).parent / "pending" / "private-state.json"
        saved_bytes = pending.read_bytes()
        put(pending, b"corrupt")
        with pytest.raises(ValueError, match="staged founding bytes differ"):
            run(e.recover_committed)
        assert not (state / "ca.pem").exists()
        put(pending, saved_bytes)
    else:
        publish = run(e.resume)
    atomic = e._atomic

    def interrupt(path, data):
        if path.name == "peer-policy.json":
            raise OSError("interrupted")
        atomic(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(e, "_atomic", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            if succeed:
                run(e.recover_committed)
            else:
                publish()
    assert (state / "ca.pem").exists() and not (state / "private-state.json").exists()
    if not succeed:
        run(e.resume)()
    assert run(e.status)["phase"] == "switched"

    if not succeed:
        with pytest.raises(ValueError, match="founding has not closed"):
            before_regular_batch(
                pilot.load(state), list(ids.values()), pilot=pilot, path=state, leaf_seconds=86400
            )
    if succeed:
        with tx() as conn:
            old = snapshot(conn, tenant)
        prior = dict(
            operation=doc["operation"],
            digest=e._sha(raw),
            phase="switched",
            checkpoint=e._sha(e._canon(pins(old))),
        )
        doc, raw, leaves = material(2, prior)

        def rollover():
            with tx() as conn:
                return founding.successor(conn, doc, raw, b"{}", snapshot(conn, tenant), state, trust)

        with monkeypatch.context() as mp:
            mp.setattr(channels, "provision_channel", fail_third)
            with pytest.raises(RuntimeError, match="third device"):
                rollover()
        with tx() as conn:
            assert snapshot(conn, tenant) == old
        rollover()()
    version = 2 if succeed else 1
    run(e.challenge)()
    folder = state / "founding" / doc["operation"]
    nonce = json.loads((folder / "challenge.json").read_bytes())["nonce"]
    for slot, entry in doc["members"].items():
        if slot != "node5":
            start(slot)
        data = dict(
            schemaVersion="saintvision-node-peer-policy-floor:2",
            tenantId=tenant,
            nodeId=entry["id"],
            recoveryEpoch=epoch,
            nonce=nonce,
            observedAt=int(time.time()),
            certificateDER_SHA256=entry["leaf"],
            peerPolicyVersion=version,
            peerPolicySHA256=entry["policy"],
            floorSHA256="1" * 64,
            journalIdentitySHA256="2" * 64,
            journalUID=0,
            servingPID=1,
            servingProcessSHA256="3" * 64,
            servingExecutableSHA256=entry["executable"],
            plainServingProcess=True,
        )
        data["nodeSignature"] = keys[slot].sign(peer.DOMAIN + peer.floor_canonical(data)).hex()
        put(folder / "observations" / (entry["id"] + ".json"), e._canon(data))
    from inv.node_transport import DomainError

    with pytest.raises((OSError, DomainError)):
        run(e.close)
    assert run(e.status)["phase"] == "switched"
    assert db.execute(
        "SELECT count(*) FROM sv_transition.closed_node_steps WHERE operation=%s", (doc["operation"],)
    ).fetchone() == (0,)
    start("node5")
    run(e.close)
    assert run(e.status)["phase"] == "complete"
    saved = pilot.load(state)
    assert pilot._load_batch_journal(state) is None and saved["operation"] == doc["operation"]
    assert db.execute(
        "SELECT count(*) FROM sv_transition.renewal_layouts WHERE scope=%s", (e._scope(doc),)
    ).fetchone() == (5,)
    before_regular_batch(saved, list(ids.values()), pilot=pilot, path=state, leaf_seconds=86400)
    with pytest.raises(ValueError):
        before_regular_batch(saved, [*ids.values(), legacy], pilot=pilot, path=state, leaf_seconds=86400)
    from node_renewal_survivors import validate_inventory

    with tx() as conn:
        assert validate_inventory(conn, pilot, state, saved, {}) == set(ids.values())
    bundles_for_next = prepare_batch(tmp_path, keys, ids, issuer, folder, e, put)
    from inv.tooling import NodePrincipal

    with tx() as conn:
        for slot, n in ids.items():
            from cryptography import x509

            new = x509.load_pem_x509_certificate((bundles_for_next / n / "node-cert.pem").read_bytes())
            original(
                conn,
                NodePrincipal(tenant, n),
                epoch=epoch,
                endpoint=doc["members"][slot]["endpoint"],
                certificate_der=new.public_bytes(Encoding.DER),
                expected_version=version,
            )
    retire_batch(tmp_path, keys, ids, folder, put)
    with tx() as conn:
        assert conn.execute(
            "SELECT channel_version,count(*) FROM sv_transition.closed_node_steps "
            "WHERE operation=%s GROUP BY 1 ORDER BY 1",
            (doc["operation"],),
        ).fetchall() == [(version, 5), (version + 1, 5)]


def prepare_batch(tmp, keys, ids, issuer, folder, e, put, *, offline=False):
    import subprocess
    import sys
    import tarfile
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.x509.oid import NameOID
    from package_normal_renewal import package
    from node_fleet_preflight import source_nonce
    import peer_policy_phase as peer

    repo = Path(__file__).resolve().parents[1]
    package(repo, tmp / "normal.tar")
    with tarfile.open(tmp / "normal.tar") as tar:
        tar.extractall(tmp / "normal", filter="data")
    secret = os.urandom(32).hex().encode()
    put(tmp / "password", secret)
    put(
        tmp / "issuer",
        issuer[0].private_bytes(
            ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(secret)
        ),
    )
    put(tmp / "revocations", b"[]")
    nonce = os.urandom(32).hex()
    for slot, n in ids.items():
        csr = x509.CertificateSigningRequestBuilder().subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)])
        )
        put(tmp / (slot + ".csr"), csr.sign(keys[slot], None).public_bytes(ser.Encoding.PEM))
        if offline:
            from lan_pki import private_pem
            put(tmp / "workers" / (n + ".pem"), private_pem(keys[slot]))
        body = json.loads((folder / "observations" / (n + ".json")).read_bytes())
        del body["nodeSignature"]
        body["nonce"] = source_nonce(nonce)
        import time

        body["observedAt"] = int(time.time())
        body["nodeSignature"] = keys[slot].sign(peer.DOMAIN + peer.floor_canonical(body)).hex()
        put(tmp / "fresh" / (n + ".json"), e._canon(body))
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("founding_renewal_fixture.py")),
            str(tmp),
            nonce,
            str(repo / "services/control-plane/src"),
            "offline" if offline else "prepare",
        ],
        check=True,
    )
    return tmp / "next" / "nodes"


def retire_batch(tmp, keys, ids, folder, put):
    """Simulate the installed public view and worker receipts. Use the packaged retirement verifier."""
    import subprocess
    import sys
    from lan_pki import private_pem

    for slot, n in ids.items():
        put(tmp / "workers" / (n + ".pem"), private_pem(keys[slot]))
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(Path(__file__).with_name("founding_renewal_fixture.py")),
            str(tmp),
            str(folder),
            str(Path(__file__).resolve().parents[1] / "services/control-plane/src"),
            "retire",
        ],
        check=True,
    )


@pytest.mark.parametrize(
    "mode,number", [("independent-two", 0), ("single-operator", 1), ("independent-two", 2)]
)
def test_recorded_mode_binding(mode, number):
    """SQL read contract only. No authority consumption, writes to product tables or fleet credentials."""
    import node_founding_enroll as e
    from node_authority import BASE
    from psycopg.types.json import Jsonb

    dsn = os.environ["INV_TEST_ADMIN_DSN"]
    name = "inv_test_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(psycopg.conninfo.make_conninfo(dsn, dbname=name)) as conn:
                conn.execute(
                    """CREATE SCHEMA sv_transition;
                CREATE TABLE sv_transition.operations(operation uuid,scope text,digest text,phase text,predecessor uuid);
                CREATE TABLE sv_transition.fleet_foundings(operation uuid,scope text,origin_operation uuid,
                    kind text,approval bytea,approval_mode text,approval_mode_version bigint,recorded_at timestamptz);
                CREATE TABLE sv_transition.founding_members(operation uuid,slot text,node_id text,endpoint text,
                    csr_digest text,spki_digest text,leaf_digest text,executable_digest text,fixed_layout jsonb)"""
                )
                op = str(uuid4())
                doc = dict(
                    tenant=str(uuid4()),
                    epoch=str(uuid4()),
                    operation=op,
                    purpose=BASE,
                    approvalMode=mode,
                    approvalModeVersion=number,
                    members={},
                )
                for slot in e.SLOTS:
                    fields = (
                        "nod_" + slot[-1] * 26,
                        "https://127.0.0." + slot[-1] + ":31001",
                        *("a" * 64,) * 4,
                    )
                    doc["members"][slot] = dict(
                        zip(
                            ("id", "endpoint", "csr", "spki", "leaf", "executable", "layout"), (*fields, {})
                        )
                    )
                    conn.execute(
                        "INSERT INTO sv_transition.founding_members VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (op, slot, *fields, Jsonb({})),
                    )
                raw = e._canon(doc)
                conn.execute(
                    "INSERT INTO sv_transition.operations VALUES(%s,%s,%s,'switched',NULL)",
                    (op, e._scope(doc), e._sha(raw)),
                )
                conn.execute(
                    "INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,%s,'begin',%s,%s,%s,clock_timestamp())",
                    (op, e._scope(doc), op, raw, mode, number),
                )
                assert e._operation(conn, doc, raw)[0] == "switched"
                for column, bad in (
                    ("approval_mode_version", number + 1),
                    (
                        "approval_mode",
                        "single-operator" if mode == "independent-two" else "independent-two",
                    ),
                    ("approval", raw + b" "),
                    ("kind", "cancel"),
                    ("scope", "other"),
                ):
                    with conn.transaction(force_rollback=True):
                        conn.execute(
                            sql.SQL("UPDATE sv_transition.fleet_foundings SET {}=%s").format(
                                sql.Identifier(column)
                            ),
                            (bad,),
                        )
                        with pytest.raises(ValueError, match="unexpected founding operation"):
                            e._operation(conn, doc, raw)
                for invalid in (True, -1, 0, 2**63):
                    changed = dict(doc, approvalMode="single-operator", approvalModeVersion=invalid)
                    with pytest.raises(ValueError, match="invalid"):
                        e._operation(conn, changed, e._canon(changed))
        finally:
            db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
