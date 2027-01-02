"""Build one PC's folder from the real files, found by their hash. A file of the list that no source has is an error."""
import hashlib, shutil, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent; sha = lambda raw: hashlib.sha256(raw).hexdigest()
def digest(p):
    with open(p, "rb") as f: return hashlib.file_digest(f, "sha256").hexdigest()
def pool(*tops): return {digest(p): p for t in tops for p in sorted(Path(t).rglob("*")) if p.is_file() and not p.is_symlink()}
OLD = "cold-backup-r7"   # its real contents hold site values and never leave the site: names and places stay, contents are synthetic
def assemble(pc, have, out):
    rows = [l.split("  ") for l in (HERE / f"lists/PC{pc}.sha256").read_text("utf-8").splitlines()]; real = lost = 0; old = []; out = Path(out); text = []
    for want, name in rows:
        at = out / name; at.parent.mkdir(parents=True, exist_ok=True)
        if name.startswith(f"kit/{OLD}/"): old.append(at.name); continue
        if name.startswith("guide/"): text.append(at); continue
        if pc == "3" and name == "kit/sv-tools.list": shutil.copyfile(have[want], at); continue
        if want not in have: print("MISSING", name); lost += 1; continue
        shutil.copyfile(have[want], at); assert digest(at) == want; real += 1
    assert not lost, lost
    for at in text:   # the texts are compared at the site's own PC; here only the blocks that are pasted are the real ones
        if at.name != "SHA256SUMS": at.write_bytes(b"stands for " + at.name.encode() + b"\n")
    g = out / "guide"; (g / "SHA256SUMS").write_bytes("".join(f"{digest(p)}  {p.name}\n" for p in sorted(g.iterdir()) if p.name != "SHA256SUMS").encode())
    pin = digest(out / "kit/sv-tools.list")
    if pc == "3":
        names = [n for n in old if n != "r7.sha256"]; assert len(names) == 19 and len(old) == 20, old; raw = b""
        for n in names: body = f"# stands for {n}\n".encode(); (out / f"kit/{OLD}" / n).write_bytes(body); raw += f"{sha(body)}  {n}\r\n".encode()
        (out / f"kit/{OLD}/r7.sha256").write_bytes(raw); at = out / "kit/sv-tools.list"; lines = at.read_text("utf-8").splitlines(); hit = [i for i, l in enumerate(lines) if l.split(" ")[4] == f"{OLD}/r7.sha256"]; assert len(hit) == 1
        part = lines[hit[0]].split(" "); part[3] = sha(raw); lines[hit[0]] = " ".join(part); at.write_bytes(("\n".join(lines) + "\n").encode()); pin = digest(at)
    print(f"ASSEMBLED PC{pc}", "real", real, "texts standing in", len(text), "old backup standing in", len(old), flush=True); return pin
