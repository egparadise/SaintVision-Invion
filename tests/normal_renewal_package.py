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
from package_normal_renewal import BASE_FILES, HELPERS, FIXED_HELPERS, FIXED_MODULES, package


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
        expected |= {"deploy/lan/"+name for name in FIXED_HELPERS}
        expected |= {"deploy/lan/fixed_"+name for name in FIXED_MODULES}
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
        ("node_first_record_command", ["insert"], "--confirm"),
        ("node_transition_closure", [], "--observations"),
        ("node_fleet_handover", [], "--until"),
        ("node_membership_claim", [], "--resume"),
    ):
        command = [sys.executable, str(installed / "tools" / (name + ".py")), *args, "--help"]
        result = subprocess.run(command, cwd=installed, env=env, check=True,
                                text=True, capture_output=True)
        assert option in result.stdout


def test_fixed_worker_package_interface(tmp_path):
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    archive = tmp_path/"worker.tar"
    package(repo,archive)
    with tarfile.open(archive) as bundle:
        bundle.extractall(tmp_path/"installed",filter="data")
    executable=tmp_path/"installed/deploy/lan/worker_leaf_rotation.py"
    for action in ("install","resume-publication","verify-settled","finalize","attest-finalized"):
        result=subprocess.run([sys.executable,str(executable),action,"--help"],capture_output=True,text=True)
        assert result.returncode==0 and "--worker-root" in result.stdout
        if action in ("resume-publication","finalize"):
            assert "--first-release-signature" in result.stdout

def test_packaged_first_release_authorities(tmp_path):
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    archive = tmp_path / "issuer.tar"
    package(repo, archive)
    installed = tmp_path / "installed"
    with tarfile.open(archive) as bundle:
        bundle.extractall(installed, filter="data")
    lan = installed / "deploy" / "lan"
    assert (lan / "node_first_release_lineage.py").is_file()
    cli = lan / "node_first_release_cli.py"
    pilot = installed / "tools" / "lan_pilot.py"
    assert hashlib.sha256(pilot.read_bytes()).hexdigest() == RESULT
    assert f'REVIEWED_PILOT = "{RESULT}"' in cli.read_text()
    for command, option in (("issue", "--batch-digest"), ("serve", "--commits")):
        result = subprocess.run([sys.executable, str(cli), command, "--help"], cwd=installed,
                                check=True, capture_output=True, text=True)
        assert option in result.stdout
