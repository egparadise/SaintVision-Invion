"""Disposable joined journey. One new five-node environment per order."""
import shell_trial as shell
from dataclasses import replace
from pathlib import Path
import json
import io
import tarfile
import os
import subprocess
import sys
import tempfile
import shutil
import secrets
import time
from datetime import datetime, timezone, timedelta
from hashlib import sha256

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from renewal_continuity import RegularCycle, archive, checked_json, prepare, publication, publish_json, read, canonical, digest, x509, hashes
from five_fleet_replacement_sequence import signed
from fixed_renewal_interruptions import inspect, Scenario
from inv.errors import DomainError
from inv.node_channels import assert_channel, proof

ROOT = Path(__file__).resolve().parents[1]
REVISION = "0090_renewal_survivors"
ORDERS = {"renew-first": ("node2",), "retire-first": ("node4",), "second-loss": ("node2", "node3")}
EARLY = (b"Device withdrawal refused: DEPARTURE_NOT_CLOSED: record and close the regular "
         b"departure of this device first.\n")


def source_files(request, folder):
    """The service and password files of the backup account, as the field keeps them."""
    source = conninfo_to_dict(request["database"]["dsn"])
    assert all("\n" not in value and "\r" not in value for value in source.values())
    services, passwords = folder / ".pg_service.conf", folder / ".pgpass"
    secret = source.pop("password").replace("\\", "\\\\").replace(":", "\\:")
    for path, text in ((services, "[journey]\n" + "".join(f"{k}={v}\n" for k, v in source.items())),
                       (passwords, "*:*:*:*:" + secret + "\n")):
        path.touch(mode=0o600, exist_ok=False)
        path.write_text(text)
    return services, passwords


def restore_precheck(request, cycle):
    """NB-122, immediately before the planned revocation."""
    home = Path(request["workspace"]) / "operator"
    # The identity recorded with the first record, not one read from the database being checked.
    approved = read(home / "independent/verified.json")
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SET TRANSACTION READ ONLY")
        (operator,) = db.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton").fetchone()
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        folder, output = Path(tmp), Path(tmp) / "result"
        output.mkdir(mode=0o700)
        services, passwords = source_files(request, folder)
        settings, source = folder / "settings.json", folder / "approved"
        for path, text in ((source, f"{approved['systemIdentifier']}\n{approved['databaseOid']}\n"),
                           (settings, json.dumps(dict(service="journey", expected="journey", operator=operator,
                                                      services=str(services), passwords=str(passwords))))):
            path.touch(mode=0o600)
            path.write_text(text)
        tool = folder / "precheck.py"
        shutil.copyfile(ROOT / "tests/field_restore_precheck/precheck.py", tool)
        shell.execute("precheck", PRECHECK=tool, FIELD_PY="/field-venv/bin/python",
                      FIELD_PY_TARGET="/usr/bin/python3.12", CHECK_SETTINGS=settings,
                      APPROVED_SOURCE=source, CHECK_OUTPUT=output)
        assert not list(output.iterdir())


