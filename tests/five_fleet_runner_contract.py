"""Local command runner checks that need neither a Docker daemon nor a fleet database."""
import json
import sys

import pytest

from five_fleet_regular_cycle import checked_json, publish_json


def test_failed_command_cannot_publish_success(tmp_path):
    program = tmp_path / "failed.py"
    program.write_text("print('{\"status\": \"PASS\"}'); raise SystemExit(7)")
    with pytest.raises(RuntimeError, match="exited 7"):
        publish_json(tmp_path / "receipt", checked_json(program))
    assert not (tmp_path / "receipt").exists()


def test_receipt_replay_preserves_original_inode_and_bytes(tmp_path):
    receipt = tmp_path / "receipts" / "node.json"
    publish_json(receipt, {"stage": 1})
    inode = receipt.stat().st_ino
    publish_json(receipt, {"stage": 1})
    with pytest.raises(ValueError, match="existing stage receipt differs"):
        publish_json(receipt, {"stage": 2})
    assert receipt.stat().st_ino == inode
    assert json.loads(receipt.read_bytes()) == {"stage": 1}


def test_malformed_success_cannot_create_receipt(tmp_path):
    program = tmp_path / "malformed.py"
    program.write_text("print('[]')")
    with pytest.raises(ValueError, match="invalid result"):
        publish_json(tmp_path / "receipt", checked_json(program))
    assert not (tmp_path / "receipt").exists()

def test_three_switch_orders_exact_receipts_and_one_state(tmp_path, monkeypatch):
    from five_fleet_commands import FleetCommands
    cmds = FleetCommands(tmp_path, tmp_path / "normal", tmp_path / "transition.py")
    monkeypatch.setattr("five_fleet_commands.retain_control_certificate", lambda state, archive: None)
    events = []
    def call(program, action, *argv):
        assert program == cmds.adapter
        assert argv[:4] == ("--state", cmds.state, "--bundle", cmds.transition_bundle)
        events.append((action, argv[-1] if action == "stage" else None))
        return b""
    cmds.call = call
    def install(slot):
        events.append(("install", slot))
        return tmp_path / (slot + ".json")
    cmds.switch_three(tmp_path / "grant", install)
    assert events == [
        ("begin", None), ("prepare", None),
        ("install", "node2"), ("stage", tmp_path / "node2.json"),
        ("install", "node3"), ("stage", tmp_path / "node3.json"),
        ("install", "node4"), ("stage", tmp_path / "node4.json"),
        ("commit", None),
    ]


def test_second_node_failure_prevents_commit_and_next_install(tmp_path):
    from five_fleet_commands import FleetCommands
    cmds = FleetCommands(tmp_path, tmp_path / "normal", tmp_path / "transition.py")
    calls = []
    def call(program, action, *argv):
        calls.append(action)
        if action == "stage" and argv[-1] == "node3":
            raise RuntimeError("receipt rejected")
    cmds.call = call
    with pytest.raises(RuntimeError, match="receipt rejected"):
        cmds.switch_three(tmp_path / "grant", lambda slot: slot)
    assert calls == ["begin", "prepare", "stage", "stage"]

@pytest.mark.parametrize("denied", [False, True])
def test_cpu_hook_runs_only_after_successful_preflight(tmp_path, denied, monkeypatch):
    from five_fleet_cpu_boundary import run_after_preflight
    code = "raise ValueError('pending')" if denied else "return None"
    (tmp_path/"node_work_preflight.py").write_text("def before_regular_batch():\n    "+code+"\n")
    program = tmp_path/"lan_pilot.py"
    output = tmp_path/"ordered"
    program.write_text(
        "import sys\nfrom pathlib import Path\nfrom node_work_preflight import before_regular_batch\n"
        "before_regular_batch()\nwith Path(sys.argv[1]).open('a') as f: f.write('restart')\n")
    monkeypatch.delitem(sys.modules, "node_work_preflight",raising=False)
    monkeypatch.setattr(sys, "path",list(sys.path))
    monkeypatch.setattr(sys, "argv",list(sys.argv))
    if denied:
        with pytest.raises(ValueError,match="pending"):
            run_after_preflight(program,[str(output)],{},lambda _:output.write_text("start,"))
        assert not output.exists()
    else:
        run_after_preflight(program,[str(output)],{},lambda _:output.write_text("start,"))
        assert output.read_text()=="start,restart"
    sys.modules.pop("node_work_preflight",None)


