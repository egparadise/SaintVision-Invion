"""Local only: copy the operator blocks from the field sequence, character by character."""
import hashlib, json, pathlib, re, sys
source, output = map(pathlib.Path, sys.argv[1:])
data = source.read_bytes()
assert hashlib.sha256(data).hexdigest() == "3d6f7cc24a9cde6bf3bc3bb2ea9cc90ecaff3ed76270f3357802c4cb85d48df1"
lines = data.decode("utf-8").splitlines(keepends=True)
WANT = {"precheck": 448, "config-volumes": 488, "before-migration": 505, "start": 532, "inspect-candidate": 565,
        "inspect-returned": 875, "certificate": 1015, "isolate": 1946, "create-node": 2629, "stopped": 2677}
SETUP = {"T0": "filled() {", "T1": "export REPO='<후보 저장소 폴더>'", "T4": "export THIS_NODE=", "guard": "enroll_guard() {"}
found, start = [], None
for n, line in enumerate(lines, 1):
    if start is None and re.fullmatch(r"\s*```bash\n", line): start = n
    elif start is not None and re.fullmatch(r"\s*```\n", line):
        found.append((start, n, "".join(lines[start:n - 1]))); start = None
out = {}
for name, line in WANT.items():
    (begin, end, text), = [b for b in found if b[0] <= line <= b[1]]
    out[name] = dict(line=line, sha256=hashlib.sha256(text.encode()).hexdigest(), text=text)
for name, first in SETUP.items():
    (begin, end, text), = [b for b in found if b[2].startswith(first)]
    out[name] = dict(line=begin, sha256=hashlib.sha256(text.encode()).hexdigest(), text=text)
output.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
for name, block in out.items(): print(block["line"], name, block["sha256"][:12], block["text"].count("\n"))
