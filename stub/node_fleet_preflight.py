"""Stand-in. Needs every proof of the batch."""
import hashlib, json, sys, time
from pathlib import Path
a = sys.argv[1:]
at = lambda k: Path(a[a.index(k) + 1])
raw = (at("--bundle") / "batch.json").read_bytes()
want = {r["nodeId"] + ".json" for r in json.loads(raw)["nodes"]}
assert {p.name for p in at("--proofs").iterdir()} == want and (at("--state") / "leaf-rotation-batch.json").is_file()
print(json.dumps({"body": {"kind": "fleet", "issued": time.time(), "batch": hashlib.sha256(raw).hexdigest()}, "signature": "2" * 128}))
