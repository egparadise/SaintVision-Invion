"""Run one hosted transition suite and require executed, passing test cases."""
import os
from pathlib import Path
import subprocess
import sys
from first_record_wal_diagnostics import WAL_LINE
import tempfile
from xml.etree import ElementTree

import psycopg


def main(tests):
    dsn = os.environ["TRANSITION_FIXTURE_DSN"]
    with psycopg.connect(dsn, connect_timeout=5) as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "tests.xml"
        admission_log = Path(folder) / "admission.log"
        result = subprocess.run([sys.executable, "-m", "pytest", "--noconftest", "-q", "-rfEp",
                                 "--junitxml", str(report), *tests],
                                env=dict(os.environ, TRANSITION_ADMISSION_LOG=str(admission_log)))
        if admission_log.exists():
            import re
            for line in admission_log.read_text(encoding="ascii").splitlines():
                if (not WAL_LINE.fullmatch(line)
                        and not re.fullmatch(r"restore seal attempt=[123] accepted discarded=[012]", line)
                        and not re.fullmatch(r"restore seal attempt=[123] refused=INTERVENING_WAL seconds=[0-9]+\.[0-9]{2}", line)
                        and not re.fullmatch(r"first-record attempt=[123] outcome=(RECORDED|REFUSED_(baseline|seal|insert)_[A-Za-z_]+) seconds=[0-9]+\.[0-9]{2}", line)):
                    raise ValueError("unexpected admission diagnostic")
                print(line, flush=True)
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
