"""One changed input per relocation refusal; checkpoints are independently trusted."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_fixed_backup
import node_fixed_relocation as relocation


@pytest.fixture
def rebind(tmp_path, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    pub = signer.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    (tmp_path / "operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM, fmt))
    (tmp_path / "operator.spki-sha256").write_text(relocation.digest(pub.public_bytes(serialization.Encoding.DER, fmt)))
    monkeypatch.setattr(node_fixed_backup, "secure", lambda path: path)
    original = dict(source="/synthetic/old/state", device=11, inode=100, journal="a"*64)
    restored = dict(original, source="/synthetic/restored/state", device=22, inode=200)
    monkeypatch.setattr(relocation, "snapshot", lambda directory: dict(restored))
    scope = dict(node="nod_" + "B"*26, tenant=str(uuid4()), epoch=str(uuid4()))
    doc = {**scope, "from": dict(original), "to": dict(restored), "purpose": relocation.PURPOSE,
           "previous": "c"*64, "generation": 2,
           "expires": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    def verify(domain=relocation.PURPOSE):
        raw = json.dumps(doc).encode()
        return relocation.verify_relocation(raw=raw, signature=signer.sign(domain.encode()+b"\0"+raw),
                                            previous="c"*64, generation=1, checkpoint=original,
                                            directory=tmp_path, trust=tmp_path, **scope)
    return doc, restored, verify


def test_restored_source_requires_exact_signed_checkpoint(rebind):
    _, restored, verify = rebind
    assert verify() == restored


@pytest.mark.parametrize("field,value,error", [
    ("generation", 1, "generation"), ("previous", "0"*64, "predecessor"),
    ("node", "nod_" + "C"*26, "identity"), ("epoch", str(uuid4()), "identity"),
    ("expires", "2020-01-01T00:00:00Z", "expired")])
def test_refuse_changed_relocation(rebind, field, value, error):
    doc, _, verify = rebind
    doc[field] = value
    with pytest.raises(ValueError, match=error):
        verify()


def test_changed_journal_cannot_be_reauthorized_as_same_state(rebind):
    doc, restored, verify = rebind
    restored["journal"] = doc["to"]["journal"] = "b"*64
    with pytest.raises(ValueError, match="restored journal"):
        verify()


def test_unsigned_inode_change_rejected(rebind):
    _, restored, verify = rebind
    restored["inode"] += 1
    with pytest.raises(ValueError, match="source differs"):
        verify()


def test_backup_authorization_cannot_rebind_inode(rebind):
    _, _, verify = rebind
    with pytest.raises(InvalidSignature):
        verify(domain=node_fixed_backup.PURPOSE)
