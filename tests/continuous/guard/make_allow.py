"""The trial's own list: the noise of the real list, and only what this small trial needs."""
import json, sys
from pathlib import Path
doc = json.loads((Path(__file__).resolve().parents[1] / "rehearsal-allow.json").read_bytes())
e = lambda id, machine, kind, what, *change: dict(id=id, machine=machine, kind=kind, what=what, change=list(change), category="virtual-pc", reason="needed by the small trial of the guard")
doc["standins"], doc["services"] = [], []
doc["allow"] = [e("db", "pc3", "container", "trial-postgres", "made"), e("issuance", "pc3", "volume", "trial-issuance", "made")]
if sys.argv[2] != "mixed":
    doc["allow"] += [e("out2", "pc2", "value", "901:OUT", "made"), e("out3", "pc3", "value", "901:OUT", "made"), e("key", "pc2", "file", "/srv/trial-key", "made")]
Path(sys.argv[1]).write_text(json.dumps(doc))
