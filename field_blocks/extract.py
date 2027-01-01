"""Local only: copy the operator blocks from the field sequence, character by character."""
import hashlib, json, pathlib, re, sys
source, output = map(pathlib.Path, sys.argv[1:])
data = source.read_bytes()
assert hashlib.sha256(data).hexdigest() == "d6e9c091d63fb77fe7069fd5a84df61790290686ebd53b1446757d889db43edc"
old = json.loads(output.read_text(encoding="utf-8"))
lines = data.decode("utf-8").splitlines(keepends=True)
# A name maps to the line the block opens on, or to its first words where the line was not announced.
WANT = {"precheck": 450, "config-volumes": 490, "before-migration": 507, "start": 535, "inspect-candidate": 569,
        "inspect-returned": 880, "rollback": 852, "data-start": 2559, "switch-define": 3755, "switch": 3833,
        "create-node": 2637, "find-node": 2687, "node-number": 2695, "stopped": "         bash -euo pipefail -c '\n           cid=",
        "T0": "filled() {", "T1": "export REPO='<후보 저장소 폴더>'", "T4": "export THIS_NODE=", "guard": "enroll_guard() {"}
found, start = [], None
for n, line in enumerate(lines, 1):
    if start is None and re.fullmatch(r"\s*```bash\n", line): start = n
    elif start is not None and re.fullmatch(r"\s*```\n", line):
        found.append((start, "".join(lines[start:n - 1]))); start = None
out = {}
for name, key in WANT.items():
    (begin, text), = [b for b in found if (b[0] == key if isinstance(key, int) else b[1].startswith(key))]
    out[name] = dict(line=begin, sha256=hashlib.sha256(text.encode()).hexdigest(), text=text)
if "isolate" in old:  # unchanged text: it only has to be in the new sequence once
    (begin, text), = [b for b in found if b[1] == old["isolate"]["text"]]
    out["isolate"] = dict(old["isolate"], line=begin)
output.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
for name, block in out.items():
    print(block["line"], name, block["sha256"][:12], "same" if name in old and old[name]["sha256"] == block["sha256"] else "changed" if name in old else "new")
