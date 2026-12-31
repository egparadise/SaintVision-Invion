"""Single disposable Linux journey. All publication and closure proofs come from installed commands."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import hashes

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from five_fleet_stop import publication
from five_fleet_replacement_sequence import signed, voters
from five_fleet_survivor_probe import quarantine
from fixed_renewal_interruptions import Scenario, inspect
from node_departure_receipt import canonical
from node_transition_approval import TRUST, digest


def read(path):
    return json.loads(path.read_bytes())


def archive(cycle):
    batch = read(cycle.bundle / "batch.json")
    return cycle.state / "leaf-rotation-finalized" / (batch["batchId"] + ".json")


def interrupt_job(request):
    from concurrent.futures import ThreadPoolExecutor
    from five_fleet_cpu import client, docker, fixture_signer
    from five_fleet_workload import database, deliver, enqueue
    from five_fleet_containment import vote_gate

    root = Path(request["workspace"])
    node = request["nodes"]["node2"]
    key = fixture_signer(root / "policy-signing/cpu-policy-key.pem", node)
    db = database(request)
    job, _ = enqueue(request, "node2", db, client(root), key, "short-restart")
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(deliver, request, job, client(root))
        until = time.monotonic() + 12
        while time.monotonic() < until:
            cid = docker("ps", "--no-trunc", "--filter", "label=ai.saintvision.command=" + job,
                         "--format", "{{.ID}}")
            if len(cid) == 64:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("running workload required")
        assert docker("inspect", "--format", "{{.State.Running}}", cid) == "true"
        docker("kill", node["container"])
        assert sent.result(timeout=40) != "stopped"
    vote_gate(db, request["tenant"], "kill")
    return job


def check_unknown(request, job):
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
        assert db.execute("""SELECT r.state,d.phase,d.next_attempt_at>=date '9999-01-01'
            FROM inv.runs r JOIN inv.execution_deliveries d USING(tenant_id,run_id)
            JOIN inv.evidence e USING(tenant_id,run_id)
            WHERE d.tenant_id=%s AND d.command_id=%s
            AND e.envelope->>'action'='node-revoked.outcome-unknown.may-have-completed'""",
            (request["tenant"], job)).fetchall() == [("failed", "uncertain", True)]


def revoke(request, cycle, slot, people, registry, *, previous=None, fault=False, isolated=None):
    target = isolated[0] if isolated else Scenario(request, slot, cycle.bundle, cycle.output)
    assert inspect(target.name)["State"]["Running"] is not (fault or bool(isolated))
    result = cycle.cp("revoke-node-certificate", "--node-id", target.identity, "--reason", "cessation-of-operation")
    assert result["channel"] == "revoked"
    # Require both server decisions independently of device reachability.
    from dataclasses import replace
    from inv.node_channels import assert_channel, proof
    from inv.errors import DomainError
    from psycopg.rows import dict_row
    with psycopg.connect(target.dsn, row_factory=dict_row) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (target.tenant,))
        channel = proof(db.execute("SELECT * FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                   (target.tenant,target.identity)).fetchone())
        spec = read(target.bundle / "rotation.json")
        for field in ("currentNodeCertificateSHA256", "nextNodeCertificateSHA256"):
            try:
                assert_channel(db, replace(channel,certificate_sha256=spec[field]))
            except DomainError as exc:
                assert (exc.code,exc.status) == ("NODE-0033",403)
            else:
                raise AssertionError("unexpected channel acceptance")
    if not fault and not isolated:
        subprocess.run(["/usr/bin/docker","--host","unix:///var/run/docker.sock","stop",target.name],
                   timeout=30,capture_output=True,check=True)
    assert not inspect(target.name)["State"]["Running"]
    interval = ("no-renewal-in-progress" if read(cycle.state / "leaf-rotation-batch.json")["phase"] == "finalized"
                else "stop-not-confirmed")
    receipt = isolated[1] if isolated else quarantine(target, request["epoch"], stopped_interval=interval)
    if isolated:
        from five_fleet_storage import checkpoint
        checkpoint("revoked-both-certificates")
    del cycle.workers[target.identity]
    rows = read(registry)
    for name in ("previous-node-cert.pem", "node-cert.pem"):
        leaf = x509.load_pem_x509_certificate((target.bundle / name).read_bytes())
        rows.append(dict(certificateSHA256=leaf.fingerprint(hashes.SHA256()).hex(),
                         serialNumber=str(leaf.serial_number), reason="cessation-of-operation",
                         revokedAt=datetime.now(timezone.utc).isoformat()))
    registry.write_bytes(canonical(rows))
    folder = cycle.output / "commits"
    folder.mkdir(mode=0o700, exist_ok=True)
    options = ["--departure", folder, "--revocations", registry]
    flags = ["authorize-renewal-departure", "--bundle", cycle.bundle, *options]
    if previous:
        deadline = datetime.fromisoformat(read(cycle.bundle / "batch.json")["overlapExpiresAt"])
        delay = deadline.timestamp() - time.time()
        assert 0 < delay <= 900
        time.sleep(delay + 2)
        flags.extend(("--previous-archive", previous))
    person, keys = people
    doc = cycle.cp(*flags, "--inspect", "--requester", person)
    assert doc["quarantine"]["receipt"]["receiptId"] == receipt
    assert {r["nodeId"] for r in doc["remaining"]} == set(cycle.workers)
    assert doc["removedNodeId"] == target.identity
    assert [doc["oldCertificate"], doc["nextCertificate"]] == [r["certificateSHA256"] for r in rows[-2:]]
    raw = canonical(doc)
    (folder / "approval.json").write_bytes(raw)
    publish_json(folder / "signatures.json", signed(raw, person, keys))
    if previous:
        proofs = cycle.output / "current"
        for node, root in cycle.workers.items():
            proof = checked_json(cycle.worker, "observe-floor", "--worker-root", root, "--nonce", digest(raw))
            publish_json(proofs / (node + ".json"), proof)
        flags.extend(("--peer-floor-observations", proofs))
    plan = cycle.cp(*flags, "--check")
    assert plan["confirm"] == digest(raw) and not plan["applied"]
    outcome = cycle.cp(*flags, "--apply", "--confirm", plan["confirm"])
    assert outcome["applied"]
    if isolated:
        checkpoint("departure-approved-applied")
    if fault:
        assert outcome["projectLimitReviewRequired"] and outcome["projectLimitNotice"]
        assert {r["kind"]: r["amount"] for r in outcome["retainedLeases"]} == {
            "cpu": 500, "memory": 67108864}
    elif previous or interval == "no-renewal-in-progress":
        assert outcome["retainedLeases"] == [] and not outcome["projectLimitReviewRequired"]
    assert not inspect(target.name)["State"]["Running"]
    return options


def prepare(cycle, csrs, authority, overlap):
    proofs, nonce = cycle.floors()
    flags = []
    for node in cycle.workers:
        flags.extend(("--csr", csrs[node]))
    for name, path in authority.items():
        flags.extend(("--" + name, path))
    cycle.cp("prepare-leaf-rotation-batch", *flags, "--output", cycle.bundle,
             "--peer-floor-observations", proofs, "--peer-floor-nonce", nonce,
             "--safety-window-hours", 72, "--leaf-valid-seconds", 258900, "--overlap-seconds", overlap)


def run(request):
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
    assert not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    home = Path(request["workspace"]) / "operator"
    assert home.resolve().is_relative_to("/var/lib") and request["command"] == "five-rerenew"
    people = voters()
    for who in people[1].keys() - {people[0]}:
        shutil.copytree(TRUST / "overlap-approvers" / who, TRUST / "withdrawal-approvers" / who)
    workers = {entry["nodeId"]: home / "workers" / slot for slot, entry in request["nodes"].items()}
    csrs = {entry["nodeId"]: home / "initial-delivery" / slot / "request.pem"
            for slot, entry in request["nodes"].items()}
    authority = {key: home / "authority" / name for key, name in (
        ("ca-key","issuer.key"), ("ca-key-password-file","issuer.password"),
        ("ca-chain","ca.pem"), ("revocations","revocations.json"))}
    previous = home / "batches/five-renew"
    case = request["extra"]["case"]
    rounds = {
        "renewal-installation": ("installation", "next", "again"),
        "renewal-continuity": ("departure", "installation", "next", "again"),
        "renewal-idle": ("abort", "next", "again"),
        "renewal-work": ("next", "again"),
    }[case]
    job = None
    first = None
    if case in ("renewal-idle", "renewal-work"):
        cycle = RegularCycle(pilot=home / "normal/tools/lan_pilot.py",
                             worker=home / "normal/deploy/lan/worker_leaf_rotation.py",
                             state=home / "state", output=home / "rounds/five-renew",
                             bundle=previous, worker_roots=workers)
        last = archive(cycle)
        original = last.read_bytes()
        if case == "renewal-work":
            job = interrupt_job(request)
        revoke(request, cycle, "node2", people, authority["revocations"], fault=job is not None)
        assert last.read_bytes() == original
        assert len(list(last.parent.glob(last.stem + ".*.departure.json"))) == 1
        if job:
            check_unknown(request, job)
        workers = cycle.workers
    for label in rounds:
        cycle = RegularCycle(pilot=home / "normal/tools/lan_pilot.py",
                             worker=home / "normal/deploy/lan/worker_leaf_rotation.py",
                             state=home / "state", output=home / "rounds" / label,
                             bundle=home / "batches" / label, worker_roots=workers)
        cycle.previous_bundle = previous
        prepare(cycle, csrs, authority, 900 if label == "abort" else 3600)
        if label == "abort":
            revoke(request, cycle, "node3", people, authority["revocations"], previous=last)
            assert read(archive(cycle))["schemaVersion"] == "saintvision-lan-revoked-abort:1"
            assert read(cycle.state / "leaf-rotation-batch.json") == json.loads(read(last)["terminalJournalRaw"])
            workers = cycle.workers
            continue
        if label in ("departure", "installation"):
            cycle.preflight()
            cycle.departure_options = []
            target = request["nodes"]["node3"]["nodeId"]
            order = sorted(cycle.workers, key=lambda n: n == target)
            for index, node in enumerate(order):
                if label == "installation" and index == 1:
                    assert read(cycle.state / "leaf-rotation-batch.json")["phase"] == "staging"
                    cycle.departure_options = revoke(request,cycle,"node3",people,authority["revocations"])
                    second = read(cycle.output / "commits/approval.json")
                    assert second["previousApprovalSHA256"] == first and second["generation"] == (2 if first else 1)
                    assert second["purpose"] == "saintvision/renewal-revoked-install/v1"
                if node not in cycle.workers:
                    assert node == target and label == "installation"
                    continue
                root = cycle.workers[node]
                permit = cycle.install_check(node)

                def install(*extra):
                    return checked_json(cycle.worker, "install", "--worker-root", root,
                                        "--bundle", cycle.bundle / "nodes" / node, "--fleet-check", permit, *extra)

                def stage(proof):
                    receipt = cycle.output / "installed" / (node + ".json")
                    publish_json(receipt, proof)
                    cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", receipt,
                             *cycle.departure_options)

                publication(cycle, request, node, "install", install, stage)
            commits = cycle.output / "commits"
            retain_control_certificate(cycle.state, cycle.state.parent / "retired-control")
            cycle.cp("commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", commits,
                     *cycle.departure_options)
            if label == "departure":
                receipts = [commits / (request["nodes"][slot]["nodeId"] + ".json")
                            for slot in ("node1", "node2")]
                expected = {file: file.read_bytes() for file in receipts}
                for file in receipts:
                    file.unlink()
                cycle.departure_options = revoke(request, cycle, "node2", people, authority["revocations"])
                assert all(file.read_bytes() == data for file, data in expected.items())
                first = digest((commits / "approval.json").read_bytes())
            else:
                assert target not in read(cycle.state / "leaf-rotation-batch.json")["stagedNodeIds"]
            flags = []
            for node, root in cycle.workers.items():
                bundle = cycle.bundle / "nodes" / node

                def finalize(*extra):
                    return checked_json(cycle.worker, "finalize", "--worker-root", root, "--bundle", bundle,
                                        "--commit-receipt", commits / (node + ".json"), *extra)

                publication(cycle, request, node, "finalize", finalize, lambda proof: proof)
                proof = checked_json(cycle.worker, "attest-finalized", "--worker-root", root, "--bundle", bundle)
                receipt = cycle.output / "settled" / (node + ".json")
                publish_json(receipt, proof)
                flags.extend(("--finalized-receipt", receipt))
            closed = cycle.cp("retire-leaf-rotation-batch", "--bundle", cycle.bundle,
                              *flags, *cycle.departure_options)
            assert closed["retainedLeases"] == [] and not closed["projectLimitReviewRequired"]
        else:
            cycle.settle(request)
        last = archive(cycle)
        proofs = read(last)["nodeFinalizations"]
        assert set(proofs) == set(cycle.workers)
        for node, proof in proofs.items():
            assert proof.encode() == (cycle.output / "settled" / (node + ".json")).read_bytes()
            assert json.loads(proof)["schemaVersion"] == "saintvision-node-finalized-attestation:4"
        previous, workers = cycle.bundle, cycle.workers
    if job:
        check_unknown(request, job)
    expected_count = len(request["nodes"]) - len(workers)
    assert expected_count == (2 if case in ("renewal-idle", "renewal-continuity") else 1)
    with psycopg.connect(request["database"]["dsn"]) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
        assert db.execute("""SELECT count(*) FROM inv.renewal_departures
            JOIN inv.renewal_departure_closures USING(tenant,epoch,authorization_id)
            WHERE tenant=%s AND epoch=%s""", (request["tenant"],request["epoch"])).fetchone() == (expected_count,)
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), {"case":case,"result":"PASS"})


if __name__ == "__main__":
    run(read(Path(os.environ["NODE_FIVE_FLEET_INPUT"])))
