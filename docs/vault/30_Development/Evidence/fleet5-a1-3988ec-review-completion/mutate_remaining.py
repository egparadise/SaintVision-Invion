"""Apply one mutant at a time to a disposable 3988ecd7 worktree and confirm the inspection probes reject it."""
import json, subprocess, sys
from pathlib import Path
S, ROOT, LEGACY, OUT = map(Path, sys.argv[1:5])
TARGET = ROOT / "tools/a1_ceremony_ledger.py"
ORIG = TARGET.read_bytes()
MUTANTS = {
    "reconcile-without-accepted-event": ("reconciled = early.intersection(events, conflicts)",
                                         "reconciled = early.intersection(conflicts)"),
    "zero-contradiction-ignored": ('if result["zeroObservations"] and (events or conflicts):',
                                   'if False:'),
    "duplicate-before-foreign": ('("HOLD_FOREIGN_WRITER" if any(expected.get(s) != f for _, s, f in unresolved)\n                              else "HOLD_DUPLICATE_EVIDENCE" if all(s in observed for _, s, _ in unresolved)',
                                 '("HOLD_DUPLICATE_EVIDENCE" if all(s in observed for _, s, _ in unresolved)\n                              else "HOLD_FOREIGN_WRITER" if any(expected.get(s) != f for _, s, f in unresolved)'),
    "fence-change-not-typed": ('raise _FenceChanged("Writer fence changed")', 'raise ValueError("Writer fence changed")'),
    "early-provenance-dropped": ("if subject and expected.get(subject) == fingerprint and not ca_present and not previous:",
                                 "if False:"),
    "zero-written-without-fence": ("with _transaction(path, plan, True) as (db, binding):\n        _prepare(db)\n        db.execute(\"\"\"CREATE TABLE IF NOT EXISTS ceremony_zero",
                                   "with _transaction(path, plan, True) as (db, binding):\n        _prepare(db)\n        db.execute(\"\"\"CREATE TABLE IF NOT EXISTS ceremony_zero"),
}
MUTANTS.pop("zero-written-without-fence")
for _done in ("reconcile-without-accepted-event", "zero-contradiction-ignored"):
    MUTANTS.pop(_done)  # already run and killed in 1f458b46
rows = []
try:
    for name, (old, new) in MUTANTS.items():
        text = ORIG.decode()
        assert text.count(old) == 1, name
        TARGET.write_bytes(text.replace(old, new).encode())
        out = S / f"mutant-{name}.json"
        subprocess.run([sys.executable, str(S / "probe_ceremony_inspect.py"), str(ROOT), str(LEGACY), str(out)],
                       capture_output=True)
        d = json.loads(out.read_text(encoding="utf-8"))
        failed = [r["probe"] for r in d["results"] if not r["ok"]]
        rows.append({"mutant": name, "passed": d["passed"], "total": d["total"], "killedBy": failed})
        print(name, d["passed"], d["total"], len(failed))
finally:
    TARGET.write_bytes(ORIG)
OUT.write_text(json.dumps({"candidate": "3988ecd7d06807d2d7abb7304005704008ee54f6", "mutants": rows,
                           "killed": sum(bool(r["killedBy"]) for r in rows), "total": len(rows)}, indent=2) + "\n")
