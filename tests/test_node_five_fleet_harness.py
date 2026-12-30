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
    assert result["failure"]["name"] == "HarnessError"
    assert result["failure"]["code"] == "UNIMPLEMENTED_COMMAND"
    assert "error" not in result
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
    assert "permissions:\n  contents: read" in workflow
    assert 'COMMANDS_PATH: ${{ inputs.commands }}' in workflow
    assert 'test "$COMMANDS_PATH" = "tools/node_five_fleet_commands.json"' in workflow
    assert "runner.temp }}/five-fleet-result.json" in workflow
    assert "/work/public-results/stage-summary.json" in workflow
    assert "/work/public-results/cpu-result.json" in workflow
    for private_path in ("/work/commands/", "/work/cpu/", "/work/identities.json"):
        assert private_path not in workflow


@pytest.mark.skipif(harness.os.name != "posix", reason="workflow shell contract runs on Linux")
def test_commands_path_comparison_rejects_every_other_value() -> None:
    comparison = 'COMMANDS_PATH="$1"; test "$COMMANDS_PATH" = "tools/node_five_fleet_commands.json"'
    for supplied, expected in (
        ("tools/node_five_fleet_commands.json", 0),
        ("", 1),
        ("tools/other.json", 1),
        ("/tmp/node_five_fleet_commands.json", 1),
        ("tools/node_five_fleet_commands.json.extra", 1),
    ):
        result = harness.subprocess.run(["bash", "-c", comparison, "bash", supplied])
        assert result.returncode == expected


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
    from datetime import datetime, timezone
    import ipaddress
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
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
    assert san.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("127.0.0.3")]
    assert list(value.node_addresses.values()) == ["127.0.0.2", "127.0.0.3", "127.0.0.4", "127.0.0.5", "127.0.0.6"]
    assert len(set(value.node_addresses.values())) == 5
    assert len(x509.load_pem_x509_certificates(value.ca_chain)) == 2
    now = datetime.now(timezone.utc)
    assert all(certificate.not_valid_after_utc > now for certificate in x509.load_pem_x509_certificates(value.ca_chain))
    for slot in harness.INITIAL_ACTIVE:
        raw_chain = (value.work / f"nodes/{slot}/config/node-cert.pem").read_bytes()
        chain = x509.load_pem_x509_certificates(raw_chain)
        leaf = chain[0]
        assert leaf.not_valid_after_utc <= now
        assert len(chain) == 3 and all(certificate.not_valid_after_utc <= now for certificate in chain)
        assert [certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca for certificate in chain] == [False, True, True]
        harness.validate_fully_expired_chain(raw_chain)
        policy = json.loads((value.work / f"nodes/{slot}/config/state/peer-policy.json").read_text())
        assert datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00")) > now
    control_chain = (value.work / "control/current/cert.pem").read_bytes()
    assert all(certificate.not_valid_after_utc <= now
               for certificate in x509.load_pem_x509_certificates(control_chain))
    harness.validate_fully_expired_chain(control_chain)
    for slot in ("node1", "node5"):
        chain = x509.load_pem_x509_certificates((value.work / f"nodes/{slot}/config/node-cert.pem").read_bytes())
        assert chain[0].not_valid_after_utc > now
        assert [certificate.public_bytes(serialization.Encoding.DER)
                for certificate in chain[1:]] == [
                    certificate.public_bytes(serialization.Encoding.DER)
                    for certificate in x509.load_pem_x509_certificates(value.ca_chain)
                ]


