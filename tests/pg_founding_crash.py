"""Real CLI subprocesses and disposable PG16 only. See founding_commit_probe for boundaries."""

import os
import json
import sys
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
import psycopg
import single_operator_db as fixture
from pg_founding_enroll import database, prepare_batch, retire_batch
from pg_fleet_founding import h
from node_work_preflight import before_regular_batch


@pytest.mark.parametrize("expired,offline", [(False, False), (True, False), (False, True)])
def test_crash(database, tmp_path, monkeypatch, request, expired, offline):
    exercise(database, tmp_path, monkeypatch, request, expired, offline=offline)


def exercise(database, tmp_path, monkeypatch, request, expired, mode=None, *, offline=False, handover=None):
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
    from node_founding_legacy import snapshot, pins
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

    containers = bool(mode and os.environ.get("INV_FOUNDING_CONTAINERS") == "1")
    if containers:
        from founding_linux import reserve, Linux

        trust = reserve()

    def fixture_path(path):
        assert (
            path.resolve().is_relative_to(tmp_path)
            or containers
            and path.resolve().is_relative_to(trust)
        ) and not path.is_symlink()
        return path

    if not containers or os.environ["INV_INITIAL_WINDOW"] != "1":
        monkeypatch.setattr(approval, "secure", fixture_path)
    import node_founding_approval

    if not containers or os.environ["INV_INITIAL_WINDOW"] != "1":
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
    hosts = {s: ("10.235.246." if handover else "127.0.0.") + s[-1] for s in e.SLOTS}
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
            approvalMode=mode or "single-operator",
            approvalModeVersion=int(mode != "independent-two"),
            purpose="saintvision/node-fleet-founding/v1" + ("/succeed" if prior else ""),
            predecessor=prior,
            legacy=pins(rows),
            provenanceDigest="a" * 64,
            searchDigest="b" * 64,
            backupDigest="c" * 64,
            restoreReceiptDigest="d" * 64,
            planDigest=e._sha(op.encode()),
            expires=(datetime.now(timezone.utc) + timedelta(minutes=120 if prior else 45)).isoformat(),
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
        doc.update(requester=person, kill=[1, kill])
        home = src.parent
        report = put(home / "search.md", b"synthetic census")
        for name in ("search", "provenance", "backup", "restore"):
            data = (
                dict(
                    tenant=tenant,
                    epoch=epoch,
                    originalLedger="not-found",
                    completed=True,
                    reportDigest=report,
                )
                if name == "search"
                else dict(kind=name)
            )
            doc[("restoreReceipt" if name == "restore" else name) + "Digest"] = put(
                home / (name + ".json"), e._canon(data)
            )
        return doc, leaves

    def tx():
        conn = psycopg.connect(runtime)
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        return conn

    assert db.info.host == "127.0.0.1" and (db.info.dbname.startswith("inv_test_") or (containers and handover and db.info.dbname == "saintvision"))
    actor, person, kill, req = (str(uuid4()) for _ in range(4))
    if mode:
        from pg_founding_restricted import Recovery

        recovery = Recovery(db, tmp_path, tenant, epoch, trust, put, monkeypatch, kill, legacy=bool(handover))
        if handover:
            import node_writer_evidence
            assert containers and recovery.timed
            person = recovery.person
            with psycopg.connect(runtime) as conn:
                conn.read_only = True
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
                rows = snapshot(conn, tenant)
            doc, leaves = material(1)
            recovery.linux = Linux(recovery, state, keys, root, issuer, ids, hosts, servers)
            recovery.linux.seed(doc)
            print('SYNTHETIC_PRE_S5_HISTORY', flush=True)
            recovery.handover = handover(recovery, recovery.linux)
            db.close()
            from receipt_trial import receipt
            receipt(recovery.handover,"S4")
            runtime = recovery.handover.install()
            recovery.linux.deploy()
            recovery.linux.api_only()
            print("API_ONLY_BEFORE_SEAL",flush=True)
            with psycopg.connect(recovery.owner, autocommit=True) as installer:
                recovery.logins = node_writer_evidence.logins(installer)
                recovery.handover.enable(installer)
            recovery.linux.api_only()
            print("API_ONLY_AFTER_ENABLE",flush=True)
            kill = recovery.handover.kill()
            recovery.linux.api_only()
            with psycopg.connect(recovery.owner, autocommit=True) as verify:
                assert verify.execute("SELECT kill_switch,approval_mode FROM inv.tenant_controls WHERE tenant_id=%s",(recovery.tenant,)).fetchall()==[(True,"single-operator")]
            print("API_ONLY_KILL_DB_TRUE",flush=True)
            from field_start import limits
            assert not Path("/etc/saintvision/handover").exists()
            print("PARTIAL_HANDOVER_NOT_YET_CREATED",flush=True)
            limits(recovery.linux,recovery.linux.after_kill_env)
            assert Path("/etc/saintvision/handover/limits").is_dir()
            print("PARTIAL_LIMITS_AFTER_KILL",flush=True)
            doc["kill"] = [1, kill]
        else:
            actor, person = recovery.setup(db, mode)
        put(trust / "login-ca.pem", pem(authority("login", 320)[1]))
    else:
        assert fixture.enable_single(db, tenant, actor, person) == 1
    if not handover and mode != "independent-two":
        db.execute(
            """INSERT INTO inv.containment_approvals(tenant_id,approval_id,key,requester_id,requester_person_id,
            operation,expected_version,gate_version,recovery_epoch,reason_code,content_digest,request_hash,expires_at)
            VALUES(%s,%s,%s,%s,%s,'kill',0,0,%s,'incident',%s,%s,now()+interval '5 minutes')""",
            (tenant, kill, kill, actor, person, epoch, h(1), h(2)),
        )
        ticket = db.execute(
            "SELECT request_id FROM inv.open_single_request(%s,'containment',%s)", (tenant, kill)
        ).fetchone()[0]
        db.execute(
            "SELECT * FROM inv.decide_single_request(%s,%s,'protective',%s,%s,NULL,NULL,NULL,NULL)",
            (tenant, ticket, h(1), actor),
        )
        db.execute(
            "UPDATE inv.containment_approvals SET status='approved' WHERE approval_id=%s", (kill,)
        )
        db.execute(
            """INSERT INTO inv.containment_requests
            (tenant_id,operation,key,request_id,subject_id,reason_code,request_hash,response)
            VALUES(%s,'kill',%s,%s,%s,'incident',%s,jsonb_build_object('approvalId',%s::text))""",
            (tenant, req, req, actor, h(2), kill),
        )
        db.execute(
            "UPDATE inv.containment_approvals SET status='consumed',consumed_request_id=%s WHERE approval_id=%s",
            (req, kill),
        )
    if not handover:
        db.execute(
            "UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s", (tenant,)
        )
        with tx() as conn:
            rows = snapshot(conn, tenant)
        doc, leaves = material(1)

    if containers and not handover:
        recovery.linux = Linux(recovery, state, keys, root, issuer, ids, hosts, servers)
        if not recovery.linux.initial:
            doc["expires"]=(datetime.now(timezone.utc)+timedelta(minutes=11)).isoformat()
        recovery.linux.seed(doc)
        recovery.linux.deploy()
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import os\ntry:\n import founding_commit_probe as probe\n probe.install()\n"
        "except BaseException:\n import traceback\n traceback.print_exc()\n os._exit(88)\n"
    )
    tools = Path(founding.__file__).parent
    active = False

    def cli(action, path=None, *, stop="", reject=False):
        env = os.environ.copy()
        for key in ("INV_TEST_ADMIN_DSN", "INV_EXPIRED", "INV_STOP"):
            env.pop(key, None)
        env.update(
            INV_CRASH_FIXTURE=str(tmp_path),
            INV_STOP=stop,
            PYTHONPATH=os.pathsep.join(
                [str(hooks), str(tools), str(Path(__file__).parent), env.get("PYTHONPATH", "")]
            ),
        )
        if mode:
            env["INV_RESTRICTED_TEST"] = "1"
        if active:
            env["INV_EXPIRED"] = "1"
        if action in ("prepared", "switched", "complete", "table"):
            cmd = [tools / "node_founding_status.py", "--approval", approval_path]
            if action != "table":
                cmd.append("--json")
            if action in ("prepared", "switched"):
                cmd.extend(["--expect", action])
        elif path is not None:
            cmd = [
                tools / "node_authority.py",
                action,
                "--document",
                path,
                "--confirm",
                e._sha(path.read_bytes()),
            ]
        else:
            cmd = [
                tools / "node_fleet_founding.py",
                action,
                "--approval",
                approval_path,
                "--state",
                state,
            ]
            if mode == "independent-two":
                cmd.extend(["--signatures", approval_path.with_name("proof.json")])
        marker = tmp_path / "boundary"
        ready = tmp_path / "ready"
        for f in (ready, marker):
            f.unlink(missing_ok=True)
        exe = sys.executable
        if os.name == "nt":
            # Target the interpreter itself, not a virtualenv forwarding launcher.
            import site

            exe = sys._base_executable
            env["PYTHONPATH"] += os.pathsep + os.pathsep.join(site.getsitepackages())
        with subprocess.Popen(
            [exe, *cmd, "--dsn-file", state / "admin.dsn"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                if stop:
                    deadline = time.monotonic() + (90 if mode else 30)
                    while proc.poll() is None and time.monotonic() < deadline:
                        if marker.exists() and marker.read_text() == f"{stop}:{proc.pid}":
                            proc.kill()
                            proc.wait(timeout=10)
                            assert proc.returncode != 0 and ready.exists()
                            return
                        time.sleep(0.02)
                out, err = proc.communicate(timeout=90 if mode else 20)
                assert not stop and ready.exists() and proc.returncode == int(reject), (action, err)
                if action in ("prepared", "switched", "complete", "table"):
                    assert not err and runtime.encode() not in out
                    assert all(
                        m["leaf"].encode() not in out and m["id"].encode() not in out
                        for m in doc["members"].values()
                    )
                    return out.decode() if action == "table" else json.loads(out)
                if not reject and action != "release-lock":
                    return json.loads(out)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def register(path):
        receipt = cli("register", path)
        assert receipt["documentId"] != receipt["requestId"]
        assert receipt["sha256"] == e._sha(path.read_bytes())
        fixture.pass_wait(db, tenant, receipt["requestId"])
        fixture.approve_single(db, tenant, receipt["requestId"])

    def snapshot_db():
        with tx() as c:
            uses = db.execute(
                """SELECT ref,use_ref FROM inv.single_uses
                WHERE tenant_id=%s AND kind='document' ORDER BY ref""",
                (tenant,),
            ).fetchall()
            phase = founding.current(c, doc)
            steps = c.execute(
                "SELECT count(*) FROM sv_transition.closed_node_steps WHERE operation=%s",
                (doc["operation"],),
            ).fetchone()[0]
            return uses, [(r[0], r[2]) for r in phase], len(snapshot(c, tenant)), steps

    def boundary(action, expected, path=None):
        before = snapshot_db()
        cli(action, path, stop="before")
        assert snapshot_db() == before
        cli(action, path, stop="after")
        committed = snapshot_db()
        assert committed == expected
        if action == "close":
            assert (state / "leaf-rotation.lock").exists()
        cli(action, path, reject=True)
        assert snapshot_db() == committed
        print(action, "rollback, commit, duplicate refused, ledger unchanged")

    def prepare(doc, fresh):
        home = trust / "founding" / doc["operation"]
        plan = {
            k: doc[k]
            for k in (
                "operation",
                "tenant",
                "epoch",
                "requester",
                "expires",
                "approvalMode",
                "approvalModeVersion",
                "renewal",
            )
        }
        plan["purpose"] = "saintvision/node-fleet-founding/issuance/v1"
        path = home / "plan.json"
        doc["planDigest"] = put(path, e._canon(plan))
        if mode == "independent-two":
            from pg_fleet_founding import signed

            put(home / "proof.json", signed(doc, recovery.people)[1])
            put(home / "approval.json", e._canon(doc))
            return home / "approval.json"
        register(path)
        if fresh:
            boundary(
                "export-issuance",
                ([("leaf-issuance/" + doc["operation"], doc["planDigest"])], [], 1, 0),
                path,
            )
        else:
            cli("export-issuance", path)
        target = home / "approval.json"
        put(target, e._canon(doc))
        register(target)
        return target

    initial = containers and recovery.linux.initial
    if initial:
        db.close()
        if handover:
            recovery.linux.backup(before_plan=True)
            recovery.handover.check()
            from sealed_trial import check
            check(recovery.linux)
            return
        approval_path = recovery.linux.documents(doc, cli, leaves)
        recovery.linux.backup()
        cli("begin")
        recovery.mark("begin committed")
        assert cli("prepared")["ok"]
        cli("enroll")
        recovery.mark("enroll committed")
        assert cli("switched")["ok"]
    else:
        origin = approval_path = prepare(doc, not expired)
    op = doc["operation"]
    uses = [("founding-begin/" + op, op), ("leaf-issuance/" + op, doc["planDigest"])]
    if initial:
        pass
    elif mode:
        db.close()
        if containers:
            recovery.linux.capture()
        else:
            recovery.stopped(now)
        cli("begin")
        cli("enroll", stop="after")
        if containers:
            import time
            print("Waiting for actual predecessor expiry",flush=True)
            time.sleep(max(0,(datetime.fromisoformat(doc["expires"])-datetime.now(timezone.utc)).total_seconds()+1))
        active = not containers
        cli("resume", reject=True)
        active = False
        prior = cli("status")["predecessor"]
        assert prior["phase"] == "switched"
        prior_stop = [(recovery.window / name).read_bytes() for name in ("stopped.json", "stopped.sig")]
        if containers:
            doc["predecessor"] = prior
            approval_path = recovery.linux.documents(doc, cli, leaves)
        else:
            doc, leaves = material(2, prior)
            approval_path = recovery.documents(doc, cli, legacy, keys, issuer, chain, leaves)
        stopped = recovery.window / "stopped.json"
        current = stopped.read_bytes()
        sig = recovery.window / "stopped.sig"
        fresh = sig.read_bytes()
        put(stopped, prior_stop[0])
        put(sig, prior_stop[1])
        cli("succeed", reject=True)
        put(stopped, current)
        put(sig, fresh)
        assert cli("status")["predecessor"] == prior
        cli("succeed")
        assert cli("switched")["ok"]
        recovery.mark("successor committed")
    elif not expired:
        boundary("begin", (uses, [(op, "prepared")], 1, 0))
        assert cli("status")["predecessor"]["phase"] == "prepared"
        assert cli("prepared")["ok"]
        boundary("enroll", (uses, [(op, "switched")], 6, 0))
        assert cli("complete", reject=True)["errors"] == ["PHASE"]
        assert cli("switched")["ok"]
        cli("resume")
    else:
        cli("begin")
        cli("enroll", stop="after")
        assert snapshot_db() == (uses, [(op, "switched")], 6, 0)
        active = True
        cli("resume", reject=True)
        prior = cli("status")["predecessor"]
        doc, leaves = material(2, prior)
        approval_path = prepare(doc, False)
        cli("succeed")
        new = doc["operation"]
        uses = sorted(
            uses + [("founding-succeed/" + new, new), ("leaf-issuance/" + new, doc["planDigest"])]
        )
        assert snapshot_db() == (uses, [(new, "switched")], 6, 0)
    version = 2 if expired and not initial else 1
    if initial:
        from field_start import carry
        carry(recovery.linux)
        for slot in doc["members"]:
            recovery.linux.create_fixed(slot, doc)
        recovery.linux.sign_layouts(doc)
    cli("challenge")
    folder = state / "founding" / doc["operation"]
    nonce = json.loads((folder / "challenge.json").read_bytes())["nonce"]
    for slot, entry in doc["members"].items():
        if containers:
            observed = recovery.linux.floor(slot, nonce) if initial else recovery.linux.node(slot, doc, nonce)
            put(folder / "observations" / (entry["id"] + ".json"), observed)
            continue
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
    if mode:
        recovery.mark("five observations")
        cli("close")
        recovery.mark("closed")
        if initial:
            recovery.linux.budget(doc)
        report = cli("complete")
        assert (
            report["ok"]
            and report["archiveOK"]
            and all(r["channelVersion"] == version and r["hashOK"] for r in report["nodes"])
        )
        assert report["approval"] == ("CONSUMED" if recovery.single else "TWO_SIGNATURES")
        if initial:
            if not handover:
                recovery.linux.small_job()
            import first_founding_real
            first_founding_real.run(recovery.linux,doc)
            assert recovery.linux.count == 1
            if handover:
                recovery.handover.check()
                print("FRESH_0091_S5_FIRST_RENEWAL_OK", flush=True)
            else:
                print("FOUR_FOUNDED_RELAY_OK" if os.getenv("INV_FOUR_RELAY") == "1" else "FIVE_FOUNDING_TWO_RENEWALS_OK", flush=True)
        elif containers:
            assert recovery.runs == 3
            print("FIVE_RESTRICTED_SUCCESSION_OK", flush=True)
        if recovery.timed:
            assert recovery.events[-1]["elapsedSeconds"] >= 1200
            assert len([e for e in recovery.events if e["stage"].startswith("issued ")]) == 6
        if not initial:
            print(
                mode, "restricted stops, unchanged checkpoint, switched successor and five closures verified"
            )
        return
    if expired:
        cli("close", stop="after")
    else:
        boundary("close", (uses, [(op, "complete")], 6, 5))
    assert cli("status")["predecessor"]["phase"] == "complete"
    result = cli("complete")
    assert (
        result["ok"] and result["archiveOK"] and result["approval"] == result["issuance"] == "CONSUMED"
    )
    assert len(result["nodes"]) == 5 and result["retired"] == [dict(node=legacy[:12], verified=True)]
    assert all(row["channelVersion"] == version and row["hashOK"] for row in result["nodes"])
    assert "RETIRED" in cli("table")
    # Only the disposable fixture owner changes rows. The real CLI still uses the operator DSN.
    assert db.info.dbname.startswith("inv_test_") and db.info.host == "127.0.0.1"

    def damage(query, args):
        with db.transaction():
            db.execute("SET LOCAL session_replication_role=replica")
            return db.execute(query, args).fetchone()

    if expired:
        other = db.execute(
            """SELECT operation FROM sv_transition.fleet_foundings
            WHERE kind='begin' AND operation<>%s LIMIT 1""",
            (op,),
        ).fetchone()
        replace_origin = """UPDATE sv_transition.fleet_foundings SET origin_operation=%s
            WHERE operation=%s RETURNING 1"""
        damage(replace_origin, (other[0] if other else uuid4(), new))
        try:
            assert cli("complete", reject=True)["errors"] == ["ORIGIN"]
        finally:
            damage(replace_origin, (op, new))
        assert cli("complete") == result
    else:
        row = damage(
            "DELETE FROM sv_transition.closed_node_steps WHERE operation=%s AND node_id=%s RETURNING *",
            (op, ids["node3"]),
        )
        try:
            missing = cli("complete", reject=True)
            assert "node3" in missing["errors"] and missing["nodes"][2]["closedRows"] == 0
        finally:
            damage(
                "INSERT INTO sv_transition.closed_node_steps VALUES (%s,%s,%s,%s,%s) RETURNING 1", row
            )
        update = "UPDATE sv_transition.closed_node_steps SET evidence_digest=%s WHERE operation=%s AND node_id=%s RETURNING 1"
        damage(update, ("a" * 64, op, ids["node3"]))
        try:
            altered = cli("complete", reject=True)
            assert altered["errors"] == ["node3"] and not altered["nodes"][2]["hashOK"]
        finally:
            damage(update, (row[4], op, ids["node3"]))
        channel = damage(
            "DELETE FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s RETURNING *",
            (tenant, ids["node2"]),
        )
        try:
            assert cli("complete", reject=True)["errors"] == ["node2"]
        finally:
            damage(
                "INSERT INTO inv.node_channels VALUES ("
                + ",".join(["%s"] * len(channel))
                + ") RETURNING 1",
                channel,
            )
        assert cli("complete") == result
    if expired:
        approval_path = origin
        assert (state / "leaf-rotation.lock").exists()
        cli("release-lock")
    assert not (state / "leaf-rotation.lock").exists()
    original = channels.provision_channel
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
    bundles_for_next = prepare_batch(tmp_path, keys, ids, issuer, folder, e, put, offline=offline)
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
