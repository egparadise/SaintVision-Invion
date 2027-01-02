"""Stand-in. Answers with the nonce it was given, from the node that owns the fixed root."""
import json, sys
from pathlib import Path
assert sys.dont_write_bytecode, "started without -B: the real program would leave __pycache__ in the package"
a = sys.argv[1:]
root = Path(a[a.index("--worker-root") + 1])
at = lambda k: a[a.index(k) + 1]
SIGNER = root / "trial-node.key"
if SIGNER.exists():
    sys.path[:0] = ["/opt/saintvision/stub", "/opt/saintvision/repo/deploy/lan", "/opt/saintvision/repo/tools"]
    import trial_sign as t


def request(node, tenant, epoch, attempt, batch, action):
    import os, time
    f = {k: "a" * 64 for k in "nonce certificateDER_SHA256 peerPolicySHA256 floorSHA256 journalIdentitySHA256 servingProcessSHA256 servingExecutableSHA256 servingInstanceSHA256".split()}
    f.update(schemaVersion="saintvision-node-peer-policy-floor:3", tenantId=tenant, nodeId=node, recoveryEpoch=epoch, observedAt=int(time.time()),
             peerPolicyVersion=1, journalUID=0, servingPID=1, nodeSignature="1" * 128, plainServingProcess=True)
    return dict(attempt=attempt, tenant=tenant, node=node, epoch=epoch, batch=batch, publication=action, container="b" * 64, proposal="c" * 64,
                nonce=os.urandom(32).hex(), requestedAt=int(time.time()), floor=f)


if a[0] in ("install", "finalize"):
    import hashlib, time
    fixed = json.loads((root / "fixed-host.json").read_text())
    assert Path(at("--fleet-check" if a[0] == "install" else "--commit-receipt")).is_file()
    q = request(fixed["node"], fixed["tenant"], fixed["epoch"], at("--renewal-attempt"), hashlib.sha256(Path(at("--renewal-batch")).read_bytes()).hexdigest(), a[0])
    if SIGNER.exists() and "--bundle" in a:
        (root / "trial-now").write_text(at("--bundle"))
    box = Path(at("--stop-exchange"))
    part = box / "part"
    part.write_text(json.dumps(q, sort_keys=True, separators=(",", ":")))
    part.rename(box / (q["nonce"] + ".request.json"))
    end = time.time() + 18
    while not (box / (q["nonce"] + ".reply.json")).exists():
        assert time.time() < end
        time.sleep(0.05)
    print(json.dumps({"receipt": a[0]}) if not SIGNER.exists() or a[0] == "finalize" else t.receipt(Path(at("--bundle")), t.key(SIGNER)).decode())
    sys.exit()
if a[0] == "attest-finalized":
    print(t.attest(Path(at("--bundle")), t.key(SIGNER)).decode())
    sys.exit()
if a[0] == "observe-floor" and (root / "trial-now").exists():
    print(t.floor(Path((root / "trial-now").read_text()), at("--nonce"), t.key(SIGNER)).decode())
    sys.exit()
if a[0] == "inspect-install":
    assert (Path(a[a.index("--bundle") + 1]) / "rotation.json").is_file()
else:
    assert a[0] in ("inspect-source", "observe-floor")
print(json.dumps({"nodeId": json.loads((root / "fixed-host.json").read_text())["node"], "nonce": a[a.index("--nonce") + 1], "nodeSignature": "1" * 128}))