def test_bootstrap_rejects_expired_leaf_with_still_valid_cas(tmp_path: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    value = make_harness(tmp_path)
    value.work.mkdir()
    value.setup_pki()
    expired_leaf = x509.load_pem_x509_certificate(
        (value.work / "nodes/node2/config/node-cert.pem").read_bytes()
    ).public_bytes(serialization.Encoding.PEM)
    with pytest.raises(harness.HarnessError, match="not fully expired"):
        harness.validate_fully_expired_chain(expired_leaf + value.ca_chain)


def test_policy_signing_key_matches_every_node_public_key(tmp_path: Path) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key

    value = make_harness(tmp_path)
    value.work.mkdir()
    value.setup_pki()
    key = load_pem_private_key(value.policy_signing_key.read_bytes(), password=None)
    public = key.public_key().public_bytes_raw()
    transition = load_pem_private_key(value.transition_signing_key.read_bytes(), password=None)
    transition_public = transition.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert value.policy_signing_key.parent == value.work / "policy-signing"
    for slot in harness.SLOTS:
        assert (value.work / f"nodes/{slot}/config/launch-signer.pub").read_bytes() == public
        trust = value.work / f"nodes/{slot}/config/transition-approval"
        assert (trust / "operator.pub").read_bytes() == transition_public
        installed = load_pem_public_key((trust / "operator.pub").read_bytes())
        spki = installed.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        assert (trust / "operator.spki-sha256").read_text("ascii").strip() == harness.digest(spki)
        if harness.os.name == "posix":
            key_info = (value.work / f"nodes/{slot}/config/node-key.pem").stat()
            assert key_info.st_mode & 0o077 == 0


def test_node_arguments_use_container_config_and_cpu_execution(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    value.cpu_image_id = "sha256:" + "b" * 64
    arguments = value.node_arguments("node2")
    for flag, expected in (
        ("--client-ca", "/config/client-ca.pem"),
        ("--public-key", "/config/launch-signer.pub"),
        ("--profile", "lan-test-v1"),
        ("--image", value.cpu_image_id),
        ("--executable", "/probe"),
        ("--state", "/state/journal"),
        ("--peer-policy", "/state/peer-policy.json"),
    ):
        assert arguments[arguments.index(flag) + 1] == expected


def test_setup_uses_product_dockerfiles_and_real_cpu_image_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    value = make_harness(tmp_path)
    for name in ("old", "new"):
        (tmp_path / name).write_bytes(b"synthetic-binary")
    dockerfiles = tmp_path / "deploy/lan"
    dockerfiles.mkdir(parents=True)
    (dockerfiles / "Dockerfile.node").write_text("FROM scratch\nCOPY inv-node /inv-node\n")
    (dockerfiles / "Dockerfile.probe").write_text("FROM scratch\nCOPY probe /probe\nCOPY inv-supervisor /inv-supervisor\n")
    monkeypatch.setattr(harness, "require_protected_tree", lambda path: None)
    monkeypatch.setattr(harness.shutil, "which", lambda name: "/usr/bin/go")
    monkeypatch.setattr(harness.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))
    for name in ("setup_pki", "setup_postgres", "setup_nodes"):
        monkeypatch.setattr(value, name, lambda: None)
    monkeypatch.setattr(value, "capture_identities", lambda: {})
    monkeypatch.setattr(value, "initial_node_contract", lambda: {})
    image_id = "sha256:" + "c" * 64

    def fake_docker(*args: str, check: bool = True) -> str:
        if args[:2] == ("image", "inspect"):
            return image_id
        return ""

    monkeypatch.setattr(value, "docker", fake_docker)
    monkeypatch.setattr(value, "install_transition_link", lambda context: None)
    value.setup()
    assert (value.work / "bin/current/Dockerfile").read_bytes() == (dockerfiles / "Dockerfile.node").read_bytes()
    assert (value.work / "bin/cpu/Dockerfile").read_bytes() == (dockerfiles / "Dockerfile.probe").read_bytes()
    assert value.cpu_image_id == image_id


def approved_mounts() -> dict[str, dict[str, bool]]:
    return {"/config": {"RW": False}, "/state": {"RW": True}, "/var/run/docker.sock": {"RW": True}}


def test_mount_policy_requires_exactly_the_three_approved_paths() -> None:
    mounts = approved_mounts()
    harness.validate_mount_policy(mounts)
    with pytest.raises(harness.HarnessError, match="exactly three"):
        harness.validate_mount_policy(mounts | {"/etc/saintvision/node-transition-approval": {"RW": False}})
    wrong = dict(mounts)
    del wrong["/state"]
    wrong["/other"] = {"RW": False}
    with pytest.raises(harness.HarnessError, match="exactly three"):
        harness.validate_mount_policy(wrong)


def transition_link_archive(target: str) -> bytes:
    import io
    import tarfile

    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:") as archive:
        member = tarfile.TarInfo("etc/saintvision/node-transition-approval")
        member.type = tarfile.SYMTYPE
        member.linkname = target
        archive.addfile(member)
    return raw.getvalue()


def test_transition_approval_must_be_an_image_symlink_to_config() -> None:
    harness.validate_transition_link_archive(transition_link_archive("/config/transition-approval"))
    with pytest.raises(harness.HarnessError, match="image link differs"):
        harness.validate_transition_link_archive(transition_link_archive("/other"))


def test_product_node_address_validation_still_rejects_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    from tools import lan_pilot

    with pytest.raises(ValueError, match="specified once"):
        lan_pilot.validate_node_ips("192.0.2.74", ["192.0.2.81", "192.0.2.81"])


def test_cpu_start_contract_is_nested_before_renewal_restart(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    value.work.mkdir()
    value.cpu_image_id = "sha256:" + "b" * 64
    value.policy_signing_key = value.work / "policy-signing/cpu-policy-key.pem"
    value.commands["cpu-start"] = ["python", "stage.py", "{input}", "{output}"]
    contract = value.cpu_start_contract()
    assert contract["callAfter"] == "five-rerenew-preflight"
    assert contract["callBefore"] == "any node restart"
    assert contract["argv"] == value.commands["cpu-start"]
    start_input = json.loads(Path(contract["inputPath"]).read_text(encoding="utf-8"))
    assert set(start_input) == {
        "schemaVersion", "command", "runId", "nodeSlot", "nodeId", "container", "profileVersion",
        "imageDigest", "executable", "proofPath", "policySigningKeyPath", "preflightCompleted", "renewalStage",
    }
    assert start_input["schemaVersion"] == harness.SCHEMA_CPU_INPUT
    assert start_input["command"] == "cpu-start"
    assert start_input["policySigningKeyPath"] == str(value.policy_signing_key)
    assert start_input["profileVersion"] == "lan-test-v1"
    assert start_input["imageDigest"] == value.cpu_image_id
    assert start_input["executable"] == "/probe"
    assert start_input["preflightCompleted"] is True
    assert start_input["renewalStage"] == "five-rerenew"
    assert Path(contract["outputPath"]).parent.name == "cpu"
    assert Path(contract["outputPath"]).name == "start-output.json"


def test_public_results_exclude_dsn_and_raw_errors(tmp_path: Path) -> None:
    value = make_harness(tmp_path)
    secret = "postgresql://postgres:synthetic-password@127.0.0.1:5432/postgres"
    value.dsn = secret
    result = value.result("FAIL", harness.HarnessError("raw failure " + secret))
    assert set(result["failure"]) == {"name", "code", "stageIndex", "command"}
    public = "".join((tmp_path / path).read_text(encoding="utf-8") for path in (
        "result.json", "work/public-results/stage-summary.json", "work/public-results/cpu-result.json",
    ))
    assert secret not in public
    assert "raw failure" not in public
    assert json.loads((tmp_path / "work/public-results/cpu-result.json").read_text())["restart"] is None

def test_stage_snapshot_survives_replacement_and_refuses_swapped_credentials(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    value = make_harness(tmp_path)
    value.setup_pki()
    before = value.control_credentials()
    archived = value.snapshot_control("three-transition", before)
    old_bytes = (before["path"] / "cert.pem").read_bytes()
    different = (value.work / "nodes/node1/config/node-cert.pem").read_bytes()
    (before["path"] / "cert.pem").write_bytes(different)
    current = value.control_credentials()
    assert current["fingerprint"] != before["fingerprint"]
    assert value.checked_retired(archived, current).public_bytes(serialization.Encoding.DER) == (
        x509.load_pem_x509_certificate(old_bytes).public_bytes(serialization.Encoding.DER))
    with pytest.raises(harness.HarnessError, match="old and current"):
        value.checked_retired(archived, before)
    with pytest.raises(FileExistsError):
        value.snapshot_control("three-transition", current)
    saved = archived["path"] / "cert.pem"
    saved.chmod(0o600)
    saved.write_bytes(different)
    with pytest.raises(harness.HarnessError, match="archived credential file changed"):
        value.checked_retired(archived, current)


@pytest.mark.parametrize("failure, accepted", [
    ("TLSV1_ALERT_UNKNOWN_CA", "untrusted-ca"),
    ("SSLV3_ALERT_CERTIFICATE_EXPIRED", "expired"),
    ("SSLV3_ALERT_CERTIFICATE_REVOKED", "revoked"),
    ("SSLV3_ALERT_BAD_CERTIFICATE", "peer-bad-certificate"),
    ("CERTIFICATE_VERIFY_FAILED", None),
    ("UNEXPECTED_EOF_WHILE_READING", None),
    ("timeout", None), ("reset", None), ("missing", None),
])
def test_only_specific_peer_alerts_count_as_retirement(tmp_path, monkeypatch, failure, accepted):
    import http.client
    import ssl
    from inv import node_transport

    current = tmp_path / "current"
    old = tmp_path / "archive"

    def client(**kwargs):
        assert kwargs["ca_file"] == current / "ca.pem"
        assert kwargs["certificate_file"] == old / "cert.pem" and kwargs["key_file"] == old / "key.pem"
        if failure == "missing":
            raise FileNotFoundError()
        return SimpleNamespace(context=object())

    def connect():
        if failure == "timeout":
            raise TimeoutError()
        if failure == "reset":
            raise ConnectionResetError()
        error = ssl.SSLError()
        error.reason = failure
        raise error

    monkeypatch.setattr(node_transport, "NodeTLSClient", client)
    monkeypatch.setattr(http.client, "HTTPSConnection", lambda *a, **k: SimpleNamespace(connect=connect, close=lambda: None))
    if accepted:
        assert harness.probe_retired("https://localhost", "0"*64, current, old) == accepted
    else:
        with pytest.raises(OSError):
            harness.probe_retired("https://localhost", "0"*64, current, old)

def test_real_tls_refuses_unexpired_foreign_client_and_detects_swap(tmp_path):
    """Do not rely on an expired leaf or a wrong server CA for this negative control."""
    import http.client
    import ssl
    import socket
    import threading
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.x509.oid import ExtendedKeyUsageOID
    from inv.node_transport import NodeTLSClient

    h = make_harness(tmp_path)
    h.setup_pki()
    src = h.work / "control/current"
    old = h.snapshot_control("three-transition", h.control_credentials())
    key = serialization.load_pem_private_key((src / "key.pem").read_bytes(), None)
    previous = x509.load_pem_x509_certificate((src / "cert.pem").read_bytes())
    pem = serialization.Encoding.PEM
    now = datetime.now(timezone.utc)

    def client_cert(issuer, issuer_key):
        return (x509.CertificateBuilder().serial_number(x509.random_serial_number())
                .issuer_name(issuer.subject).subject_name(previous.subject).public_key(key.public_key())
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False)
                .sign(issuer_key, None).public_bytes(pem))

    issuer_key, issuer = h.ca_value
    (src / "ca.pem").write_bytes(h.ca_chain)
    # One separate valid CA is deliberately absent from the server's trust.
    foreign_key = Ed25519PrivateKey.generate()
    foreign = (x509.CertificateBuilder().serial_number(x509.random_serial_number())
               .issuer_name(previous.subject).subject_name(previous.subject).public_key(foreign_key.public_key())
               .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2))
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(foreign_key.public_key()), False)
               .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
               .sign(foreign_key, None))
    (src / "cert.pem").write_bytes(client_cert(foreign, foreign_key) + foreign.public_bytes(pem))
    valid_archive = h.snapshot_control("three-renew", h.control_credentials())
    (src / "cert.pem").write_bytes(client_cert(issuer, issuer_key) + h.ca_chain)
    active = h.control_credentials()
    assert h.checked_retired(valid_archive, active).not_valid_after_utc > now

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.end_headers()

    node = h.work / "nodes/node1/config"
    ip = h.node_addresses["node1"]
    leaf = x509.load_pem_x509_certificate((node / "node-cert.pem").read_bytes())
    server_pin = harness.digest(leaf.public_bytes(serialization.Encoding.DER))
    class TestTLSServer(HTTPServer):
        def get_request(self):
            client, address = super().get_request()
            with client.dup() as transport:
                try:
                    return ctx.wrap_socket(client, server_side=True), address
                except ssl.SSLError:
                    # Deliver the TLS alert before closing a socket with unread
                    # TLS 1.3 application data. A TCP reset proves nothing.
                    transport.shutdown(socket.SHUT_WR)
                    transport.settimeout(2)
                    while transport.recv(8192):
                        pass
                    raise

    with TestTLSServer((ip, 0), Handler) as service:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(node / "node-cert.pem", node / "node-key.pem")
        ctx.load_verify_locations(cafile=src / "ca.pem")
        ctx.verify_mode = ssl.CERT_REQUIRED
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"https://{ip}:{service.server_port}"
            positive = NodeTLSClient(ca_file=src / "ca.pem", certificate_file=src / "cert.pem", key_file=src / "key.pem")
            conn = http.client.HTTPSConnection(ip, service.server_port, context=positive.context, timeout=5)
            try:
                conn.request("POST", "/v1/heartbeats")
                assert conn.getresponse().status == 200
            finally:
                conn.close()
            reason = harness.probe_retired(endpoint, server_pin, src, valid_archive["path"])
            assert reason == "untrusted-ca"
            with pytest.raises(harness.HarnessError, match="received HTTP 200"):
                harness.probe_retired(endpoint, server_pin, src, src)
            with pytest.raises(harness.HarnessError, match="old and current"):
                h.checked_retired(old, {"fingerprint": old["fingerprint"]})
        finally:
            service.shutdown()
            thread.join(5)