def revoke_and_close(request, cycle, slot, people, registry, api, retirement, between):
    target = Scenario(request, slot, cycle.bundle, cycle.output)
    assert inspect(target.name)["State"]["Running"]
    shell.begin(cycle, target, registry, people[0])
    restore_precheck(request, cycle)
    result = shell.execute("revoke")
    assert result["channel"] == "revoked"
    subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock","stop",target.name],
                   timeout=30,capture_output=True,check=True)
    assert not inspect(target.name)["State"]["Running"]
    finalized = read(cycle.state / "leaf-rotation-batch.json")["phase"] == "finalized"
    assert finalized == between
    interval = "no-renewal-in-progress" if finalized else "stop-not-confirmed"
    control = api("GET", "nodes/" + target.identity + "/control")
    source = api("GET", "nodes/" + target.identity + "/quarantine-source")
    assert source["nodeId"] == target.identity and source["mode"] == "already-revoked"
    del source["nodeId"]
    data = dict(expectedVersion=control["version"], reasonCode="incident", quarantine=dict(source, stoppedInterval=interval))
    result = vote(api, "quarantine", target.identity, data)
    assert result["control"]["nodeStatus"] == "quarantined"
    receipt = result["quarantineReceipt"]["receiptId"]
    renewal = cycle.interrupted
    attempt, tenant, identity, epoch, batch, phase = renewal.key
    assert identity == target.identity and phase == "install"
    connection = cycle.output / "handoff.private"
    with connection.open("x") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(renewal.db._dsn)
    try:
        result = shell.execute("handoff", connection=connection, tenant=tenant, epoch=epoch,
                               attempt=attempt, batch=batch, publication=phase)
        assert result["result"] == "isolated" and renewal.status()["phase"] == "isolated"
    finally:
        connection.unlink()
    del cycle.workers[target.identity]
    rows = read(registry)
    for name in ("previous-node-cert.pem", "node-cert.pem"):
        leaf = x509.load_pem_x509_certificate((target.bundle / name).read_bytes())
        rows.append(dict(certificateSHA256=leaf.fingerprint(hashes.SHA256()).hex(),
                         serialNumber=str(leaf.serial_number), reason="cessation-of-operation",
                         revokedAt=datetime.now(timezone.utc).isoformat()))
    registry.write_bytes(canonical(rows))
    folder = cycle.output / "commits"
    folder.mkdir(exist_ok=True)
    options = ["--departure", folder, "--revocations", registry]
    person, keys = people
    shell.execute("inputs")
    doc = shell.execute("inspect")
    assert doc["quarantine"]["receipt"]["receiptId"] == receipt
    assert {r["nodeId"] for r in doc["remaining"]} == set(cycle.workers)
    assert doc["removedNodeId"] == target.identity
    assert [doc["oldCertificate"], doc["nextCertificate"]] == [r["certificateSHA256"] for r in rows[-2:]]
    raw = canonical(doc)
    assert (folder / "approval.json").read_bytes() == raw
    publish_json(folder / "signatures.json", signed(raw, person, keys))
    plan = shell.execute("check")
    assert plan["confirm"] == digest(raw) and not plan["applied"]
    applied = shell.execute("apply", confirm=plan["confirm"])
    assert applied["applied"]
    assert not inspect(target.name)["State"]["Running"]
    return options