def test_cpu_permit_binds_the_probe_and_only_fixture_allocations():
    from pathlib import Path
    from uuid import uuid4
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/control-plane/src"))
    from five_fleet_workload import verify_queued
    from inv.node_execution import seal_permit
    from inv.sessions import seal_session
    from datetime import datetime, timezone
    from cryptography.exceptions import InvalidSignature
    from lan_execution import permit
    key = Ed25519PrivateKey.generate()
    state=dict(nodeId="nod_"+"2"*26,tenantId=str(uuid4()),epoch=str(uuid4()))
    image="sha256:"+"a"*64
    claim, allocations = permit(state,image,"renewal-continuity")
    short = seal_permit(claim, allocations, key)
    _, envelope = seal_session(claim, allocations, key, now=datetime.now(timezone.utc))
    command = claim.claim["commandId"]
    workload = dict(command=["/probe","renewal-continuity"],imageDigest=image,timeoutSeconds=claim.launch["timeoutSeconds"])
    leases = [entry["lease"] for entry in allocations]
    verify_queued(key,envelope,command,workload,leases)
    with pytest.raises(InvalidSignature):
        verify_queued(key,short,command,workload,leases)
    with pytest.raises(ValueError, match="queued command"):
        verify_queued(key,envelope,command,dict(workload,imageDigest="sha256:"+"b"*64),leases)
    with pytest.raises(InvalidSignature):
        verify_queued(key,envelope,command,dict(workload,command=["/probe","short-restart"]),leases)
    with pytest.raises(ValueError, match="allocation"):
        verify_queued(key,envelope,command,workload,leases[:1])

@pytest.mark.parametrize(("failure", "expected"), [
    ("pending", 1), ("scope", 2), ("other", 2), ("none", 2),
])
def test_busy_exit_reserved_for_actual_work_check(tmp_path, failure, expected):
    import subprocess
    from pathlib import Path
    checks = tmp_path / "node_work_preflight.py"
    checks.write_text(
        "class PendingWorkError(ValueError): pass\n"
        "def before_regular_batch(mode):\n"
        "    if mode == 'pending': raise PendingWorkError()\n"
        "    if mode == 'scope': raise ValueError()\n")
    cmd = tmp_path / "program.py"
    cmd.write_text(
        "from node_work_preflight import before_regular_batch\n"
        "import sys\n"
        "try:\n"
        "    before_regular_batch(sys.argv[1])\n"
        "    if sys.argv[1] == 'other': raise RuntimeError()\n"
        "except Exception: raise SystemExit(1)\n")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("five_fleet_cpu_boundary.py")),
         "--expect-busy", str(cmd), failure], timeout=10)
    assert result.returncode == expected

@pytest.mark.parametrize("change", ["valid", "stage", "inspect", "duplicate", "profile"])
def test_actual_probe_identity_bound_to_both_inputs_and_node(change):
    from five_fleet_cpu import verify_profile
    image = "sha256:" + "3"*64
    actual = {"profileVersion": "lan-test-v1", "imageDigest": image, "executable": "/probe"}
    request = dict(actual)
    argv = ["--profile", "lan-test-v1", "--image", image, "--executable", "/probe"]
    if change == "stage":
        request["imageDigest"] = "sha256:" + "4"*64
    elif change == "inspect":
        image = "sha256:" + "5"*64
    elif change == "duplicate":
        argv.append("--image="+image)
    elif change == "profile":
        argv[1] = "synthetic-other"
    if change == "valid":
        verify_profile(request, {"execution": actual}, argv, image)
    else:
        with pytest.raises(ValueError):
            verify_profile(request, {"execution": actual}, argv, image)