@pytest.mark.parametrize("scenario", ["rollout", "cpu-idle-restart", "cpu-short-restart", "cpu-continuity"])
def test_independent_public_proof_requires_its_own_completion(scenario):
    from tools import node_five_fleet_public_result as public

    proof = dict(status="PASS", mode=scenario, completedStages=list(public.STAGES),
                 attemptedStages=8, postOpenJobs=[], cpuRestart={}, cpuBusyRefusal={})
    with pytest.raises(ValueError, match="successful jobs|restart and busy-refusal|interrupted run|idle restart"):
        public.export(proof, "a"*40)
    if scenario == "rollout":
        proof["postOpenJobs"] = list(harness.SLOTS)
    elif scenario == "cpu-short-restart":
        proof.update(cpuRestart=dict(outcome="interrupted",successfulRuns=0,failedRuns=1,reason="cancelled",exitCode=137),
                     cpuBusyRefusal=dict(renewalRefusalExit=1))
    elif scenario == "cpu-idle-restart":
        proof.update(cpuRestart=dict(outcome="idle-restart",completedResults=2),cpuBusyRefusal=dict(renewalRefusalExit=1))
    else:
        proof.update(cpuRestart=dict(outcome="recovered", completedResults=1),
                     cpuBusyRefusal=dict(renewalRefusalExit=1))
    summary, _, cpu = public.export(proof, "a"*40)
    assert summary["scenario"] == cpu["scenario"] == scenario
    assert cpu["longCpuAcceptance"] == ("PASS" if scenario == "cpu-continuity" else "INCOMPLETE")



