"""Issuance-time fleet window, without access to credentials or a fleet."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
from node_founding_enroll import first_renewal_window, SLOTS
from node_fleet_preflight import budget
from worker_leaf_rotation import MAXIMUM_OVERLAP_SECONDS

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
LATE = NOW + timedelta(hours=72)


def test_common_open_and_strict_end():
    times = dict.fromkeys(SLOTS, LATE)
    times["node3"] = NOW + timedelta(hours=30)
    result = first_renewal_window(LATE, times, NOW, 3600)
    assert result == dict(
        opensAt=(NOW + timedelta(hours=24)).isoformat(),
        earliestExpiry=times["node3"].isoformat(),
        startBefore=(NOW + timedelta(hours=29)).isoformat(),
        usableSeconds=18000,
        secondsToExpiry=21600,
    )
    with pytest.raises(ValueError):
        first_renewal_window(LATE, times, NOW + timedelta(hours=29), 3600)
    times["node3"] = NOW + timedelta(hours=25)
    with pytest.raises(ValueError):
        first_renewal_window(LATE, times, NOW, 3600)


def test_early_control_opens_all_five():
    assert budget(5, 5, initial=True) == 870 and MAXIMUM_OVERLAP_SECONDS == 21600
    result = first_renewal_window(NOW + timedelta(hours=36), dict.fromkeys(SLOTS, LATE), NOW, 21600)
    assert result["opensAt"] == NOW.isoformat() and result["usableSeconds"] == 30 * 3600


@pytest.mark.parametrize("bad", [870, 21601, True, 871.0])
def test_invalid_overlap(bad):
    with pytest.raises(ValueError):
        first_renewal_window(LATE, dict.fromkeys(SLOTS, LATE), NOW, bad)


def test_exact_utc_cohort():
    with pytest.raises(ValueError):
        first_renewal_window(LATE, dict.fromkeys(SLOTS[:-1], LATE), NOW, 3600)
    with pytest.raises(ValueError):
        first_renewal_window(LATE, dict.fromkeys(SLOTS, LATE), NOW.replace(tzinfo=None), 3600)


def test_installed_authority_in_both_renewal_packages(tmp_path):
    import hashlib
    import json
    import os
    import subprocess
    import tarfile
    import package_normal_renewal as packaging

    archive = tmp_path / "normal.tar"
    packaging.package(ROOT, archive)
    with tarfile.open(archive) as tar:
        tar.extractall(tmp_path, filter="data")
    expected = Path(packaging.__file__).with_name("node_authority.py").read_bytes().replace(b"\r\n", b"\n")
    manifest = json.loads((tmp_path / "manifest.json").read_bytes())["files"]
    for directory in ("tools", "deploy/lan"):
        name = directory + "/node_authority.py"
        assert (tmp_path / name).read_bytes() == expected
        assert manifest[name] == hashlib.sha256(expected).hexdigest()
        subprocess.run(
            [sys.executable, "-I", "-c", """
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
import node_authority as authority
assert Path(authority.__file__).resolve() == (Path.cwd()/"node_authority.py").resolve()
assert callable(authority.require_two) and callable(authority.verify_document_use)
"""], cwd=tmp_path / directory, env={k:v for k,v in os.environ.items() if k != "PYTHONPATH"}, check=True)