def withdrawal_state(request):
    tenant = request["tenant"]
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        return (db.execute("SELECT to_jsonb(w) FROM sv_transition.membership_withdrawals w "
                           "WHERE tenant=%s ORDER BY 1", (tenant,)).fetchall(),
                db.execute("SELECT version,kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                           (tenant,)).fetchone(),
                db.execute("SELECT node_id,version,enabled FROM inv.node_channels WHERE tenant_id=%s "
                           "ORDER BY node_id", (tenant,)).fetchall())


class Retirement:
    def __init__(self, request, cycle, slot, people):
        self.request, self.cycle, self.people = request, cycle, people
        self.worker_root = cycle.workers[request["nodes"][slot]["nodeId"]]
        self.node = request["nodes"][slot]["nodeId"]
        self.container = request["nodes"][slot]["container"]
        self.root = cycle.output / "withdrawal"
        self.commits = self.root / "commits"
        self.program = cycle.pilot.with_name("node_withdrawal_command.py")
        self.root.mkdir(mode=0o700)
        self.commits.mkdir(mode=0o700)
        members = {row["nodeId"] for row in read(cycle.bundle / "batch.json")["nodes"]}
        roster = {k: v["nodeId"] for k, v in request["nodes"].items() if v["nodeId"] in members}
        assert set(roster.values()) == members
        publish_json(self.root / "roster.json", roster)
        self.members = members

    def copy_commits(self):
        cycle = self.cycle
        for member in self.members:
            name = member + ".json"
            shutil.copyfile(cycle.output / "commits" / name, self.commits / name)
            (self.commits / name).chmod(0o600)

    def observe(self):
        # Two actual stop checks in the isolated fixture, never backdate a probe.
        from node_host_container import require_paused
        require_paused(self.worker_root)
        inspected = inspect(self.container)
        assert inspected["State"]["Status"] == "exited" and not inspected["State"]["Restarting"]
        assert inspected["HostConfig"]["RestartPolicy"]["Name"] in ("", "no")
        image = self.request["execution"]["imageDigest"]
        running = subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                                  "ps", "--quiet", "--filter", "ancestor=" + image],
                                 capture_output=True, timeout=10, check=True)
        assert not running.stdout.strip()
        with psycopg.connect(self.request["database"]["dsn"]) as db:
            db.execute("SET TRANSACTION READ ONLY")
            tenant = self.request["tenant"]
            db.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            db.row_factory = dict_row
            channel = proof(db.execute("SELECT * FROM inv.node_channels "
                                       "WHERE tenant_id=%s AND node_id=%s AND NOT enabled",
                                       (tenant, self.node)).fetchone())
        from five_fleet_cpu import client
        from five_fleet_renew_stage import publish_control_view
        workspace = Path(self.request["workspace"])
        publish_control_view(workspace / "operator", workspace)
        transport = client(workspace)
        try:
            transport.probe(channel, {"nonce": secrets.token_hex(32)}, timeout=5)
        except DomainError as exc:
            assert (exc.code, exc.status) == ("NODE-0030", 503)
        else:
            raise AssertionError("isolated device still answered")
        assert not inspect(self.container)["State"]["Running"]
        version, cert = channel.version, channel.certificate_sha256
        return dict(tenant=tenant, epoch=self.request["epoch"], node=self.node, certificate=cert,
                    channelVersion=version, utc=datetime.now(timezone.utc).isoformat(),
                    result="no-authenticated-response")

    def evidence(self):
        first = self.observe()
        self.isolated = first["utc"]
        publish_json(self.root / "first-probe.json", first)
        time.sleep(3601)
        second = self.observe()
        publish_json(self.root / "second-probe.json", second)
        person, keys = self.people
        site = dict(second, result="hardware-failure", author=next(k for k in keys if k != person),
                    hostBoot="inactive-disabled", physicalOrNetworkIsolationConfirmed=True,
                    stopConfirmation=dict(nodeContainer="stopped", restartPolicy="disabled",
                                          workContainers="none-running"))
        publish_json(self.root / "onsite-evidence.json", site)

    def invoke(self, action):
        shell.bind(COMMITS=self.commits, ROSTER=self.root / "roster.json",
                   ISOLATED_AT_UTC=self.isolated, FIRST=self.root / "first-probe.json",
                   SECOND=self.root / "second-probe.json", ONSITE=self.root / "onsite-evidence.json",
                   DOCUMENT=self.root / "approval.json", SIGNATURES=self.root / "signatures.json")
        return shell.execute(action)

    def record(self):
        before = withdrawal_state(self.request)
        prepared = self.invoke("prepare")
        raw = (self.root / "approval.json").read_bytes()
        assert prepared["sha256"] == sha256(raw).hexdigest()
        assert json.loads(raw)["departure"]["approvalSha256"] == sha256(
            (self.cycle.output / "commits/approval.json").read_bytes()).hexdigest()
        publish_json(self.root / "signatures.json", signed(raw, *self.people))
        stored = self.invoke("record")
        assert stored["approvalSha256"] == prepared["sha256"] and stored["removedNodeId"] == self.node
        assert {m["nodeId"] for m in stored["remaining"]} == set(self.cycle.workers)
        assert self.invoke("record") == stored
        after = withdrawal_state(self.request)
        assert len(after[0]) == len(before[0]) + 1 and after[1][1] is True
        return stored


def check_members(request, active, revoked):
    with psycopg.connect(request["database"]["dsn"], row_factory=dict_row) as db:
        # assert_channel takes FOR SHARE. Keep its row lock until both pins are checked.
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
        rows = db.execute("SELECT * FROM inv.node_channels WHERE tenant_id=%s", (request["tenant"],)).fetchall()
        assert {row["node_id"] for row in rows if row["enabled"]} == set(active)
        for node, channels in revoked.items():
            assert node not in active and len(channels) == 2
            for channel in channels:
                try:
                    assert_channel(db, channel)
                except DomainError as exc:
                    assert (exc.code, exc.status) == ("NODE-0033", 403)
                else:
                    raise AssertionError("retired channel accepted")
        db.rollback()


