"""Synthetic, short-lived local fixtures only."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pc5_material as material
import pc5_manager as manager
import pki_support


def fixture():
    node = "nod_" + "5" * 26
    tenant, epoch = str(uuid4()), str(uuid4())
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=1)
    root_key, issuer_key = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    def authority(key, parent, name, depth):
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(parent or subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1)).not_valid_after(end)
                .add_extension(x509.BasicConstraints(True, depth), True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                .sign(root_key, None))
    root = authority(root_key, None, "root", 1)
    issuer = authority(issuer_key, root.subject, "issuer", 0)
    from types import SimpleNamespace
    leaf = pki_support.issue(SimpleNamespace(key=issuer_key, cert=issuer),
                             f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}", server=True)
    signer = Ed25519PrivateKey.generate().public_key()
    ca = b"".join(c.public_bytes(ser.Encoding.PEM) for c in (issuer, root))
    policy = material.canonical(dict(nodeId=node, tenantId=tenant, recoveryEpoch=epoch,
                                     expiresAt=end.isoformat(), version=1, clientFingerprints=["a"*64]))
    row = dict(id=node, leaf=leaf.fingerprint, spki=material.spki(leaf.key.public_key()),
               policy=material.digest(policy), endpoint="https://127.0.0.1:18443")
    raw = material.canonical(dict(tenant=tenant, epoch=epoch, expires=end.isoformat(), members={"node5": row},
                                  caDigest=material.digest(ca), signerSpki=material.spki(signer)))
    files = {"founding.json": raw, "node-key.pem": leaf.private, "node-cert.pem": leaf.pem,
             "signer.pub": signer.public_bytes_raw(), "ca.pem": ca, "peer-policy.json": policy}
    args = [node, material.digest(raw), "sha256:"+"a"*64, "sha256:"+"b"*64, "cpu", "/run", "-"]
    return files, args


@pytest.mark.parametrize("name", sorted(material.FILES))
def test_bytes_pinned(name):
    files, args = fixture()
    material.check(files, *args)
    files[name] += b"\n"
    with pytest.raises(ValueError):
        material.check(files, *args)


def test_wrong_node_and_extra_files(tmp_path):
    files, args = fixture()
    with pytest.raises(ValueError):
        material.check(files, "nod_"+"4"*26, *args[1:])
    for name, raw in files.items():
        (tmp_path / name).write_bytes(raw)
    for extra in ("ca-key.pem", "signer-key.pem", "node4.pem", "unexpected"):
        (tmp_path / extra).touch()
        with pytest.raises(ValueError):
            material.inputs(tmp_path, "-", lambda p: p)
        (tmp_path / extra).unlink()


def test_offline_import_command(monkeypatch, tmp_path):
    monkeypatch.setattr(manager, "inspect_volume", lambda cmd: None)
    cmd = manager.manager(dict(managerImage="sha256:"+"a"*64), setup=True, source=tmp_path/"node5")
    run = cmd[cmd.index("run"):]
    assert "--network=none" in run and "--read-only" in run
    assert not any("docker.sock" in x or "cap-add" in x or "privileged" in x for x in run)
    assert [x for x in run if x.startswith("type=bind")] == [
        f"type=bind,source={tmp_path/'node5'},target=/input-node5,readonly"]


def test_independent_operator_pin(tmp_path):
    key = Ed25519PrivateKey.generate().public_key()
    def check(pin):
        return material.public_files(tmp_path, lambda p:p, "trust-operator", pin, "nod_"+"5"*26, "-")
    pin = material.spki(key)
    with pytest.raises(ValueError):
        check(pin)
    raw = key.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
    (tmp_path/"operator.pub").write_bytes(raw)
    with pytest.raises(ValueError):
        check("")
    with pytest.raises(ValueError):
        check("0"*64)
    assert check(pin)["operator.spki-sha256"] == pin.encode()
    (tmp_path/"operator.pub").write_bytes(raw + raw)
    with pytest.raises(ValueError):
        check(pin)


def test_successor_backup_uses_final_pin_and_slot(tmp_path):
    import json
    files, args = fixture()
    approval = json.loads(files["founding.json"])
    approval.update(purpose="saintvision/node-fleet-founding/v1/succeed")
    raw = material.canonical(approval)
    (tmp_path/"founding.json").write_bytes(raw)
    def check(pin, node):
        return material.public_files(tmp_path, lambda p:p, "backup-setup", pin, node, "age1"+"a"*58)
    assert check(material.digest(raw), args[0])["founding.json"] == raw
    with pytest.raises(ValueError):
        check(args[1], args[0])
    with pytest.raises(ValueError):
        check(material.digest(raw), "nod_"+"4"*26)
