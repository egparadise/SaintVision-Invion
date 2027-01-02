"""Stand-in. Needs every proof of the batch."""
import hashlib, json, sys, time
from pathlib import Path
assert sys.dont_write_bytecode, "started without -B: the real program would leave __pycache__ in the package"
a = sys.argv[1:]
at = lambda k: Path(a[a.index(k) + 1])
raw = (at("--bundle") / "batch.json").read_bytes()
if "--node" in a:      # one permit for one node, good for 60 seconds
    sys.path[:0] = ["/opt/saintvision/stub", "/opt/saintvision/repo/deploy/lan", "/opt/saintvision/repo/tools"]
    import trial_sign as t
    assert at("--checked").is_file()
    print(t.permit(at("--bundle") / "nodes" / str(at("--node")), len(json.loads(raw)["nodes"]), t.key(at("--state") / "cp.key")).decode())
    sys.exit()
want = {r["nodeId"] + ".json" for r in json.loads(raw)["nodes"]}
assert {p.name for p in at("--proofs").iterdir()} == want and (at("--state") / "leaf-rotation-batch.json").is_file()
print(json.dumps({"body": {"kind": "fleet", "issued": time.time(), "batch": hashlib.sha256(raw).hexdigest()}, "signature": "2" * 128}))
