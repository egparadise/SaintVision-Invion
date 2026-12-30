"""Synthetic detached authorization through public, independently installed trust."""
import json
import sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
from uuid import uuid4
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import node_membership_approval as approvals


@pytest.fixture
def grant(tmp_path):
    key=Ed25519PrivateKey.generate()
    pub=key.public_key()
    (tmp_path/"operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,
                                                           serialization.PublicFormat.SubjectPublicKeyInfo))
    pin=approvals.digest(pub.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
    (tmp_path/"operator.spki-sha256").write_text(pin)
    nodes=["nod_"+str(i)*26 for i in range(1,5)]
    doc=dict(purpose=approvals.PURPOSE,id=str(uuid4()),tenant=str(uuid4()),epoch=str(uuid4()),
             expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(),generation=1,
             previousArchive=approvals.digest(b"terminal archive"),before=nodes[1:],after=nodes,
             added=nodes[0],certificate="b"*64)
    def verify(**overrides):
        raw=json.dumps(dict(doc,**overrides)).encode()
        return approvals.verify(raw,key.sign(approvals.DOMAIN+raw),tmp_path)
    return doc,verify,key,tmp_path


def test_exact_signed_addition(grant):
    doc,verify,_,_=grant
    assert verify()==doc
    approvals.bind(doc,tenant=doc["tenant"],epoch=doc["epoch"],archive=b"terminal archive",
                   registered=doc["before"],reserved=doc["added"],leaf=doc["certificate"],generation=1)


@pytest.mark.parametrize("case,error",[("expiry","expired"),("removal","only one additive"),
                                        ("replacement","only one additive"),("other-purpose","purpose")])
def test_signed_invalid_membership(grant,case,error):
    doc,verify,_,_=grant
    bad={"expiry":{"expires":datetime.now(timezone.utc).isoformat()},
         "removal":{"after":doc["before"][:-1]},
         "replacement":{"after":sorted([doc["added"],*doc["before"][1:]])},
         "other-purpose":{"purpose":"other"}}[case]
    with pytest.raises(ValueError,match=error): verify(**bad)


def test_detached_membership_signature(grant):
    doc,_,_,trust=grant
    raw=json.dumps(doc).encode()
    signature=Ed25519PrivateKey.generate().sign(approvals.DOMAIN+raw)
    with pytest.raises(ValueError,match="membership approval signature differs"):
        approvals.verify(raw,signature,trust)


@pytest.mark.parametrize("field,override,error",[("archive",b"another archive","archive differs"),
    ("registered",[],"membership differs"),("leaf","c"*64,"enrollment differs"),
    ("generation",2,"generation differs")])
def test_signed_grant_must_match_measured_state(grant,field,override,error):
    doc,verify,_,_=grant
    measured=dict(tenant=doc["tenant"],epoch=doc["epoch"],archive=b"terminal archive",
                  registered=doc["before"],reserved=doc["added"],leaf=doc["certificate"],generation=1)
    measured[field]=override
    with pytest.raises(ValueError,match=error): approvals.bind(verify(),**measured)


@pytest.mark.parametrize("phase", ["claimed", "enrolled"])
def test_resume_accepts_exact_database_phase_and_original_archive(grant, phase):
    from node_membership_claim import resumed_membership
    doc, _, _, _ = grant
    raw = json.dumps(doc).encode()
    enrolled = phase == "enrolled"
    registered = doc["after"] if enrolled else doc["before"]
    receipt = (approvals.digest(raw), phase)
    assert resumed_membership(doc, raw, receipt, registered, doc["before"], True) is enrolled


@pytest.mark.parametrize("difference", ["unknown-member", "wrong-receipt", "changed-archive", "completed"])
def test_resume_rejects_unrelated_membership_or_receipt(grant, difference):
    from node_membership_claim import resumed_membership
    doc, _, _, _ = grant
    raw = json.dumps(doc).encode()
    registered = list(doc["after"])
    archived = list(doc["before"])
    receipt = (approvals.digest(raw), "enrolled")
    if difference == "unknown-member":
        registered[-1] = "nod_" + "8" * 26
    elif difference == "changed-archive":
        archived.pop()
    elif difference == "wrong-receipt":
        receipt = (approvals.digest(b"another authorization"), "enrolled")
    else:
        receipt = (receipt[0], "handed-over")
    error = "membership differs" if difference in ("unknown-member", "changed-archive") else "incomplete membership receipt"
    with pytest.raises(ValueError, match=error):
        resumed_membership(doc, raw, receipt, registered, archived, True)
