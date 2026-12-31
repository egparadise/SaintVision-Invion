"""This release refuses to register a replacement before it reads or writes anything."""
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDOVER = ROOT/"tools/node_fleet_handover.py"


def run(program, *args):
    import os
    path = os.pathsep.join(str(ROOT/p) for p in ("tools", "deploy/lan", "services/control-plane/src", "packages"))
    return subprocess.run([sys.executable, *map(str, program), *map(str, args)], capture_output=True, timeout=60,
                          env=dict(os.environ, PYTHONPATH=path, PYTHONUTF8="1"), text=True)


@pytest.mark.parametrize("args", [
    ("--generate-replacement-csr", "OUT", "--node-id", "nod_x", "--nonce", "0"*64),
    ("--generate-replacement-csr=OUT",),
    ("--possession", "OUT/p", "--state", "OUT/s", "--until", "enrolled"),
    ("--state", "OUT/s", "--possession=OUT/p", "--until", "handed-over", "--resume"),
    ("--possession", "OUT/p", "--help"),
])
def test_replacement_commands_stop_with_a_reason(tmp_path, args):
    out = tmp_path/"fresh"
    result = run([HANDOVER], *(a.replace("OUT", str(out)) for a in args))
    assert result.returncode == 1 and result.stdout == ""
    assert "Replacing a withdrawn device is not supported in this release" in result.stderr
    assert "Nothing was changed" in result.stderr and "Traceback" not in result.stderr
    assert not out.exists()


def test_ordinary_enrollment_still_reaches_its_own_checks(tmp_path):
    result = run([HANDOVER], "--until", "enrolled")
    assert result.returncode == 2 and "--membership" in result.stderr and "not supported" not in result.stderr


def test_rehearsal_reaches_the_steps_kept_for_the_next_release():
    result = run([ROOT/"tests/replacement_handover_rehearsal.py", HANDOVER], "--possession", "x")
    assert result.returncode == 2 and "--delivery" in result.stderr and "not supported" not in result.stderr
