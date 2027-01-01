"""Disposable Linux SSH exercise only. Fake DB/fence + worker, real issue, floor and Challenge."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import pki_support
import renewal_relay as relay
from node_renewal_stop import Challenge, binding, canonical
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from cryptography import x509
if Path("/opt/saintvision/worker").is_dir():
    from peer_policy_phase import INSTANCE_DOMAIN, floor_canonical
else:
    from deploy.lan.peer_policy_phase import INSTANCE_DOMAIN, floor_canonical

BASE = Path("/etc/saintvision")
ROOT = BASE / "renewal-relay"
HOME = Path("/root/relay")
BATCH = hashlib.sha256(b"test-batch").hexdigest()
NODES = {slot: "nod_" + str(i) * 26 for i, slot in enumerate(relay.SLOTS, 1)}
TENANT, EPOCH = str(uuid4()), str(uuid4())


def worker(action, *args):
    flags = dict(zip(args[::2], args[1::2]))
    root = Path(flags["--worker-root"])
    plan = json.loads((root / "plan.json").read_bytes())
    key = load_pem_private_key((root / "node.pem").read_bytes(), None)

    def floor(nonce):
        values = dict.fromkeys(relay.DIGESTS, "d" * 64)
        values.update(nonce=nonce, certificateDER_SHA256=plan["fingerprint"], servingPID=8,
                      schemaVersion="saintvision-node-peer-policy-floor:3", tenantId=plan["tenant"],
                      nodeId=plan["node"], recoveryEpoch=plan["epoch"], observedAt=int(time.time()),
                      plainServingProcess=True, journalUID=0, peerPolicyVersion=1)
        values["nodeSignature"] = key.sign(INSTANCE_DOMAIN + floor_canonical(values)).hex()
        return values

    q = Challenge(binding(flags["--renewal-attempt"], plan["tenant"], plan["node"], plan["epoch"],
                          BATCH, action, "b" * 64, "c" * 64), floor)
    q.exchange(Path(flags["--stop-exchange"]), x509.load_pem_x509_certificate(
        (root / "control-cert.pem").read_bytes()).public_key())
    if (root / "interrupt").exists():
        raise RuntimeError("simulated loss after delivery")
    q.before_stop("b" * 64)
    (root / "stopped").touch(exist_ok=False)
    print("{}")


def setup(action):
    for slot, node in NODES.items():
        base = ROOT / BATCH / action / slot
        cp, host = base / "issue", base / "worker"
        ca = pki_support.authority()
        leaf = pki_support.issue(ca, f"spiffe://saintvision.ai/tenant/{TENANT}/node/{node}/epoch/{EPOCH}", server=True)
        signer = pki_support.issue(ca, "spiffe://example.invalid/control")
        scope = dict(attempt=str(uuid4()), batch=BATCH, publication=action)
        for path in (cp, host):
            path.mkdir(parents=True)
            (path / "scope.json").write_bytes(canonical(scope))
            (path / "control-cert.pem").write_bytes(signer.pem)
        (cp / "control-key.pem").write_bytes(signer.private)
        (cp / "node-cert.pem").write_bytes(leaf.pem)
        (cp / "proposal").write_bytes(b"{}")
        (cp / "dsn-file").write_text(str(base))
        (host / "node.pem").write_bytes(leaf.private)
        (host / "batch").write_bytes(b"test-batch")
        (host / "first-fixed-finalized.json").touch()
        plan = dict(tenant=TENANT, epoch=EPOCH, node=node, fingerprint=leaf.fingerprint)
        (cp / "plan.json").write_bytes(canonical(dict(plan, **{
            k: str(cp / (k + ".pem" if k.endswith(("cert", "key")) else k))
            for k in ("control-key", "control-cert", "node-cert", "proposal", "dsn-file", "ca")})))
        (host / "plan.json").write_bytes(canonical(dict(plan, worker=str(Path(__file__).resolve()), **{
            "worker-root": str(host), "renewal-batch": str(host / "batch"), "bundle": str(host),
            "fleet-check": str(host / "batch"), "commit-receipt": str(host / "batch")})))


def exercise():
    def pin(name):
        return "fixed " + (HOME / name).read_text().strip() + "\n"
    known = HOME / "known"
    cfg = dict(managerImage=Path("/tmp/relay-id").read_text().strip(), nodes=NODES, hosts={s: dict(host="127.0.0.1", user="root", alias="fixed",
               knownHosts=str(known), port=22444, identity=str(HOME / "client")) for s in relay.SLOTS[:-1]})
    (BASE / "relay.json").write_bytes(canonical(cfg))
    setup("install")
    setup("finalize")
    known.write_text(pin("client.pub"))
    cmds = relay.routes(cfg)
    args = ["node1", BATCH, "install", NODES["node1"]]
    bad = subprocess.run([*cmds["node3"], "begin", *args], capture_output=True)
    assert bad.returncode == 255 and b"Host key verification failed" in bad.stderr
    print("wrong pin refused", flush=True)
    known.write_text(pin("server.pub"))
    root = ROOT / BATCH / "install" / "node1" / "worker"
    all_nonces = set()
    for case in ("disconnect", "expired"):
        proc = subprocess.Popen([*cmds["node1"], "worker", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        raw = relay.line(proc.stdout, 10)
        q = json.loads(raw)
        all_nonces.add(q["nonce"])
        if case == "disconnect":
            proc.kill()
        else:
            signed = subprocess.run([*cmds["node3"], "issue", *args], input=raw,
                                    capture_output=True, check=True).stdout
            relay.response(signed, q)
            time.sleep(21)
            try:
                proc.stdin.write(signed)
                proc.stdin.close()
            except BrokenPipeError:
                pass
        assert proc.wait(timeout=10) != 0
        time.sleep(1)
        assert not (root / "stopped").exists() and not (root / "delivering").exists()
        print(case, "no stop", flush=True)
    assert len(all_nonces) == 2
    # A completed worker must not move the fleet past a pending CP fence.
    wait = root.parent / "wait"
    wait.touch()
    cmd = [sys.executable, relay.__file__, "install", BATCH]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        for _ in range(4):
            if b"waiting for PC3" in relay.line(proc.stdout, 20):
                break
        else:
            raise AssertionError("no wait")
        time.sleep(2)
        assert not (root.parent.parent / "node2/worker/stopped").exists()
        proc.kill()
    receipt = (root / "delivering").read_bytes()
    relay.transfer(cmds, "node1", NODES["node1"], BATCH, "install")
    assert (root / "delivering").read_bytes() == receipt
    wait.unlink()
    print("verified gate held; lost acknowledgement did not repeat completed work", flush=True)
    for action in ("install", "finalize"):
        for _ in range(2):
            subprocess.run([sys.executable, relay.__file__, action, BATCH], check=True)
        for slot in relay.SLOTS:
            base = ROOT / BATCH / action / slot / "worker"
            assert (base / "stopped").exists() and (base / "completed").exists()
            for file in base.glob("*/*.*json"):
                assert b"PRIVATE KEY" not in file.read_bytes()
    assert len(list(root.glob("*/*.request.json"))) == 3
    # Simulate an interrupted publication in a separate disposable attempt.
    damaged = ROOT / BATCH / "finalize/node5/worker"
    archive = damaged.parent / "previous"
    damaged.rename(archive)
    import shutil
    damaged.mkdir()
    for name in ("plan.json", "scope.json", "node.pem", "control-cert.pem", "batch", "first-fixed-finalized.json"):
        shutil.copy(archive / name, damaged / name)
    (damaged / "interrupt").touch()
    for _ in range(2):
        try:
            relay.transfer(cmds, "node5", NODES["node5"], BATCH, "finalize")
        except ValueError:
            pass
        else:
            raise AssertionError("unconfirmed publication accepted")
    assert (damaged / "delivering").exists() and not (damaged / "completed").exists()
    assert len(list(damaged.glob("*/*.request.json"))) == 1
    print("interrupted delivery preserved; second publication refused")
    print("fresh resumption, five slots, both actions, no duplicate publication")


if __name__ == "__main__":
    assert os.getuid() == 0 and HOME.is_dir()
    os.umask(0o077)
    if len(sys.argv) > 1:
        worker(*sys.argv[1:])
    else:
        exercise()
