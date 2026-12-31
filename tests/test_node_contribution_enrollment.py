"""Offline approval and installation boundaries. No connection to an operator host."""
from copy import deepcopy
from pathlib import Path
import sys
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_contribution_approval as approval
import node_contribution_enrollment as enrollment
import node_overlap_authorization as overlap
import node_signed_layout as layout
import node_host_container as container


def pin(folder, name, key):
    folder.mkdir(parents=True, exist_ok=True)
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    key = key.public_key()
    (folder / (name + ".pub")).write_bytes(key.public_bytes(serialization.Encoding.PEM, fmt))
    (folder / (name + ".spki-sha256")).write_text(approval.digest(key.public_bytes(serialization.Encoding.DER, fmt)))
    (folder / "custody").write_text("offline-independent")


@pytest.fixture
def ceremony(tmp_path, monkeypatch):
    for module in (approval, overlap):
        monkeypatch.setattr(module, "secure", lambda path: path)
    operator, one, two = (Ed25519PrivateKey.generate() for _ in range(3))
    who, a, b = (str(uuid4()) for _ in range(3))
    pin(tmp_path, "operator", operator)
    (tmp_path / "operator.person-id").write_text(who)
    for person, key in ((a, one), (b, two)):
        pin(tmp_path / "overlap-approvers" / person, "approver", key)
    plan = dict(purpose=approval.PURPOSE, operation=str(uuid4()), channel={"version": 1},
                registration={"registered_by_user_id": "fixture"}, layout={"purpose": layout.PURPOSE},
                host={"purpose": "saintvision/node-fixed-host-target/v4", "workerRoot": str(tmp_path)},
                start={"purpose": "saintvision/fixed-created-start/v2"})
    plan["host"]["layout"] = approval.digest(approval.canonical(plan["layout"]))
    plan["start"].update(operation=plan["operation"], host=approval.digest(approval.canonical(plan["host"])))
    return plan, approval.sign(plan, operator), [approval.sign(plan, one, a), approval.sign(plan, two, b)], one


def test_distinct_approvers_and_bound_contents(ceremony, tmp_path):
    plan, issuer, votes, key = ceremony
    approval.verify(plan, issuer, votes, tmp_path)
    with pytest.raises(ValueError):
        approval.verify(plan, issuer, votes[:1]*2, tmp_path)
    for field in ("layout", "channel", "registration", "start", "host"):
        altered = deepcopy(plan)
        altered[field]["edited"] = True
        with pytest.raises(InvalidSignature):
            approval.verify(altered, issuer, votes, tmp_path)
    b = next(iter(votes[1]))
    pin(tmp_path / "overlap-approvers" / b, "approver", key)
    with pytest.raises(ValueError, match="distinct offline"):
        approval.verify(plan, issuer, [votes[0], approval.sign(plan, key, b)], tmp_path)


@pytest.mark.skipif(sys.platform != "linux", reason="durable Linux claim")
@pytest.mark.parametrize("action", ["cancel", "install"])
def test_crash_resume_and_mutually_exclusive_decision(ceremony, tmp_path, monkeypatch, action):
    import node_created_start
    monkeypatch.setattr(node_created_start, "secure", lambda path: path)
    plan, issuer, votes, _ = ceremony
    for name, data in zip(("proposal", "issuer", "vote1", "vote2"), (plan, issuer, *votes)):
        (tmp_path / (name + ".json")).write_bytes(approval.canonical(data))
    verify = approval.verify
    monkeypatch.setattr(approval, "verify", lambda *args: verify(*args, tmp_path))
    enrollment.decision(tmp_path, plan, action)
    enrollment.decision(tmp_path, plan, action)
    with pytest.raises(ValueError):
        enrollment.decision(tmp_path, plan, "install" if action == "cancel" else "cancel")
    if action == "install":
        assert approval.verify_installed(tmp_path, plan["start"])
        (tmp_path / "rollback.json").touch()
    with pytest.raises(ValueError):
        approval.verify_installed(tmp_path, plan["start"])


@pytest.mark.parametrize("changed", ["source", "inode", "device", "contributionId"])
def test_dangerous_source_never_admitted(changed):
    cid = "stc_" + "A"*26
    source = str(layout.STORAGE_BASE / cid)
    storage = dict(contributionId=cid, rootVersion=1, device=1, inode=2, source=source, endpoint="unused")
    storage[changed] = dict(source=source + "/../keys", inode=True, device=0, contributionId="../")[changed]
    with pytest.raises(ValueError):
        layout.check_storage_source(storage)


@pytest.mark.parametrize("enabled", [True, False])
def test_existing_create_command_and_optional_mount(monkeypatch, enabled):
    from types import SimpleNamespace
    calls = []
    image = "sha256:" + "e"*64
    cid = "b"*64

    def docker(*args):
        if args[0] == "create":
            calls.append(args)
            return cid
        return image if args[0] == "image" else image + ' created ["/inv-node"]'

    for name in ("require_paused", "stopped", "local_image", "check_policy"):
        monkeypatch.setattr(container, name, lambda *args: None)
    monkeypatch.setattr(container, "docker", docker)
    monkeypatch.setattr(container, "secure", lambda path: path)
    monkeypatch.setattr(layout, "check_storage_source", lambda *args: None)
    monkeypatch.setattr(container, "os", SimpleNamespace(stat=lambda p: SimpleNamespace(st_gid=123)))
    monkeypatch.setattr(container, "Path", lambda p: FakePath(p))
    storage = dict(endpoint="https://192.0.2.1:8443", source="/fixture") if enabled else None
    command = ["--serve", "--image", image, "--limits", "/config/limits.json"]
    container.create(name="test", hostname="test", config="/config", address="192.0.2.1", port=8443,
                     reference=image, image=image, command=command, previous="a"*64, storage=storage)
    args, = calls
    assert ("--storage-policy" in args) == enabled
    assert ("type=bind,src=/fixture,dst=/contribution,readonly,bind-propagation=rprivate" in args) == enabled
    assert args[-2:] == tuple(command[-2:])
    if enabled:
        assert args[-4:-2] == ("--storage-policy", "/config/storage-by-cert")


class FakePath(str):
    parts = ()
    st_uid = 1000

    def __truediv__(self, name):
        return FakePath(self + "/" + name)

    def is_dir(self):
        return True

    def is_symlink(self):
        return False

    def stat(self):
        return self
