import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_fixed_backup as gate


@pytest.fixture
def backup_set(tmp_path, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    (tmp_path / "operator.pub").write_bytes(public.public_bytes(serialization.Encoding.PEM, fmt))
    (tmp_path / "operator.spki-sha256").write_text(gate.digest(public.public_bytes(serialization.Encoding.DER, fmt)))
    monkeypatch.setattr(gate, "secure", lambda p: p)
    nodes = ["nod_" + letter * 26 for letter in "ABC"]
    names = ["control-db.dump"] + [f"{n}-{r}.tar" for n in nodes for r in ("config", "state")]
    for name in names:
        (tmp_path / name).write_bytes(name.encode())
    def inspect(directory, name, expected, *, authenticate=None):
        assert gate.digest((directory / name).read_bytes()) == expected
        return 1, names.index(name)
    monkeypatch.setattr(gate, "verify_private_backup", inspect)
    scope = dict(operation=str(uuid4()), tenant=str(uuid4()), epoch=str(uuid4()), nodes=nodes)
    doc = dict(purpose=gate.PURPOSE, **scope, previousBatch="a"*64,
               expires=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
               beforeTransition=True, backups={n: gate.digest(n.encode()) for n in names})
    def check(confirmation=gate.CONFIRM, domain=gate.PURPOSE):
        raw = json.dumps(doc).encode()
        return gate.check_cutover(confirmation=confirmation, raw=raw,
                                  signature=signer.sign(domain.encode() + b"\0" + raw), trust=tmp_path,
                                  directory=tmp_path, previous_batch="a"*64, **scope)
    return doc, check


def test_complete_signed_set(backup_set):
    doc, check = backup_set
    assert check() == gate.digest(json.dumps(doc).encode())


def test_explicit_boundary(backup_set):
    _, check = backup_set
    with pytest.raises(ValueError, match="explicit confirmation"):
        check(confirmation=None)


@pytest.mark.parametrize("role", ["db", "config", "state"])
def test_all_backup_roles_required(backup_set, role):
    doc, check = backup_set
    name = next(n for n in doc["backups"] if role in n)
    del doc["backups"][name]
    with pytest.raises(ValueError, match="incomplete recovery set"):
        check()


def test_unrelated_approval_rejected(backup_set):
    _, check = backup_set
    with pytest.raises(InvalidSignature):
        check(domain="synthetic-unrelated")


def test_backup_post_transition_rejected(backup_set):
    doc, check = backup_set
    doc["beforeTransition"] = False
    with pytest.raises(ValueError, match="scope differs"):
        check()