@pytest.mark.parametrize("change", ["complete", "suffix", "missing", "duplicate", "foreign", "gap"])
def test_cpu_live_evidence(change, tmp_path, monkeypatch):
    from tools.fleet_cpu_events import compare, PUBLIC

    log = tmp_path / "diagnostic"
    monkeypatch.setenv("TRANSITION_ADMISSION_LOG", str(log))
    ledger = dict(job="private-job", cid="private-cid", node="private-node")
    live = [("volume", "create", "marker", 1, None),
            ("container", "create", ledger["cid"], 2, ledger["job"]),
            ("container", "start", ledger["cid"], 3, ledger["job"]),
            ("container", "kill", ledger["node"], 4, None),
            ("container", "die", ledger["cid"], 5, ledger["job"]),
            ("volume", "destroy", "marker", 6, None)]
    if change == "missing":
        live.pop(2)
    if change == "duplicate":
        live.insert(2, live[2])
    if change == "foreign":
        live[2] = ("container", "start", "wrong", 3, ledger["job"])
    history = live[3:] if change == "suffix" else live.copy()
    if change == "gap":
        history.pop(2)
    if change in ("complete", "suffix"):
        assert len(compare(live, history, ledger)) == 4
    else:
        with pytest.raises(ValueError):
            compare(live, history, ledger)
    lines = log.read_text().splitlines()
    assert all(PUBLIC.fullmatch(line) and "private" not in line for line in lines)
    if change in ("missing", "duplicate", "foreign"):
        assert any(f"{change}=1" in line and " start " in line for line in lines)
    if change == "gap":
        assert "cpu-events unmeasured" in lines
    if change == "suffix":
        assert any("history=suffix" in line for line in lines)


