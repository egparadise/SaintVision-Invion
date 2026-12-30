"""Remove the b6d3c347 sequence re-reads one at a time; run the author's tests; report CAUGHT/SURVIVED."""
import json, pathlib, shutil, subprocess, sys, tempfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "tools/node_restore_guard.py").read_text()
M = [
    ("M33 handoff final sequence re-read", 'check_sequences(conn, body["state"]["tables"], key, "HANDOFF_CHANGED")', "pass"),
    ("M34 sample sequence re-read", 'check_sequences(conn, tables, key, "DURING_SCAN_CHANGE")', "pass"),
]
results = []
for label, old, new in M:
    n = SRC.count(old)
    if n != 1:
        results.append((label, f"PATTERN_COUNT_{n}")); print(label, f"PATTERN_COUNT_{n}", flush=True); continue
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "tools").mkdir(); (d / "tests").mkdir()
        (d / "tools/node_restore_guard.py").write_text(SRC.replace(old, new))
        shutil.copy(ROOT / "tests/pg_restore_guard.py", d / "tests/")
        r = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/pg_restore_guard.py"],
                           cwd=d, capture_output=True, text=True, timeout=900)
        verdict = "SURVIVED" if r.returncode == 0 else "CAUGHT"
        failing = [l for l in r.stdout.splitlines() if l.startswith("FAILED")][:3]
        results.append((label, verdict)); print(f"{label:40s} {verdict} {failing}", flush=True)
print(json.dumps(results))
