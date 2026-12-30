from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import node_five_fleet_harness as harness


def stage_value(stage: harness.Stage, generation: int = 1) -> dict:
    nodes = {}
    for index, slot in enumerate(harness.SLOTS):
        active = slot in stage.active
        nodes[slot] = {
            "active": active,
            "certificateSha256": f"{index + 1:064x}" if active else None,
            "generation": generation if active else None,
            "channelVersion": generation if active else None,
        }
    return {"schemaVersion": harness.SCHEMA_OUTPUT, "stage": stage.name, "status": "PASS", "nodes": nodes}


def make_harness(tmp_path: Path) -> harness.Harness:
    args = SimpleNamespace(
        root=tmp_path,
        work=tmp_path / "work",
        output=tmp_path / "result.json",
        old_node_binary=tmp_path / "old",
        node_binary=tmp_path / "new",
        commands=None,
        socket_gids=None,
    )
    return harness.Harness(args)


def test_stage_order_is_the_required_eight_steps() -> None:
    assert [stage.name for stage in harness.STAGES] == [
        "three-transition", "three-renew", "add-pc1", "four-renew",
        "add-pc5", "five-renew", "five-rerenew", "reject-old-certificates",
    ]
    assert harness.COMMAND_KEYS[-2:] == ("cpu-start", "cpu-verify")


def test_default_commands_are_unimplemented_and_fail_closed() -> None:
    with pytest.raises(harness.HarnessError, match="UNIMPLEMENTED command: three-transition"):
        harness.validate_commands({})


def test_default_cli_returns_failure_without_creating_the_fleet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(harness.Harness, "require_docker", lambda self: None)
    monkeypatch.setattr(
        harness.Harness, "setup", lambda self: pytest.fail("setup must not run with unimplemented commands")
    )
    output = tmp_path / "default-result.json"
    assert harness.main([
        "--work", str(tmp_path / "unused-work"), "--output", str(output),
        "--old-node-binary", str(tmp_path / "old"), "--node-binary", str(tmp_path / "new"),
    ]) == 1
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "FAIL" and result["executedStages"] == 0
    assert "UNIMPLEMENTED command: three-transition" in result["error"]
    assert json.loads(capsys.readouterr().out)["status"] == "FAIL"


def test_all_external_commands_can_be_supplied_without_shell() -> None:
    commands = {key: ["python", "stage.py", "{input}", "{output}"] for key in harness.COMMAND_KEYS}
    harness.validate_commands(commands)
    argv = harness.render_argv(
        ["stage.py", "{input}", "{output}", "literal;not-a-shell"],
        {"input": "in.json", "output": "out.json", "workspace": "work", "python": "python",
         "oldBinary": "old", "nodeBinary": "new"},
    )
    assert argv == ["stage.py", "in.json", "out.json", "literal;not-a-shell"]


def test_stage_output_rejects_a_skipped_addition() -> None:
    stage = harness.STAGES[2]
    value = stage_value(stage)
    value["nodes"]["node1"] = {"active": False, "certificateSha256": None, "generation": None, "channelVersion": None}
    with pytest.raises(harness.HarnessError, match="active node set differs"):
        harness.validate_stage_document(value, stage)


def test_stage_output_requires_every_device_and_real_types() -> None:
    stage = harness.STAGES[0]
    value = stage_value(stage)
    del value["nodes"]["node5"]
    with pytest.raises(harness.HarnessError, match="all five"):
        harness.validate_stage_document(value, stage)
    value = stage_value(stage)
    value["nodes"]["node2"]["generation"] = True
    with pytest.raises(harness.HarnessError, match="generation"):
        harness.validate_stage_document(value, stage)


def test_stage_output_rejects_credentials_on_an_inactive_device() -> None:
    stage = harness.STAGES[0]
    value = stage_value(stage)
    value["nodes"]["node1"].update(active=False, certificateSha256="a" * 64, generation=1, channelVersion=1)
    with pytest.raises(harness.HarnessError):
        harness.validate_stage_document(value, stage)


def cpu_events() -> list[dict]:
    return [
        {"jobId": "job-fixture", "event": "started", "attempt": 1},
        {"jobId": "job-fixture", "event": "recovered", "attempt": 2},
        {"jobId": "job-fixture", "event": "completed", "attempt": 2, "resultSha256": "a" * 64},
    ]


def test_cpu_proof_accepts_one_recovered_result() -> None:
    harness.validate_cpu_events(cpu_events(), "job-fixture", "recovered")


def test_cpu_proof_accepts_continuation_without_a_second_start() -> None:
    events = cpu_events()
    events[1]["event"] = "resumed"
    harness.validate_cpu_events(events, "job-fixture", "continued")


@pytest.mark.parametrize(
    "mutation, message",
    [
        (lambda events: events.insert(1, dict(events[0])), "started more than once"),
        (lambda events: events.append(dict(events[-1])), "lost or duplicated"),
        (lambda events: events.pop(), "lost or duplicated"),
        (lambda events: events.pop(1), "did not continue or recover"),
        (lambda events: events[1].update(attempt=0), "positive"),
        (lambda events: events[1].update(jobId="other"), "identity differs"),
    ],
)
def test_cpu_proof_rejects_loss_duplication_and_reexecution(mutation, message: str) -> None:
    events = cpu_events()
    mutation(events)
    with pytest.raises(harness.HarnessError, match=message):
        harness.validate_cpu_events(events, "job-fixture", "recovered")


