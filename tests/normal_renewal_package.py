"""Exercise the installed operator commands from a reproducible code-only bundle."""
import hashlib
import json
import os
from pathlib import Path
import re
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
    # Import the same fixture as assignment-open in a fresh interpreter. Importing
    # the CPU helper too early used to cache the checkout's older worker module.
    assignment_probe = (
        "from pathlib import Path; import sys; "
        "from five_fleet_assignment import load_installed_pilot; "
        "pilot=load_installed_pilot(Path(sys.argv[1])); "
        "assert callable(pilot.worker_rotation.manifest_keys)"
    )
    operator = tmp_path/"operator"
    operator.mkdir()
    installed.rename(operator/"normal")
    installed = operator/"normal"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(str(ROOT / path) for path in
                                       ("tests", "tools", "services/control-plane/src", "deploy/lan"))
    subprocess.run([sys.executable, "-c", assignment_probe, str(operator)], env=env, check=True)
    subprocess.run([sys.executable, str(ROOT / "tests/renewal_predecessor_probe.py"), str(operator)],
                   env=env, check=True)
    manifest = json.loads((installed / "manifest.json").read_bytes())
    assert manifest["files"] == {
        name: hashlib.sha256((installed / name).read_bytes()).hexdigest()
        for name in expected
    }
    assert manifest["files"]["tools/lan_pilot.py"] == RESULT
    env = dict(os.environ, PYTHONPATH=str(ROOT / "services/control-plane/src"))
    for name, args, option in (
        ("lan_pilot", ["--state", "unused", "request-leaf-renewal"], "--requester"),
        ("lan_pilot", ["--state", "unused", "import-leaf-renewal"], "--response"),
        ("node_offline_renewal", ["confirm"], "--owner-key"),
        ("node_offline_renewal", ["sign"], "--ca-key"),
        ("lan_pilot", ["--state", "unused", "prepare-authorized-batch"], "--bridge-kind"),
        ("lan_pilot", ["--state", "unused", "authorize-renewal-departure"], "--previous-archive"),
        ("node_first_record_command", ["insert"], "--confirm"),
        ("node_transition_closure", [], "--observations"),
        ("node_fleet_handover", [], "--until"),
        ("node_membership_claim", [], "--resume"),
    ):
        command = [sys.executable, str(installed / "tools" / (name + ".py")), *args, "--help"]
        result = subprocess.run(command, cwd=installed, env=env, check=True,
                                text=True, capture_output=True)
        assert option in result.stdout
    for flag in ("--generate-replacement-csr", "--possession"):
        result = subprocess.run([sys.executable, str(installed / "tools/node_fleet_handover.py"), flag, "unused"],
                                cwd=installed, env=env, text=True, capture_output=True)
        assert result.returncode == 1 and "not supported in this release" in result.stderr
        assert "remaining nodes" in result.stderr and "next release" in result.stderr
    for name in ("node_replacement_key.py", "node_replacement_registration.py"):
        result = subprocess.run([sys.executable, "-I", str(installed / "tools" / name), "--help"],
                                cwd=installed, text=True, capture_output=True)
        assert result.returncode == 1 and not result.stdout and "Traceback" not in result.stderr
        assert "remaining nodes" in result.stderr and "next release" in result.stderr


# Every packaged program with its own entry point. A new one must be added here on purpose.
STARTS_WITH_HELP = {
    "deploy/lan/node_authority.py", "tools/node_authority.py",
    "tools/node_offline_renewal.py",
    "deploy/lan/node_contribution_enrollment.py", "deploy/lan/node_contribution_approval.py",
    "deploy/lan/provision_node_execution.py",
    "tools/lan_pilot.py", "tools/node_first_record_command.py", "tools/node_fleet_handover.py",
    "tools/node_fleet_preflight.py", "tools/node_membership_cancel.py", "tools/node_membership_claim.py",
    "tools/node_preserved_registration.py", "tools/node_transition_closure.py", "tools/node_withdrawal_command.py",
    "deploy/lan/node_created_start.py", "deploy/lan/node_first_release_cli.py", "deploy/lan/node_first_release_signing.py",
    "deploy/lan/node_fleet_preflight.py",
    "deploy/lan/node_host_boot.py", "deploy/lan/node_host_container.py", "deploy/lan/node_overlap_command.py",
    "deploy/lan/node_signed_layout.py", "deploy/lan/worker_leaf_rotation.py",
}
# These answer without help text. Each exact answer comes after all of the program's own imports.
STARTS_OTHERWISE = {
    "tools/install_renewal_departures.py": "KeyError: 'INV_PROVISION_DSN'",
    "tools/node_replacement_key.py": "not supported in this release",
    "tools/node_replacement_registration.py": "not supported in this release",
    "deploy/lan/node_contribution_receiver.py": "Contribution refused (ValueError).",
    "deploy/lan/node_overlap_receiver.py": "Worker recovery refused (ValueError).",
    "deploy/lan/worker_config.py": "Node configuration rejected: list index out of range",
}


