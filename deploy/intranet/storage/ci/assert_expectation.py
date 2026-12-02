"""Decide a disposable PITR harness job from its evidence, not from exit codes.

The job passes only when the set of failed checks (harness verdict plus outer
teardown, the latter prefixed ``outer:``) is exactly the expected set. A normal
case expects the empty set; a control expects precisely the checks its injected
fault must trip, so a control that trips nothing, or trips something else, fails.

Usage: python assert_expectation.py <out-dir> <control> "<comma-separated expected failures>"
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def failed_checks(out: Path, control: str) -> tuple[set[str], list[str]]:
    problems: list[str] = []
    verdict_path = out / "verdict.json"
    outer_path = out / "outer-teardown.json"
    failed: set[str] = set()
    if not verdict_path.is_file():
        problems.append("verdict.json is missing (harness did not complete)")
    else:
        verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
        if verdict.get("control") != control:
            problems.append(f"verdict control {verdict.get('control')!r} != {control!r}")
        if not verdict.get("checks"):
            problems.append("verdict has no checks")
        failed |= {name for name, ok in verdict.get("checks", {}).items() if not ok}
    if not outer_path.is_file():
        problems.append("outer-teardown.json is missing")
    else:
        outer = json.loads(outer_path.read_text(encoding="utf-8"))
        if not outer.get("checks"):
            problems.append("outer teardown has no checks")
        failed |= {"outer:" + name for name, ok in outer.get("checks", {}).items() if not ok}
    return failed, problems


def main(argv: list[str]) -> int:
    out, control, expected_raw = Path(argv[1]), argv[2], argv[3]
    expected = {item.strip() for item in expected_raw.split(",") if item.strip()}
    failed, problems = failed_checks(out, control)
    result = {
        "control": control,
        "expectedFailed": sorted(expected),
        "observedFailed": sorted(failed),
        "problems": problems,
        "status": "MET" if not problems and failed == expected else "NOT_MET",
    }
    (out / "expectation.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "MET" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
