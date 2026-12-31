"""Disposable joined journey. One new five-node environment per order."""
from dataclasses import replace
from pathlib import Path
import ast
import json
import io
import re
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


def revoke_and_close(request, cycle, slot, people, registry, api, retirement, between):
    target = Scenario(request, slot, cycle.bundle, cycle.output)
    assert inspect(target.name)["State"]["Running"]
    result = cycle.cp("revoke-node-certificate", "--node-id", target.identity, "--reason", "cessation-of-operation")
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
    flags = ["authorize-renewal-departure", "--bundle", cycle.bundle, *options]
    if between:
        retirement.premature()
    person, keys = people
    doc = cycle.cp(*flags, "--inspect", "--requester", person)
    assert doc["quarantine"]["receipt"]["receiptId"] == receipt
    assert {r["nodeId"] for r in doc["remaining"]} == set(cycle.workers)
    assert doc["removedNodeId"] == target.identity
    assert [doc["oldCertificate"], doc["nextCertificate"]] == [r["certificateSHA256"] for r in rows[-2:]]
    raw = canonical(doc)
    (folder / "approval.json").write_bytes(raw)
    publish_json(folder / "signatures.json", signed(raw, person, keys))
    plan = cycle.cp(*flags, "--check")
    assert plan["confirm"] == digest(raw) and not plan["applied"]
    applied = cycle.cp(*flags, "--apply", "--confirm", plan["confirm"])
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