def test_fleet_build_diagnostics(tmp_path, monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace
    from tools import node_five_fleet_public_result as public

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import node_five_fleet_diagnostics as diagnostics

    marker = tmp_path / "lines.json"
    monkeypatch.setenv("HARNESS_FAILURE_LINES", str(marker))
    calls = []

    def failed(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args, 17, "private-output\n" * 10,
            "Authorization: Bearer synthetic-secret\nERROR: failed to solve: /private/context\n"
            "https://private.example/a?token=secret 429 Too Many Requests",
        )

    monkeypatch.setattr(subprocess, "run", failed)
    cls = diagnostics.harness.Harness
    with pytest.raises(diagnostics.harness.HarnessError) as caught:
        cls.docker(None, "build", "-q", "/private/context")
    diagnostics.record_failure(SimpleNamespace(f_code=cls.result.__code__, f_locals={"error": caught.value}),
                               "call", None)
    raw = marker.read_text()
    assert len(calls) == 1 and "private" not in raw and "secret" not in raw
    data = json.loads(raw)
    summary = {}
    public.add_diagnostics(summary, data)
    assert summary["harnessSourceLines"]
    assert summary["dockerBuild"] == {"exitCode": 17, "tail": [
        *([["[redacted]"]] * 6), ["error", "failed to solve"], ["429 too many requests"]]}
    for item in (data["lines"], dict(data, tail=[["private"]]), dict(data, exitCode=True)):
        other = {}
        public.add_diagnostics(other, item)
        assert other == {"harnessSourceLines": data["lines"]}
