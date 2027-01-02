"""Stand-in for the controller's own record of an installed node."""
import json, sys
from pathlib import Path
assert sys.dont_write_bytecode, "started without -B: the real program would leave __pycache__ in the package"
a = sys.argv[1:]
at = lambda k: Path(a[a.index(k) + 1])
assert "stage-leaf-rotation-batch" in a
journal = at("--state") / "leaf-rotation-batch.json"
j, node = json.loads(journal.read_bytes()), json.loads(at("--node-receipt").read_bytes())["nodeId"]
assert j["phase"] in ("prepared", "staging", "staged") and node not in j["stagedNodeIds"]
j["stagedNodeIds"].append(node)
j["phase"] = "staging"
part = journal.with_suffix(".part")
part.write_text(json.dumps(j))
part.replace(journal)
print("STAGED")
