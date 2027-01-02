"""Paste one block into a real PowerShell 5.1 window. argv: block, copy folder, word for $do or -, [seal]. Prints the screen; exit code 0 if the block went well."""
import hashlib, re, sys
from pathlib import Path
from winwindow import Window
here = Path(__file__).resolve().parent; name, copy, do, *more = sys.argv[1:]
text = (here / "blocks" / (name + ".ps1")).read_text("utf-8-sig").replace("@TOOL@", hashlib.sha256((here / "Initialize-ObserverLink.ps1").read_bytes()).hexdigest())
holes = re.findall(r"= ('<[^']*>')", text); values = ([f"'{do}'"] if do != "-" else []) + [f"'{copy}'"]; assert len(holes) == len(values), holes


def answer(w, at):
    from win_stand import CLIENT, ISSUER, PROJECT, SECRET, seal
    w.until(r" [0-9a-f]{12}\s", 90, at); w.until(r"\(0/8\)", 30, at); rows = re.findall(r"(?m)^\s*([A-Za-z0-9+/]{64})\s*$", w.text(at)); assert len(rows) == 8, rows
    out = seal("".join(rows), dict(c=CLIENT, i=ISSUER, p=PROJECT, s=SECRET))[1]; w.send("\r".join(out[i:i + 64] for i in range(0, 512, 64)) + "\r")


w = Window(); good, seen = w.paste(text, list(zip(holes, values)), answer if more else None); w.close()
sys.stdout.reconfigure(encoding="utf-8"); print(seen); sys.exit(not good)
