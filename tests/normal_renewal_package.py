"""Exercise the installed operator commands from a reproducible code-only bundle."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build_normal_renewal_pilot import RESULT
from package_normal_renewal import BASE_FILES, HELPERS, package


def test_packaged_operator_commands(tmp_path):
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    archive = tmp_path / "first.tar"
    duplicate = tmp_path / "second.tar"
    package(repo, archive)
    package(repo, duplicate)
    assert archive.read_bytes() == duplicate.read_bytes()
    installed = tmp_path / "installed"
    with tarfile.open(archive) as bundle:
        expected = set(BASE_FILES) | {"tools/" + name for name in HELPERS}
        expected |= {"deploy/lan/"+name for name in
                     ("node_fixed_host.py","node_fixed_backup.py","node_signed_layout.py","node_transition_approval.py")}
        assert set(bundle.getnames()) == expected | {"manifest.json"}
        bundle.extractall(installed, filter="data")
    manifest = json.loads((installed / "manifest.json").read_bytes())
    assert manifest["files"] == {
        name: hashlib.sha256((installed / name).read_bytes()).hexdigest()
        for name in expected
    }
    assert manifest["files"]["tools/lan_pilot.py"] == RESULT
    env = dict(os.environ, PYTHONPATH=str(ROOT / "services/control-plane/src"))
    for name, args, option in (
        ("lan_pilot", ["--state", "unused", "prepare-authorized-batch"], "--bridge-kind"),
        ("node_transition_closure", [], "--observations"),
        ("node_fleet_handover", [], "--until"),
        ("node_membership_claim", [], "--resume"),
    ):
        command = [sys.executable, str(installed / "tools" / (name + ".py")), *args, "--help"]
        result = subprocess.run(command, cwd=installed, env=env, check=True,
                                text=True, capture_output=True)
        assert option in result.stdout
