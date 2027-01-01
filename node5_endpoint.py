"""Stand-in for the fifth node, which lives inside the signing host's own engine."""
import json, sys
from pathlib import Path
role, slot, batch, action, node = sys.argv[1:]
assert role == "worker" and slot == "node5"
ids = json.loads(Path("/root/fx/ids.json").read_text())
scope = json.loads((Path("/etc/saintvision/node-transition-approval/renewal-node5") / batch / action / "scope.json").read_text())
sys.path.insert(0, str(Path(__file__).parent / "stub"))
source = (Path(__file__).parent / "stub/worker_leaf_rotation.py").read_text()
space = {}
exec("import json, sys\n" + source[source.index("def request("):source.index('if a[0] in ("install"')], space)
print(json.dumps(space["request"](node, ids["tenant"], ids["epoch"], scope["attempt"], batch, action), sort_keys=True, separators=(",", ":")), flush=True)
assert json.loads(sys.stdin.read())["body"]["attempt"] == scope["attempt"]
print("completed", flush=True)