def start(program, *args, cwd, **extra):
    env = {key: value for key, value in os.environ.items()
           if key not in ("PYTHONPATH", "INV_PROVISION_DSN")} | extra
    return subprocess.run([sys.executable, str(program), *map(str, args)], cwd=cwd, env=env, text=True,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


def test_every_packaged_command_starts_without_pythonpath(tmp_path):
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    package(repo, tmp_path / "package.tar")
    installed, elsewhere = tmp_path / "installed", tmp_path / "elsewhere"
    with tarfile.open(tmp_path / "package.tar") as bundle:
        bundle.extractall(installed, filter="data")
    elsewhere.mkdir()
    programs = {path.relative_to(installed).as_posix() for path in installed.rglob("*.py")
                if re.search(r"""^if __name__ *== *["']__main__["']""", path.read_text(encoding="utf-8"), re.M)}
    assert programs == STARTS_WITH_HELP | set(STARTS_OTHERWISE)
    failed = {}
    for name in sorted(programs):
        result = start(installed / name, "--help", cwd=elsewhere)
        wanted = STARTS_OTHERWISE.get(name)
        if ((result.returncode != 0 or "usage:" not in result.stdout) if wanted is None
                else (result.returncode == 0 or wanted not in result.stderr)):
            failed[name] = (result.returncode, result.stderr[-300:])
    assert not failed

    # The withdrawal command loads the rest after its own checks. Use only the installed copies,
    # even when the current folder and PYTHONPATH offer other files with the same names.
    program = installed / "tools/node_withdrawal_command.py"
    shared = ("node_departure_receipt", "node_withdrawal_membership", "node_transition_approval",
              "node_withdrawal_lineage", "node_device_withdrawal", "node_overlap_recovery")
    for name in shared:
        (elsewhere / (name + ".py")).write_text("raise RuntimeError('another copy was loaded')\n")
    result = start(program, "--help", cwd=elsewhere, PYTHONPATH=str(elsewhere))
    assert result.returncode == 0, result.stderr[-300:]
    probe = ("import importlib, runpy, sys; from pathlib import Path; program = Path(sys.argv[1]); "
             "runpy.run_path(str(program), run_name='installed_command'); "
             "wrong = [name for name in sys.argv[2:] if not Path(importlib.import_module(name).__file__)"
             ".resolve().is_relative_to(program.parents[1].resolve())]; assert not wrong, wrong")
    result = subprocess.run([sys.executable, "-c", probe, str(program), *shared], cwd=elsewhere, text=True,
                            env=dict(os.environ, PYTHONPATH=str(elsewhere)), capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr[-300:]
    # The documented call reaches the command's own checks instead of stopping in an import.
    paths = {name: tmp_path / name for name in ("state", "commits", "roster", "first-probe", "second-probe",
                                                "onsite-evidence", "output")}
    arguments = [item for name, path in paths.items() for item in ("--" + name, path)]
    result = start(program, "prepare", *arguments, "--node", "unused", "--requester", "unused",
                   "--isolated-at", "unused", cwd=elsewhere)
    assert result.returncode == 1 and not result.stdout and not paths["output"].exists()
    warning, refusal = result.stderr.splitlines()
    assert warning.startswith("WARNING: permanent withdrawal blocks the restricted founding renewal path. ")
    assert refusal.startswith("Device withdrawal refused") and "ModuleNotFoundError" not in result.stderr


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

def test_packaged_overlap_recovery_commands(tmp_path):
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    archive = tmp_path/"recovery.tar"
    package(repo,archive)
    with tarfile.open(archive) as bundle:
        bundle.extractall(tmp_path/"installed",filter="data")
    lan = tmp_path/"installed"/"deploy"/"lan"
    for action,option in (("install","--renewal-attempt"),("finalize","--stop-exchange"),("recover-final-publication","--recovery-signature"),
                          ("inspect-recovery-settlement","--attempt-id")):
        proc = subprocess.run([sys.executable,str(lan/"worker_leaf_rotation.py"),action,"--help"],
                              check=True,capture_output=True,text=True,cwd=lan)
        assert option in proc.stdout
    assert (lan/"node_overlap_worker.py").is_file() and (lan/"node_requester_identity.py").is_file()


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


def test_packaged_rotation_lock_survives_writer_death(tmp_path):
    """Kill a real holder, retaining the marker a legacy reader would observe."""
    repo = Path(os.getenv("TRANSITION_OPERATING_CHECKOUT", ROOT)).resolve()
    archive = tmp_path / "package.tar"
    package(repo, archive)
    installed = tmp_path / "installed"
    with tarfile.open(archive) as bundle:
        bundle.extractall(installed, filter="data")
    marker = tmp_path / "leaf-rotation.lock"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (
        installed/"tools", installed/"deploy/lan", ROOT/"services/control-plane/src"))))
    probe = """
import sys
from pathlib import Path
from lan_pilot import exclusive_file
try:
    with exclusive_file(Path(sys.argv[1])):
        print("acquired", flush=True)
        if sys.argv[2] == "hold":
            sys.stdin.readline()
except ValueError as error:
    if str(error) != "Another leaf rotation writer owns the state lock":
        raise
    sys.exit(3)
"""
    argv = [sys.executable, "-c", probe, str(marker)]
    def attempt():
        return subprocess.run([*argv, "once"], cwd=installed, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    owner = subprocess.Popen([*argv, "hold"], cwd=installed, env=env, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert owner.stdout.readline().strip() == "acquired"
        assert marker.exists() and attempt().returncode == 3
        owner.kill()
        owner.wait(timeout=10)
        assert marker.exists()
        recovered = attempt()
        assert recovered.returncode == 0 and recovered.stdout.strip() == b"acquired"
        assert not marker.exists()
        marker.touch()
        assert attempt().returncode == 3 and marker.is_file()
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=10)
        owner.stdin.close()
        owner.stdout.close()


def test_regular_restart_checks_adoption_before_consuming_stop(monkeypatch,tmp_path):
    from types import SimpleNamespace
    import pytest
    import node_fixed_runtime as fixed
    root=tmp_path
    (root/"first-fixed-finalized.json").write_text("{}")
    host=dict(container="a"*64,executable="b"*64)
    entry=dict(Args=["--serve","--limits","/config/limits.json"],running=True,restarting=False,status="running")
    monkeypatch.setattr(fixed,"inspect_target",lambda _: (host,entry))
    actions=[]
    monkeypatch.setattr(fixed,"_challenge",SimpleNamespace(before_stop=lambda cid:actions.append(("grant",cid))))
    def action(op,cid):
        actions.append((op,cid))
        raise RuntimeError("stop boundary")
    monkeypatch.setattr(fixed,"docker_action",action)
    report=dict(BinarySHA256=host["executable"],LimitsSHA256="c"*64,ConfigSHA256="d"*64,Items=[],Ready=True)
    import node_host_container as container
    # Model an installed unit even on test hosts without systemd.
    is_dir = Path.is_dir
    exists = os.path.lexists
    unit = Path("/etc/systemd/system") / container.UNIT
    monkeypatch.setattr(Path, "is_dir", lambda path: path == Path("/run/systemd/system") or is_dir(path))
    monkeypatch.setattr(os.path, "lexists", lambda path: path == unit or exists(path))
    (root/"boot-paused").touch()
    def inspect(argv,**opts):
        if argv[0] == "/usr/bin/systemctl":
            assert argv == ["/usr/bin/systemctl", "show", container.UNIT,
                            "-p", "LoadState", "-p", "ActiveState", "-p", "UnitFileState"]
            actions.append("status")
            return SimpleNamespace(returncode=code, stdout=(
                f"LoadState=loaded\nActiveState={state}\nUnitFileState=disabled\n"))
        assert argv[-3:]==["--adoption-check","--limits","/config/limits.json"]
        actions.append("adoption")
        return SimpleNamespace(returncode=0,stdout=json.dumps(report))
    monkeypatch.setattr(fixed.subprocess,"run",inspect)
    code, state = 0, "inactive"
    for decision in ("adopt","reject","unknown"):
        report["Items"]=[dict(Decision=decision,Reason="verified")]
        with pytest.raises(ValueError):
            fixed.restart(root)
        assert actions == ["adoption"]
        actions.clear()
    report["Items"]=[dict(Decision="complete",Reason="receipt_bound")]
    for code, state, reason in ((0, "active", "disable and stop"), (1, "inactive", "status unavailable")):
        with pytest.raises(ValueError, match=reason):
            fixed.restart(root)
        assert actions == ["adoption", "status"]
        actions.clear()
    code, state = 0, "inactive"
    with pytest.raises(RuntimeError,match="stop boundary"):
        fixed.restart(root)
    assert actions == ["adoption", "status", ("grant", host["container"]), ("stop", host["container"])]
