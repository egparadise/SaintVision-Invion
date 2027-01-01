"""The transition installer exactly as released with 0090, for databases and archives older than 0091.

It runs in its own process: its module names are those of the current installer.
"""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RELEASED = Path(__file__).resolve().parent / "transition_0090" / "tools"


def _run(code, dsn, *args):
    path = os.pathsep.join([str(RELEASED), str(ROOT / "tools"), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run([sys.executable, "-c", "import sys, psycopg\n"
                           "with psycopg.connect(sys.argv[1], autocommit=True) as c:\n    " + code, dsn, *args],
                          env={**os.environ, "PYTHONPATH": path}, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr[-2000:]


def install(dsn, operator):
    _run("import install_transition_guards as g; g.install(c, sys.argv[2])", dsn, operator)


def extension(dsn, *, remove=False):
    _run(f"import install_renewal_departures as e; e.install(c, remove={remove})", dsn)
