"""Paste one block as root, in a terminal that inherits nothing.
field.py NAME JOB.json  ->  the block's own output and exit code
(98: success without its closing line, 97: command path changed or another python used, 99: no end)."""
import json, sys
from terminal import Terminal, block
MARK = {"precheck": "INSPECTION_READY_CONFIRMED", "config-volumes": "01b-1 ⑤-2 새 설정 볼륨 준비 완료",
        "before-migration": "PRE_MIGRATION_LIST_CONFIRMED", "start": "CANDIDATE_UP_CONFIRMED"}
name, job = sys.argv[1], json.load(open(sys.argv[2], encoding="utf-8"))
t = Terminal()
for first, values in job["before"]:
    rc, out = t.paste(block(first, values), limit=30)
    if "\n중단:" in out: print("\n".join(l for l in out.splitlines() if l.startswith("중단:")))
answer = job.get("answer")
rc, out = t.paste(block(name, job["values"]), limit=420, answer=(lambda n: answer.replace("N", n)) if answer else None)
if rc is not None: out = out.rpartition("[[rc=")[0]
lines = [l for l in out.splitlines() if l.strip()]; print("\n".join(lines), flush=True)
if rc == 0 and name in MARK and lines[-1] != MARK[name]: rc = 98
if rc is not None and not t.untouched(): print("command path changed, or another python was used"); rc = 97
sys.exit(99 if rc is None else rc)