def public_reason(result, normal):
    """Only fixed sentences from the public sources, exception class names and module names."""
    text = result.stderr.decode("utf-8", errors="replace")
    found = re.fullmatch(r"Device withdrawal refused: (.+)\.\n", text)
    if found:
        fixed = {node.value for folder in ("tools", "deploy/lan") for path in (normal / folder).glob("*.py")
                 for node in ast.walk(ast.parse(path.read_bytes()))
                 if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        return found[1] if found[1] in fixed else "sentence not public"
    found = re.fullmatch(r"Device withdrawal refused \(([A-Za-z]+)\)\.\n", text)
    if found:
        return found[1]
    found = re.search(r"\nModuleNotFoundError: No module named '([a-z_.]+)'\n\Z", text)
    return "module missing " + found[1] if found else "other failure"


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
        for member in members:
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

    def invoke(self, action, early=False):
        command = [sys.executable, self.program, action, "--state", self.cycle.state, "--commits", self.commits]
        for key in ("first-probe", "second-probe", "onsite-evidence"):
            command.extend(("--" + key, self.root / (key + ".json")))
        output = self.root / "approval.json"
        if action == "prepare":
            command.extend(("--roster", self.root / "roster.json", "--node", self.node, "--requester",
                            self.people[0], "--isolated-at", self.isolated, "--output", output))
        else:
            command.extend(("--approval", output, "--signatures", self.root / "signatures.json"))
        result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        if early or result.returncode:
            print("joined-refusal", action, "early" if early else "regular",
                  public_reason(result, self.program.parents[1]), file=sys.stderr, flush=True)
        if early:
            assert result.returncode == 1 and not result.stdout and result.stderr == EARLY
            assert not output.exists()
            return
        assert result.returncode == 0, "withdrawal command refused"
        return json.loads(result.stdout)

    def premature(self):
        self.evidence()
        before = withdrawal_state(self.request)
        journal = self.cycle.state / "leaf-rotation-batch.json"
        original = journal.read_bytes()
        names = set(self.root.iterdir())
        self.invoke("prepare", early=True)
        assert withdrawal_state(self.request) == before and journal.read_bytes() == original
        assert set(self.root.iterdir()) == names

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


def install_and_commit(request, cycle):
    cycle.preflight()
    for node, root in cycle.workers.items():
        permit = cycle.install_check(node)

        def install(*extra):
            return checked_json(cycle.worker, "install", "--worker-root", root, "--bundle",
                                cycle.bundle / "nodes" / node, "--fleet-check", permit, *extra)

        def stage(result):
            receipt = cycle.output / "installed" / (node + ".json")
            publish_json(receipt, result)
            cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", receipt)

        publication(cycle, request, node, "install", install, stage)
    cycle.cp("commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", cycle.output / "commits")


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
    cycle.cp("retire-leaf-rotation-batch", "--bundle", cycle.bundle, *flags, *cycle.departure_options)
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
        service = root / "source.conf"
        source = conninfo_to_dict(request["database"]["dsn"])
        assert all("\n" not in value and "\r" not in value for value in source.values())
        service.write_text("[journey]\n" + "".join(f"{key}={value}\n" for key, value in source.items()))
        service.chmod(0o600)
        env = {k:v for k,v in os.environ.items() if not k.startswith("PG")}
        env.update(PGSERVICEFILE=str(service), PGSERVICE="journey")
        options = ["--directory", root / "snapshot", "--ledger-owner", operator, "--expect-renewal", "extended"]

        def invoke(action, *args):
            result = subprocess.run([sys.executable, ROOT / "tools/pc3_restore.py", action, *options, *args],
                                    capture_output=True, env=env, timeout=900)
            if result.returncode:
                raise AssertionError("independent " + action + " refused")
            if action == "restore":
                (root / "result.json").write_bytes(result.stdout)
            return json.loads(result.stdout)

        snapshot = invoke("backup", "--revision", REVISION)
        assert snapshot["pinConfirmed"] is False
        restored = invoke("restore", "--manifest-sha256", snapshot["transferSha256"],
                          "--image", os.environ["RESTORE_IMAGE"])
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
    expiry = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    tip = receipt["receiptSha256"]
    backup = dict(purpose="saintvision/post-withdrawal-backup/v1", tenant=tenant, epoch=request["epoch"],
                  expires=expiry, originalCommitSha256=receipt["originalCommitSha256"],
                  gateVersion=gate, members=members, backups=inventory, receiptSha256=tip)
    command = [sys.executable, retirement.program, "record-restore", "--state", retirement.cycle.state,
               "--commits", retirement.commits, "--backups", root / "encrypted", "--recovery-identity", identity,
               "--manifest", manifest, "--restore-result", result]

    def sign(kind, document):
        path, signature = root / (kind + ".json"), root / (kind + ".sig")
        publish_json(path, document)
        raw = path.read_bytes()
        signature.write_bytes(signers[kind].sign(document["purpose"].encode() + bytes(1) + raw))
        signature.chmod(0o600)
        command.extend(("--" + kind, path, "--" + kind + "-signature", signature))
        return sha256(raw).hexdigest()

    report = dict(purpose="saintvision/post-withdrawal-restore/v2", expires=expiry,
                  backupSha256=sign("backup", backup), restored=inventory, receiptSha256=tip,
                  manifestSha256=sha256(manifest.read_bytes()).hexdigest(),
                  resultSha256=sha256(result.read_bytes()).hexdigest(), restoredAt=restored["restoredAt"])
    sign("restore", report)
    process = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=180)
    if process.returncode:
        print("joined-refusal record-restore regular", public_reason(process, retirement.program.parents[1]),
              file=sys.stderr, flush=True)
    assert process.returncode == 0, "record-restore refused"
    proof = json.loads(process.stdout)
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

    for slot in ORDERS[order]:
        cycle = new_cycle("joined-" + slot)
        between = order == "retire-first"
        if between:
            cycle.settle(request)
            verify_archive(cycle)
            original = archive(cycle).read_bytes()
        else:
            install_and_commit(request, cycle)
        retirement = Retirement(request, cycle, slot, people)
        node = retirement.node
        revoked[node] = pins(request, cycle, node)
        cycle.departure_options = revoke_and_close(
            request, cycle, slot, people, authority["revocations"], api, retirement, between)
        workers = dict(cycle.workers)
        check_members(request, workers, revoked)
        if between:
            assert archive(cycle).read_bytes() == original
            closed = archive(cycle)
            authorization = cycle.output / "commits/approval.json"
            sidecar = closed.with_suffix("." + read(authorization)["authorization"] + ".departure.json")
            assert list(closed.parent.glob(closed.stem + ".*.departure.json")) == [sidecar]
            closure = read(sidecar)
            assert closure["departureApprovalSHA256"] == digest(authorization.read_bytes())
            assert closure["previousArchiveSHA256"] == digest(original)
        else:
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
        publish_control_view(home, home.parent)
        observer = NodeObservation(database(request), client(home.parent))
        for survivor in workers:
            observer.poll_resources(NodePrincipal(request["tenant"], survivor))
        vote(api, "clear")
        assert withdrawal_state(request)[1][1] is False
        recipient = next(k for k, v in request["nodes"].items() if v["nodeId"] in workers)
        outcome = execute(dict(request, command="assignment-job", extra={"nodeSlot": recipient}))
        assert outcome["nodeSlot"] == recipient and outcome["status"] == "PASS" and outcome["jobId"]
        check_members(request, workers, revoked)
        vote(api, "kill")
        assert withdrawal_state(request)[1][1] is True
        previous = cycle.bundle
        if between:
            survivor = new_cycle("survivors-" + slot)
            survivor.settle(request)
            verify_archive(survivor)
            check_members(request, workers, revoked)
            previous = survivor.bundle
        following = new_cycle("regular-after-" + slot)
        following.settle(request)
        verify_archive(following)
        check_members(request, workers, revoked)
        previous = following.bundle
    backup_restore(request, home)
    check_members(request, workers, revoked)
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case": order, "result": "PASS"})
