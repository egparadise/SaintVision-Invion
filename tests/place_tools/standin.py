"""The list as the site gets it, with synthetic contents. Only hashes change; names, places, modes and stages stay. The six field tools are the real ones."""
import hashlib
from pathlib import Path
HERE = Path(__file__).resolve().parent
sha = lambda raw: hashlib.sha256(raw).hexdigest()
REAL = (HERE / "sv-tools.list").read_bytes()
def kit(out):
    files, rows, outside = {}, [], {}
    for line in REAL.decode().splitlines():
        pcs, stage, mode, _, name, place = line.split(" ")
        if name == "-": raw = ("stands for " + place.rpartition("/")[2] + "\n").encode(); outside[pcs, place] = raw, int(mode, 8)
        elif name in files: raw = files[name]
        elif (HERE / name).is_file(): raw = (HERE / name).read_bytes()
        elif stage == "S":
            count, end = (7, "\n") if name.endswith("SHA256SUMS") else (19, "\r\n"); raw = b""
            for i in range(count):
                part = f"member-{i}.py"; body = f"# {name} {i}\n".encode(); files[name.rpartition("/")[0] + "/" + part] = body; raw += f"{sha(body)}  {part}{end}".encode()
        else: raw = f"# stands for {name}\n".encode() * 40
        if name != "-": files[name] = raw
        rows.append(" ".join((pcs, stage, mode, sha(raw), name, place)))
    text = ("\n".join(rows) + "\n").encode(); files["sv-tools.list"] = text
    for name, raw in files.items(): p = Path(out) / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(raw)
    return sha(text), rows, outside
