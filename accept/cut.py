"""Cut the blocks out of the documents, byte for byte. cut.py <89 document> <next-blocks folder>"""
import hashlib, re, sys
from pathlib import Path
doc, home, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(__file__).parent / "founding_blocks"
def cut(path, name):
    text = path.read_bytes().decode("utf-8").replace("\r\n", "\n"); part = re.split(rf"(?m)^### {name}(?= )", text); assert len(part) == 2, name
    m = re.search(r"(?ms)^```(bash|powershell)\n(.*?)^```$", part[1]); f = out / f"{name}.{'bash' if m[1] == 'bash' else 'ps1'}"; f.write_bytes(m[2].encode()); print(name, hashlib.sha256(m[2].encode()).hexdigest())
cut(home / "00-terminal.md", "NB-T0"); cut(home / "00-terminal.md", "NB-T1"); cut(home / "02-db.md", "NB-256")
for n in (400, 401, 402, 404, 405): cut(doc, f"NB-{n}")
cut(doc.with_name("90-pc1-restart.md"), "NB-406")
