"""The collection check finds a file that does not import, wherever its lane keeps it."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/check_test_collection.py"
GOOD = "def test_one():\n    pass\n"


@pytest.mark.parametrize("name, body, verdict, where", [
    ("test_good.py", GOOD, "PASS", None),
    ("test_broken.py", "from json import no_such_name\n" + GOOD, "FAIL", "errors"),
    ("lane_broken.py", "from json import no_such_name\n" + GOOD, "FAIL", "errors"),
    ("test_empty.py", "", "FAIL", "filesWithoutTests"),
])
def test_every_file_must_import_and_hold_a_test(tmp_path, name, body, verdict, where):
    (tmp_path / "tests").mkdir()
    for path, text in {"test_first.py": GOOD, "lane_first.py": GOOD, "conftest.py": "def test_dsn():\n    pass\n", name: body}.items():
        (tmp_path / "tests" / path).write_text(text, encoding="utf-8")
    report = tmp_path / "out/report.json"
    done = subprocess.run([sys.executable, "-B", str(TOOL), "--sha", "a" * 40, "--report", str(report), "--root", str(tmp_path)],
                          capture_output=True, text=True, timeout=60, cwd=tmp_path)
    found = json.loads(report.read_text(encoding="utf-8"))
    assert (found["verdict"], done.returncode) == (verdict, 0 if verdict == "PASS" else 1), done.stdout
    assert [field for field in ("errors", "filesWithoutTests") if found[field]] == ([where] if where else [])
    if where:
        assert list(found[where]) == [f"tests/{name}"]
    assert "tests/lane_first.py" in found["laneOnlyFiles"] and "tests/conftest.py" not in found["laneOnlyFiles"]
    assert found["leftToCore"]
