"""Stand-in. Answers with the nonce it was given, from the node that owns the fixed root."""
import json, sys
from pathlib import Path
a = sys.argv[1:]
root = Path(a[a.index("--worker-root") + 1])
if a[0] == "inspect-install":
    assert (Path(a[a.index("--bundle") + 1]) / "rotation.json").is_file()
else:
    assert a[0] == "inspect-source"
print(json.dumps({"nodeId": json.loads((root / "fixed-host.json").read_text())["node"], "nonce": a[a.index("--nonce") + 1], "nodeSignature": "1" * 128}))
