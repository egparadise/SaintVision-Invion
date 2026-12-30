"""Run one hosted transition suite and require executed, passing test cases."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

import psycopg


def main(tests):
    dsn = os.environ["TRANSITION_FIXTURE_DSN"]
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "tests.xml"
        result = subprocess.run([sys.executable, "-m", "pytest", "--noconftest", "-q",
                                 "--junitxml", str(report), *tests])
        if not report.is_file():
            return result.returncode or 1
        cases = ElementTree.parse(report).findall(".//testcase")
        skipped = sum(case.find("skipped") is not None for case in cases)
        failed = sum(any(case.find(tag) is not None for tag in ("failure", "error")) for case in cases)
        passed = len(cases) - skipped - failed
        print(f"Executed {passed + failed}, passed {passed}, failed {failed}, skipped {skipped}", flush=True)
        return result.returncode or int(not cases or skipped > 0 or failed > 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
