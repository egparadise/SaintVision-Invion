import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_preserved_registration as preservation


@pytest.fixture
def grant(tmp_path, monkeypatch):
    monkeypatch.setattr(preservation, "secure", lambda path: path)
    doc = dict(authorization=str(uuid4()), purpose=preservation.PURPOSE, tenant=str(uuid4()), epoch=str(uuid4()),
               node="nod_"+"Z"*26, status="offline", channelAbsent=True, rowDigest="a"*64, reason="identified fixture",
               identityEvidence="b"*64, requester=str(uuid4()), expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    keys = {}
    for _ in range(2):
        person = str(uuid4())
        key = Ed25519PrivateKey.generate()
        keys[person] = key
        directory = tmp_path/"preserved-registration-approvers"/person
        directory.mkdir(parents=True)
        fmt = serialization.PublicFormat.SubjectPublicKeyInfo
        directory.joinpath("approver.pub").write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,fmt))
        directory.joinpath("approver.spki-sha256").write_text(preservation.digest(key.public_key().public_bytes(serialization.Encoding.DER,fmt)))
    def sign():
        raw=json.dumps(doc).encode()
        return raw,{p:k.sign(doc["purpose"].encode()+b"\0"+raw) for p,k in keys.items()}
    return doc,sign,tmp_path


def test_two_people_exclude_one_named_row(grant):
    doc,sign,trust=grant
    assert preservation.verify(*sign(),trust,doc["tenant"],doc["epoch"]) == doc
    members=["a","b","c"]
    assert preservation.effective_members(members,[]) == members
    assert preservation.effective_members(members+[doc["node"]],[]) != members
    assert preservation.effective_members(members+[doc["node"]],[doc["node"]]) == members
    assert preservation.effective_members(members+[doc["node"],"unknown"],[doc["node"]]) != members


def test_different_tenant_or_row_rejected(grant):
    doc,sign,trust=grant
    raw,sigs=sign()
    with pytest.raises(ValueError,match="scope"):
        preservation.verify(raw,sigs,trust,str(uuid4()),doc["epoch"])
    doc["node"]="nod_"+"Y"*26
    with pytest.raises(InvalidSignature):
        preservation.verify(json.dumps(doc).encode(),sigs,trust,doc["tenant"],doc["epoch"])


def test_one_signer_is_insufficient(grant):
    doc,sign,trust=grant
    raw,sigs=sign()
    sigs.popitem()
    with pytest.raises(ValueError,match="two detached approvals"):
        preservation.verify(raw,sigs,trust,doc["tenant"],doc["epoch"])


def test_requester_cannot_vote(grant):
    doc,sign,trust=grant
    doc["requester"]=next(iter(sign()[1]))
    with pytest.raises(ValueError,match="independent approver"):
        preservation.verify(*sign(),trust,doc["tenant"],doc["epoch"])


def test_rebind_requires_signed_predecessor_and_two_people(grant):
    doc, sign, trust = grant
    doc.update(purpose=preservation.REBIND, columns=preservation.BASE)
    with pytest.raises(ValueError, match="fields differ"):
        preservation.verify(*sign(),trust,doc["tenant"],doc["epoch"])
    doc["previousGrant"] = "c"*64
    raw, votes = sign()
    votes.popitem()
    with pytest.raises(ValueError, match="two detached"):
        preservation.verify(raw,votes,trust,doc["tenant"],doc["epoch"])
    assert preservation.verify(*sign(),trust,doc["tenant"],doc["epoch"]) == doc


@pytest.mark.parametrize("change", ["rename", "drop", "type", "typmod"])
def test_rebind_rejects_altered_existing_column(change):
    columns = preservation.BASE.copy()
    name = "clock_skew_seconds"
    if change == "rename":
        columns["renamed"] = columns.pop(name)
    elif change == "drop":
        del columns[name]
    else:
        columns[name] = "text:-1" if change == "type" else "numeric:655366"
    with pytest.raises(ValueError, match="missing or changed columns: clock_skew_seconds"):
        preservation.compare_columns(preservation.BASE, columns, allow_added=True)


def test_duplicate_approver_key_is_rejected(grant):
    doc, sign, trust = grant
    raw, votes = sign()
    first, second = votes
    root = trust / "preserved-registration-approvers"
    for name in ("approver.pub", "approver.spki-sha256"):
        (root / second / name).write_bytes((root / first / name).read_bytes())
    votes[second] = votes[first]
    with pytest.raises(ValueError, match="distinct pinned approver keys"):
        preservation.verify(raw, votes, trust, doc["tenant"], doc["epoch"])


def test_public_preservation_reason_excludes_values(tmp_path, capsys):
    from transition_failure_location import child_location, locations
    path = tmp_path / "private.txt"
    path.write_text("ValueError: unapproved columns: private_value\n")
    root = Path(__file__).resolve().parents[1]
    child_location("three-transition", path, root)
    private = capsys.readouterr().err
    locations([*private.splitlines(), "preservation-refused schema-extra private_value"], root)
    public = capsys.readouterr().out
    assert public.count("preservation-refused schema-extra") == 1
    assert "private_value" not in public


def test_repeated_signature_with_distinct_pins_is_rejected(grant):
    doc, sign, trust = grant
    raw, votes = sign()
    first, second = votes
    votes[second] = votes[first]
    with pytest.raises(InvalidSignature):
        preservation.verify(raw, votes, trust, doc["tenant"], doc["epoch"])
