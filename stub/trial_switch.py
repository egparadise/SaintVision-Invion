"""Stand-in for NB-141: every node is staged, so the controller switches and signs one commit per node."""
import json, sys
from pathlib import Path
sys.path[:0] = ["/opt/saintvision/stub", "/opt/saintvision/repo/deploy/lan", "/opt/saintvision/repo/tools"]
import trial_sign as t
batch = sys.argv[1]
state = Path(Path("/etc/saintvision/node-transition-approval/layout-state").read_text().strip())
journal = state / "leaf-rotation-batch.json"
j = json.loads(journal.read_bytes())
nodes = [r["nodeId"] for r in json.loads((state / "bundle/batch.json").read_bytes())["nodes"]]
assert j["batchDigest"] == batch and sorted(j["stagedNodeIds"]) == sorted(nodes), "not staged"
out = Path("/etc/saintvision/renewal-relay") / batch / "commits"
out.mkdir(mode=0o700)
for n in nodes:
    (out / (n + ".json")).write_bytes(t.commit(state / "bundle/nodes" / n, t.key(state / "cp.key")))
j["phase"] = "switched"
journal.write_text(json.dumps(j))
print("SWITCHED", len(nodes))
