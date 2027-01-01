"""Paste one release block as root, in a terminal that inherits nothing but the command path.
field.py NAME VALUES.json  ->  the block's own output and exit code (98: success without its closing line)."""
import json, sys
from terminal import Terminal, block
MARK = {"precheck": "INSPECTION_READY_CONFIRMED", "config-volumes": "01b-1 ⑤-2 새 설정 볼륨 준비 완료",
        "before-migration": "PRE_MIGRATION_LIST_CONFIRMED", "start": "CANDIDATE_UP_CONFIRMED"}
name, values = sys.argv[1], json.load(open(sys.argv[2], encoding="utf-8"))
t = Terminal(); rc, out = t.paste(block(name, values), limit=420)
if rc is not None: out = out.rpartition("[[rc=")[0]
lines = [l for l in out.splitlines() if l.strip()]; print("\n".join(lines), flush=True)
if rc == 0 and name in MARK and lines[-1] != MARK[name]: rc = 98
sys.exit(99 if rc is None else rc)
