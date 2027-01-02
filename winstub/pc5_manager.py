"""Stand-in for the fifth node only. Same command lines and the same inbox rule as the product's manager, without its engine."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.append(str(Path(__file__).resolve().parents[1] / "deploy/lan"))
BASE = "/var/lib/docker/volumes/sv-pc5-fixed/_data"
HOME = Path.home() / "SaintVisionIssuance"


def manager(cfg, **_):
    return [sys.executable, "-B", __file__, "--manager"]


def ids():
    return json.loads((HOME / "relay.json").read_bytes())["nodes"]["node5"]


def main(a):
    if a[0] == "renew":
        step, batch = a[1:3]
        folder = HOME / "renewal-node5" / batch / step
        names = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
        if step == "inspect-install":
            assert {"batch.json", "rotation.json", "node-cert.pem"} <= names and a[3] == "--nonce"
            (folder.parent / "results").mkdir(exist_ok=True)
            (folder.parent / "results" / f"inspect-install-{a[4]}.json").write_text(json.dumps(dict(nodeId=ids(), nonce=a[4], nodeSignature="3" * 128)))
            return
        done = folder.parent / "results" / (step.removeprefix("export-").replace("attest-finalized", "finalize") + ".completed") if step.startswith(("export-", "attest-")) else None
        if done:
            if not done.exists():
                sys.exit("not completed")
            import trial_sign as t
            bundle, signer = folder.parent / "inspect-install", t.key(HOME / "trial-node.key")
            target = done.parent / (step.removeprefix("export-") + ".json")
            if step == "attest-finalized":      # a new signature every time, and like the real one a different result is never overwritten
                assert not target.exists(), "different result already exists"
                target.write_bytes(t.attest(bundle, signer))
            elif not target.exists():      # the real one gives the receipt that was kept when the work ended
                target.write_bytes(t.receipt(bundle, signer))
            return
        assert names == {"scope.json", "fleet-check.json" if step == "install" else "commit-receipt.json"}, "wrong inbox"
        (folder.parent / "results").mkdir(exist_ok=True)
        (folder.parent / "results" / (step + ".ready")).write_text(hashlib.sha256((folder / "scope.json").read_bytes()).hexdigest())
        print("PC5 ready for renewal relay")
        return
    if a[:2] == ["worker", "observe-floor"]:
        assert a[2:5] == ["--worker-root", BASE + "/worker", "--nonce"]
        placed = sorted((HOME / "renewal-node5").glob("*/results/install.completed"), key=lambda p: p.stat().st_mtime)
        if placed:
            import trial_sign as t
            print(t.floor(placed[-1].parents[1] / "inspect-install", a[5], t.key(HOME / "trial-node.key")).decode())
            return
        print(json.dumps(dict(nodeId=ids(), nonce=a[5], nodeSignature="3" * 128)))
        return
    assert a[0] == "--manager"
    if a[1] == "/opt/saintvision/worker":
        assert a[2:5] == ["inspect-source", "--worker-root", BASE + "/worker"] and a[5] == "--nonce"
        print(json.dumps(dict(nodeId=ids(), nonce=a[6], nodeSignature="3" * 128)))
        return
    assert a[1:4] == ["/opt/saintvision/renewal-endpoint", "worker", "node5"]
    batch, action, node = a[4:]
    top = HOME / "renewal-node5" / batch
    assert node == ids() and (top / "results" / (action + ".ready")).exists()
    attempt = json.loads((top / action / "scope.json").read_bytes())["attempt"]
    x = json.loads((HOME / "trial-scope.json").read_bytes())
    f = {k: "a" * 64 for k in "nonce certificateDER_SHA256 peerPolicySHA256 floorSHA256 journalIdentitySHA256 servingProcessSHA256 servingExecutableSHA256 servingInstanceSHA256".split()}
    f.update(schemaVersion="saintvision-node-peer-policy-floor:3", tenantId=x["tenant"], nodeId=node, recoveryEpoch=x["epoch"], observedAt=int(time.time()),
             peerPolicyVersion=1, journalUID=0, servingPID=1, nodeSignature="1" * 128, plainServingProcess=True)
    q = dict(attempt=attempt, tenant=x["tenant"], node=node, epoch=x["epoch"], batch=batch, publication=action, container="b" * 64, proposal="c" * 64,
             nonce=os.urandom(32).hex(), requestedAt=int(time.time()), floor=f)
    sys.stdout.buffer.write(json.dumps(q, sort_keys=True, separators=(",", ":")).encode() + b"\n")
    sys.stdout.buffer.flush()
    assert json.loads(sys.stdin.buffer.read())["body"]["attempt"] == attempt
    (top / "results" / (action + ".completed")).write_text(attempt)
    sys.stdout.buffer.write(b"completed\n")
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
