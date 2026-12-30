"""GitHub runner only. Read synthetic witness state on demand."""
import json, sys, time
from pathlib import Path
import engine

root=Path(sys.argv[1])
role=sys.argv[2]
cfg=json.loads((root/"config.json").read_text())
def fail_if(name):
    if (root/("fail-"+name)).exists():sys.exit(2)
fail_if(role)
tx=cfg["transaction"]
if role=="inventory":
    value=engine.inventory(cfg["archive"])
elif role=="target":
    d=json.loads((root/"target.json").read_text())
    facts=engine.inventory(d)["containers"]
    closed=all(f[0]=="exited" and f[1]=="0" and f[4]=="no" for f in facts.values())
    value=dict(machine="target",transaction=tx,phase="unattempted",journalHash="0"*64,closed=closed and not (root/"published").exists())
    if (root/"unopened-failed").exists():
        value.update(phase="failed-before-opening",journalHash="a"*64)
elif role=="candidate":
    state=json.loads((root/"ownership.json").read_text())
    value=dict(transaction=tx,cipher=state["cipher"],verified=True)
elif role=="login":
    facts=engine.inventory(cfg["source"])["containers"][cfg["active"]]
    value=dict(transaction=tx,login=facts[0]=="running")
elif role=="notify":
    (root/"owner-notified").touch()
    value={}
elif role=="launchers":
    value=dict(transaction=tx,fenced=True)
else:sys.exit(2)
print(json.dumps(value))

