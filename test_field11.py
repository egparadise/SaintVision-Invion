"""Offline checks for documentation encoding, aggregate privacy, and missing guard alerts."""
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent

def module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value

def check_text(raw):
    text = raw.decode("utf-8-sig", errors="strict")
    if "\ufffd" in text or re.search(r"\?{2,}|\?\s+\?\s+\?", text):
        raise ValueError("Damaged documentation")

class Field(unittest.TestCase):
    def test_documentation(self):
        for file in ROOT.rglob("*.md"):
            with self.subTest(path=file.name):
                check_text(file.read_bytes())
        for bad in (b"???", b"\xff", "\ufffd".encode()):
            with self.assertRaises((ValueError, UnicodeDecodeError)):
                check_text(bad)

    def test_aggregate(self):
        path = ROOT / "field-supplement/compare_counts.py"
        compare = module("counts", path if path.exists() else ROOT / "compare_counts.py")
        lines = ["COUNT "+name+" 2 3 at fixture UTC" for name in ("app","master","extraA","extraB")]
        self.assertEqual(compare.restored(lines+["PLAINTEXT_REMOVAL_VERIFIED"],"app")["other"], [4,6])
        with self.assertRaises(ValueError):
            compare.restored(lines+[lines[-1],"PLAINTEXT_REMOVAL_VERIFIED"],"app")

    def test_missing_and_stale_guard(self):
        guard = module("pulse", ROOT / "guard-pulse.py")
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            cfg = dict(generation="trial", max_age_seconds=110, history=str(folder/"history"), notify=[sys.executable,"-c","pass"])
            for read in ("raise SystemExit(1)", "print('"+json.dumps(dict(generation="trial",utc="2000-01-01T00:00:00+00:00",writer="closed",guardFailed=False))+"')"):
                cfg["read_pulse"] = [sys.executable, "-c", read]
                self.assertEqual(guard.main(cfg), 2)
            self.assertEqual(len((folder/"history").read_text().splitlines()), 2)

if __name__ == "__main__":
    unittest.main()
