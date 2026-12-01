"""Distinguish HOLD precedence: accepted subject, then a different fingerprint for it. argv: tree [mutate]"""
import json, sys, tempfile
from pathlib import Path
root = Path(sys.argv[1]).resolve(); sys.path.insert(0, str(root))
src = (root / "tools/a1_ceremony_ledger.py").read_text(encoding="utf-8")
if len(sys.argv) > 2:
    old = ('("HOLD_FOREIGN_WRITER" if any(expected.get(s) != f for _, s, f in unresolved)\n                              else "HOLD_DUPLICATE_EVIDENCE" if all(s in observed for _, s, _ in unresolved)')
    new = ('("HOLD_DUPLICATE_EVIDENCE" if all(s in observed for _, s, _ in unresolved)\n                              else "HOLD_FOREIGN_WRITER" if any(expected.get(s) != f for _, s, f in unresolved)')
    assert src.count(old) == 1; src = src.replace(old, new)
import types
L = types.ModuleType("tools.a1_ceremony_ledger"); L.__file__ = str(root / "tools/a1_ceremony_ledger.py")
exec(compile(src, L.__file__, "exec"), L.__dict__)
from deploy.lan import a1_writer_fence as fence
from tools.check_fleet5_authority_replacement_r2 import CONTRACT_DIR, plan_digest
plan = json.loads((CONTRACT_DIR / "fixtures/positive/p02-a1-durable-resume-anchor-stage.json").read_bytes())
p = Path(tempfile.mkdtemp()) / "ledger"; fence.initialize(p); owner = None
for g in range(1, plan["writerFence"]["generation"] + 1):
    owner = fence.transfer(p, owner, plan_digest(plan), plan["writerFence"]["token"] if g == plan["writerFence"]["generation"] else str(g))
L.record(p, plan, "key", "", plan["newAuthority"]["caPublicKeySHA256"])
leaf = plan["checkpoint"]["readback"]["ceremonyLog"]["signed"][0]
L.record(p, plan, "leaf", leaf["subject"], leaf["leafSHA256"])
try:
    L.record(p, plan, "wrong", leaf["subject"], "e" * 64)
except ValueError:
    pass
r = L.inspect(p, plan)
print(json.dumps({"variant": "mutant" if len(sys.argv) > 2 else "original", "state": r["state"], "hold": r["hold"]}))
