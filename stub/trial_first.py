"""What the product leaves on each host during the first renewal. Root only, throwaway keys.

receipt SLOT BATCH   NB-139: the node's own installation receipt      commits BATCH   NB-141: node3 signs one commit per node
permit NODE BATCH SECONDS   NB-142a: one permit on node4               done SLOT BATCH NODE   NB-142c: needs the files that were carried
"""
from datetime import datetime, timedelta, timezone
import json, os, sys
from pathlib import Path
from uuid import uuid4
sys.path[:0] = ["/opt/saintvision/stub", "/opt/saintvision/repo/deploy/lan", "/opt/saintvision/repo/tools"]
import trial_sign as t
os.umask(0o077)
ETC, what, a = Path("/etc/saintvision"), sys.argv[1], sys.argv[2:]
if what == "receipt":
    slot, batch = a
    home = ETC / "s14" / batch / slot / "install"
    plan = json.loads((home / "plan.json").read_bytes())
    (home / "installed.json").write_bytes(t.receipt(Path(plan["bundle"]) / "nodes" / plan["node"], t.key(f"/srv/saintvision-node/{slot}/worker/trial-node.key")))
elif what == "commits":
    batch, = a
    state = Path((ETC / "node-transition-approval/layout-state").read_text().strip())
    out = ETC / "s14-files" / batch / "commits"
    out.mkdir()
    for row in json.loads((state / "bundle/batch.json").read_bytes())["nodes"]:
        part = out / "part"
        part.write_bytes(t.commit(state / "bundle/nodes" / row["nodeId"], t.key(state / "cp.key")))
        part.rename(out / (row["nodeId"] + ".json"))
elif what == "permit":
    node, batch, seconds = a
    nonce = str(uuid4())
    home = ETC / "s14-files" / batch / "permits" / nonce
    home.mkdir(parents=True)
    (home / "permit.json").write_bytes(t.canonical(dict(node=node, batch=batch, nonce=nonce, expires=(datetime.now(timezone.utc) + timedelta(seconds=int(seconds))).isoformat())))
    (home / "permit.sig").write_bytes(os.urandom(64))
    print(nonce)
elif what == "done":
    slot, batch, node = a
    home = ETC / "s14-files" / batch / "finalize"
    assert sorted(p.name for p in home.iterdir()) == ["commit-receipt.json", "permit.json", "permit.sig"]
    assert json.loads((home / "commit-receipt.json").read_bytes())["nodeId"] == node == json.loads((home / "permit.json").read_bytes())["node"]
    Path(f"/srv/saintvision-node/{slot}/worker/first-fixed-finalized.json").write_text("{}")
print("DONE", what)
