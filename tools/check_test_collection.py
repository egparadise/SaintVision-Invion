"""Import every test file once, before the long release runs start.

    python tools/check_test_collection.py --sha <40 hex> --report <file>

A suite that ignores a file never notices that the file no longer imports. This collects the
whole ``tests`` tree and the test files that only special lanes run, without running a test.
Backend leaves the files listed by ``tools/node_dependent_tests.py`` to Core; they are named in
the report so ``tools/collect_release_verdict.py`` can require each of them in Core's JUnit files.

Exit 0: every file imports and holds a test. Exit 1: one does not.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from node_dependent_tests import dependents  # noqa: E402

# Read while these lane files are imported. Nothing connects during a collection.
IMPORT_ONLY = {name: "postgresql://collection-only.invalid/none"
               for name in ("TRANSITION_FIXTURE_DSN", "REBIND_FIXTURE_PRIMARY", "REBIND_FIXTURE_SECONDARY")}


class Collected:
    def __init__(self) -> None:
        self.count: dict[str, int] = {}
        self.errors: dict[str, str] = {}

    def pytest_collectreport(self, report) -> None:
        if report.failed:
            lines = [line for line in str(report.longrepr).splitlines() if line.startswith("E ")]
            self.errors[report.nodeid] = (lines or ["not collected"])[-1].removeprefix("E").strip()[:200]

    def pytest_itemcollected(self, item) -> None:
        path = item.nodeid.split("::")[0]
        self.count[path] = self.count.get(path, 0) + 1


def lane_files(root: Path) -> list[str]:
    """Files with pytest tests whose name keeps them out of a normal collection."""
    return sorted(path.relative_to(root).as_posix() for path in (root / "tests").rglob("*.py")
                  if not path.name.startswith(("test_", "conftest")) and re.search(r"^(async )?def test_", path.read_text(encoding="utf-8-sig"), re.M))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(args.root))  # as "python -m pytest" gives every lane
    for name, value in IMPORT_ONLY.items():
        os.environ.setdefault(name, value)
    lanes, seen = lane_files(args.root), Collected()
    # -m "" keeps the files whose tests are deselected by default.
    options = ["--collect-only", "-qq", "-p", "no:cacheprovider", "-m", "", "--rootdir", str(args.root)]
    # Two calls: pytest drops a file named beside the folder that contains it.
    pytest.main([*options, str(args.root / "tests")], plugins=[seen])
    if lanes:
        pytest.main([*options, *(str(args.root / path) for path in lanes)], plugins=[seen])
    files = sorted(path.relative_to(args.root).as_posix() for path in (args.root / "tests").rglob("test_*.py"))
    empty = [path for path in [*files, *lanes] if not seen.count.get(path) and path not in seen.errors]
    report = {"schemaVersion": "1.0.0", "sourceHeadSha": args.sha, "verdict": "FAIL" if seen.errors or empty or not files else "PASS",
              "files": len(files), "laneOnlyFiles": lanes, "tests": sum(seen.count.values()), "errors": seen.errors,
              "filesWithoutTests": empty, "leftToCore": dependents()}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for path, reason in seen.errors.items():
        print(f"{path}: {reason}")
    for path in empty:
        print(f"{path}: holds no test")
    print(f"{report['verdict']}: {len(files)} files, {len(lanes)} lane-only files, {report['tests']} tests, {len(seen.errors)} errors")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