def pins(request, cycle, node):
    with psycopg.connect(request["database"]["dsn"], row_factory=dict_row) as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
        current = proof(db.execute("SELECT * FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                   (request["tenant"], node)).fetchone())
    doc = read(cycle.bundle / "nodes" / node / "rotation.json")
    return {replace(current, certificate_sha256=doc[key])
            for key in ("currentNodeCertificateSHA256", "nextNodeCertificateSHA256")}


def install_one(request, cycle, node, permit, before=False):
    root = cycle.workers[node]

    def install(*extra):
        return checked_json(cycle.worker, "install", "--worker-root", root, "--bundle",
                            cycle.bundle / "nodes" / node, "--fleet-check", permit, *extra)

    def stage(result):
        receipt = cycle.output / "installed" / (node + ".json")
        publish_json(receipt, result)
        if before:
            return cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", receipt)
        return shell.execute("stage", installed=receipt)

    publication(cycle, request, node, "install", install, stage)


def interrupt_install(request, cycle, slot):
    from five_fleet_stop import provision_scope, NodeTLSClient
    target = request["nodes"][slot]["nodeId"]
    cycle.preflight()
    first = next(n for n in cycle.workers if n != target)
    install_one(request, cycle, first, cycle.install_check(first), before=True)
    assert read(cycle.state / "leaf-rotation-batch.json")["phase"] == "staging"
    cycle.interrupted = provision_scope(cycle, request, target, "install")
    client = NodeTLSClient(ca_file=cycle.state / "ca.pem", certificate_file=cycle.state / "control-cert.pem",
                           key_file=cycle.state / "control-key.pem")
    assert cycle.interrupted.publish(lambda *_: None, client=client, seconds=90) == "restarting"
    return first


def resume_install(request, cycle, first):
    from five_fleet_regular_cycle import retain_control_certificate
    nonce = secrets.token_hex(32)
    folder = cycle.output / "remaining"
    private = cycle.output / "permits"
    private.mkdir(mode=0o700)
    for node, root in cycle.workers.items():
        proof = checked_json(cycle.worker, "inspect-install", "--worker-root", root,
                             "--bundle", cycle.bundle / "nodes" / node, "--nonce", nonce)
        publish_json(folder / (node + ".json"), proof)
    shell.bind(PRIVATE=private, PROOFS=folder, NONCE=nonce)
    shell.execute("fleet")
    for node in cycle.workers:
        if node != first:
            shell.bind(SURVIVOR_NODE=node)
            shell.execute("permit")
            install_one(request, cycle, node, Path(shell.bindings["PERMIT"]))
    retain_control_certificate(cycle.state, cycle.state.parent / "retired-control")
    shell.execute("commit", commits=cycle.output / "commits")


def finish(request, cycle):
    flags = []
    for node, root in cycle.workers.items():
        bundle = cycle.bundle / "nodes" / node

        def finalize(*extra):
            return checked_json(cycle.worker, "finalize", "--worker-root", root, "--bundle", bundle,
                                "--commit-receipt", cycle.output / "commits" / (node + ".json"), *extra)

        publication(cycle, request, node, "finalize", finalize, lambda result: result)
        result = checked_json(cycle.worker, "attest-finalized", "--worker-root", root, "--bundle", bundle)
        receipt = cycle.output / "settled" / (node + ".json")
        publish_json(receipt, result)
        flags.extend(("--finalized-receipt", receipt))
    shell.execute("retire", first=flags[1], second=":".join(map(str, flags[3::2])))
    verify_archive(cycle)


def verify_archive(cycle):
    records = read(archive(cycle))["nodeFinalizations"]
    assert set(records) == set(cycle.workers)
    for node, raw in records.items():
        assert raw.encode() == (cycle.output / "settled" / (node + ".json")).read_bytes()
        assert json.loads(raw)["schemaVersion"] == "saintvision-node-finalized-attestation:4"


def backup_restore(request, home, verify=None):
    # Restore into the tool's isolated cluster, never into the source.
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SET TRANSACTION READ ONLY")
        assert db.execute("SELECT version_num FROM public.alembic_version").fetchall() == [(REVISION,)]
        (operator,) = db.execute("SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton").fetchone()
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        root = Path(tmp)
        account = root / "account"
        account.mkdir(mode=0o700)
        source_files(request, account)
        # NB-51a reads the default files of its account and expects no other PG setting.
        env = {k:v for k,v in os.environ.items() if not k.startswith("PG")}
        env["HOME"] = str(account)
        shell.bind(RESULT=root / "result.json")
        snapshot = shell.execute("backup", environment=env, snapshot=root / "snapshot", operator=operator)
        assert snapshot["pinConfirmed"] is False
        shutil.copytree(root / "snapshot", root / "copy")
        restored = shell.execute("restore", environment=env, copy=root / "copy", operator=operator,
                                 image=os.environ["RESTORE_IMAGE"].removeprefix("sha256:"),
                                 transfer=snapshot["transferSha256"])
        assert restored["revision"] == REVISION and restored["network"] == "none"
        assert restored["manifestSha256"] == snapshot["transferSha256"]
        assert all(restored[key] is True for key in ("pinConfirmed", "rebind", "contentMatched",
                   "rowCountsMatched", "sequencesMatched", "ownerAclMatched", "removed"))
        if verify:
            verify(root, restored)


def encrypted_inventory(request, workers, root, identity):
    directory = root / "encrypted"
    directory.mkdir(mode=0o700)
    inventory = {}

    def age(*args, data=None):
        result = subprocess.run(args, input=data, capture_output=True, timeout=150)
        assert result.returncode == 0, "backup encryption or recovery failed"
        return result.stdout

    recipient = age("age-keygen", "-y", identity).decode().strip()

    def roundtrip(name, data):
        path = directory / name
        path.write_bytes(age("age", "-r", recipient, data=data))
        path.chmod(0o600)
        inventory[name] = sha256(path.read_bytes()).hexdigest()
        assert age("age", "-d", "-i", identity, path) == data

    dump = (root / "snapshot/snapshot.dump").read_bytes()
    assert sha256(dump).hexdigest() == read(root / "snapshot/manifest.json")["archiveSha256"]
    roundtrip("control-db.dump.age", dump)
    for entry in request["nodes"].values():
        if entry["nodeId"] not in workers:
            continue
        for role in ("config", "state"):
            base = Path(entry[role])
            assert base.is_dir() and not base.is_symlink()
            with io.BytesIO() as output:
                with tarfile.open(fileobj=output, mode="w") as tar:
                    for item in sorted(base.rglob("*")):
                        name = item.relative_to(base)
                        if role == "config" and name.parts[0] == "state":
                            continue
                        assert not item.is_symlink()
                        if item.is_file():
                            tar.add(item, arcname=str(name), recursive=False)
                with tarfile.open(fileobj=io.BytesIO(output.getvalue())) as recovered:
                    assert recovered.getmembers()
                    for member in recovered.getmembers():
                        assert member.isfile() and recovered.extractfile(member).read() == (base / member.name).read_bytes()
                roundtrip(entry["nodeId"] + "-" + role + ".tar.age", output.getvalue())
    assert len(inventory) == 1 + 2 * len(workers)
    return inventory


def record_restore(request, retirement, receipt, signers, root, restored):
    manifest, result = root / "snapshot/manifest.json", root / "result.json"
    identity = Path(request["workspace"]) / "operator/recovery/age-identity"
    inventory = encrypted_inventory(request, retirement.cycle.workers, root, identity)
    tenant = request["tenant"]
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SET TRANSACTION READ ONLY")
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        gate, = db.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s AND kill_switch",
                           (tenant,)).fetchone()
        rows = db.execute("""SELECT c.node_id,c.version,c.certificate_sha256,s.operation::text,s.evidence_digest
                    FROM inv.node_channels c JOIN sv_transition.closed_node_steps s
                    ON s.node_id=c.node_id AND s.channel_version=c.version
                    WHERE c.tenant_id=%s AND c.enabled ORDER BY c.node_id""", (tenant,)).fetchall()
    assert [row[0] for row in rows] == sorted(retirement.cycle.workers)
    members = [dict(nodeId=n, channelVersion=v, certificate=c, operation=o, closeEvidence=h)
               for n, v, c, o, h in rows]
    tip = receipt["receiptSha256"]
    out = root / "records"
    shell.bind(BACKUPS_DIR=root / "encrypted", KEY=identity, MANIFEST=manifest,
               BACKUP=out / "backup.json", RESTORE=out / "restore.json",
               BACKUP_SIG=out / "backup.sig", RESTORE_SIG=out / "restore.sig")
    shell.execute("author", OUT=out)
    for kind in ("backup", "restore"):
        raw = (out / (kind + ".json")).read_bytes()
        payload = (out / (kind + ".to-sign")).read_bytes()
        doc = json.loads(raw)
        assert doc["receiptSha256"] == tip
        assert payload == doc["purpose"].encode() + bytes(1) + raw
        if kind == "backup":
            assert doc["members"] == members and doc["backups"] == inventory and doc["gateVersion"] == gate
        else:
            assert doc["restored"] == inventory and doc["restoredAt"] == restored["restoredAt"]
        (out / (kind + ".sig")).write_bytes(signers[kind].sign(payload))
    proof = shell.execute("record_restore")
    assert proof["gateVersion"] == gate and proof["receiptSha256"] == tip
    assert len(bytes.fromhex(proof["release"])) == 32 and datetime.fromisoformat(proof["expires"]) > datetime.now(timezone.utc)


def vote(api, action, node=None, intent=None):
    if action == "quarantine":
        assert node and intent
        url = "nodes/" + node + "/quarantine"
    else:
        assert action in ("kill", "clear") and node is None
        gate = api("GET", "operations/kill-switch")
        intent = dict(expectedVersion=gate["version"], reasonCode="maintenance")
        url = "operations/kill-switch" + ("/clear" if action == "clear" else "")
    path = "operations/containment-approvals"
    approval = api("POST", path, dict(intent, operation=action, nodeId=node))["approvalId"]
    base = path + "/" + approval
    for actor, state in (("approver1", "pending"), ("approver2", "approved")):
        challenge = api("POST", base + "/challenge", {}, actor)
        assert api("POST", base + "/decision", dict(challenge, decision="approve"), actor)["status"] == state
    result = api("POST", url, dict(intent, approvalId=approval))
    assert result["approvalId"] == approval
    assert api("GET", base)["status"] == "consumed"
    return result


def run(request, order, people, api, signers):
    from five_fleet_assignment import run as execute
    from five_fleet_cpu import client
    from five_fleet_workload import database
    from inv.observation import NodeObservation
    from inv.tooling import NodePrincipal
    from five_fleet_renew_stage import publish_control_view
    assert __debug__ and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and os.geteuid() == 0
    assert not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    home = Path(request["workspace"]) / "operator"
    assert home.resolve().is_relative_to("/var/lib") and request["command"] == "five-rerenew"
    workers = {entry["nodeId"]: home / "workers" / slot for slot, entry in request["nodes"].items()}
    assert len(workers) == 5
    csrs = {entry["nodeId"]: home / "initial-delivery" / slot / "request.pem"
            for slot, entry in request["nodes"].items()}
    authority = {key: home / "authority" / name for key, name in (
        ("ca-key","issuer.key"), ("ca-key-password-file","issuer.password"),
        ("ca-chain","ca.pem"), ("revocations","revocations.json"))}
    previous = home / "batches/five-renew"
    revoked = {}

    def new_cycle(label):
        cycle = RegularCycle(pilot=home / "normal/tools/lan_pilot.py",
                             worker=home / "normal/deploy/lan/worker_leaf_rotation.py",
                             state=home / "state", output=home / "rounds" / label,
                             bundle=home / "batches" / label, worker_roots=workers)
        cycle.previous_bundle = previous
        prepare(cycle, csrs, authority, 3600)
        assert {row["nodeId"] for row in read(cycle.bundle / "batch.json")["nodes"]} == set(workers)
        return cycle

    assert order == "renew-first"
    for slot in ORDERS[order]:
        cycle = new_cycle("joined-" + slot)
        between = False
        first = interrupt_install(request, cycle, slot)
        retirement = Retirement(request, cycle, slot, people)
        node = retirement.node
        revoked[node] = pins(request, cycle, node)
        cycle.departure_options = revoke_and_close(
            request, cycle, slot, people, authority["revocations"], api, retirement, between)
        workers = dict(cycle.workers)
        check_members(request, workers, revoked)
        resume_install(request, cycle, first)
        retirement.copy_commits()
        finish(request, cycle)
        retirement.evidence()
        with psycopg.connect(request["database"]["dsn"]) as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
            assert db.execute("SELECT count(*) FROM inv.renewal_departures "
                              "JOIN inv.renewal_departure_closures USING(tenant,epoch,authorization_id) "
                              "WHERE tenant=%s AND epoch=%s", (request["tenant"], request["epoch"])
                              ).fetchone() == (len(revoked),)
        receipt = retirement.record()
        check_members(request, workers, revoked)
        backup_restore(request, home, lambda root, result: record_restore(
            request, retirement, receipt, signers, root, result))
        check_members(request, workers, revoked)
        shell.complete()
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": order, "result": "PASS"})