def test_result_records_zero_executed_stages_on_failure(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    result = value.result("FAIL", harness.HarnessError("UNIMPLEMENTED"))
    assert result["executedStages"] == 0
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["status"] == "FAIL"


def test_node_ids_and_socket_groups_are_synthetic_and_device_specific(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    assert len(set(value.node_ids.values())) == 5
    assert all(node_id.startswith("nod_") and len(node_id) == 30 for node_id in value.node_ids.values())
    groups = value.parse_socket_gids("1001,1002,1003,1004,1005")
    assert list(groups.values()) == [1001, 1002, 1003, 1004, 1005]


def test_docker_is_mandatory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness.shutil, "which", lambda name: None)
    with pytest.raises(harness.HarnessError, match="Docker is required"):
        make_harness(tmp_path).require_docker()


def test_workflow_builds_old_and_current_binaries_and_keeps_full_run_manual() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/node-five-fleet-harness.yml").read_text(encoding="utf-8")
    assert "1efea494f026e932360c35ae811b6423d874a2e7" in workflow
    assert "workflow_dispatch" in workflow
    assert "bootstrap_only" in workflow
    assert "/var/lib/sv-five-fleet-" in workflow
    assert "sudo --preserve-env=PATH" in workflow
    assert "node_five_fleet_harness.py" in workflow
    assert "tests/test_node_five_fleet_harness.py" in workflow


def test_busy_cpu_proof_requires_one_uninterrupted_result() -> None:
    harness.validate_busy_events([
        {"jobId": "busy-fixture", "event": "started", "attempt": 1},
        {"jobId": "busy-fixture", "event": "completed", "attempt": 1, "resultSha256": "b" * 64},
    ], "busy-fixture")
    with pytest.raises(harness.HarnessError, match="unexpectedly restarted"):
        harness.validate_busy_events([
            {"jobId": "busy-fixture", "event": "started", "attempt": 1},
            {"jobId": "busy-fixture", "event": "recovered", "attempt": 2},
        ], "busy-fixture")


def test_busy_cpu_and_preflight_commands_are_mandatory_for_full_stages() -> None:
    assert "cpu-busy-start" in harness.COMMAND_KEYS
    assert "cpu-busy-resolve" in harness.COMMAND_KEYS
    assert "five-rerenew-preflight" in harness.COMMAND_KEYS


def test_bootstrap_result_is_not_a_fleet_stage_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(harness.Harness, "run", lambda self: self.result("BOOTSTRAP_VERIFIED"))
    output = tmp_path / "bootstrap.json"
    assert harness.main([
        "--work", str(tmp_path / "work"), "--output", str(output),
        "--old-node-binary", str(tmp_path / "old"), "--node-binary", str(tmp_path / "new"),
        "--bootstrap-only",
    ]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "BOOTSTRAP_VERIFIED"
    assert result["mode"] == "bootstrap-only"
    assert result["executedStages"] == 0 and result["completedStages"] == []
    assert result["status"] != "PASS"


def test_protected_tree_requires_root_and_no_group_or_other_writes() -> None:
    class FakePath:
        def __init__(self, uid: int, mode: int):
            self.uid, self.mode = uid, mode
            self.parents = []

        def lstat(self):
            return SimpleNamespace(st_uid=self.uid, st_mode=self.mode)

        def __str__(self):
            return "synthetic-path"

    harness.require_protected_tree(FakePath(0, 0o40755))
    with pytest.raises(harness.HarnessError, match="root-owned"):
        harness.require_protected_tree(FakePath(1000, 0o40755))
    with pytest.raises(harness.HarnessError, match="root-owned"):
        harness.require_protected_tree(FakePath(0, 0o40777))


def test_synthetic_certificate_uses_short_cn_and_full_san_identity(tmp_path: Path) -> None:
    from cryptography import x509
    from cryptography.x509.oid import ExtensionOID, NameOID

    value = make_harness(tmp_path)
    value.work.mkdir()
    value.setup_pki()
    raw = (value.work / "nodes/node2/config/node-cert.pem").read_bytes()
    cert = x509.load_pem_x509_certificate(raw)
    common = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    assert len(common) <= 64
    san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    uris = san.get_values_for_type(x509.UniformResourceIdentifier)
    assert uris == [f"spiffe://saintvision.ai/tenant/{value.tenant}/node/{value.node_ids['node2']}/epoch/{value.epoch}"]


def test_launch_script_executes_one_complete_node_command(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    lines = value.launch_script("node2", "old").splitlines()
    assert len(lines) == 2 and lines[0] == "#!/bin/sh"
    assert lines[1].startswith("exec /opt/old/inv-node --serve")
    for flag in ("--state", "--peer-policy", "--tls-cert", "--tls-key", "--client-ca",
                 "--public-key", "--socket", "--listen"):
        assert flag in lines[1]
