"""The control-plane commit and the offline backup release have distinct purposes and keys."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_finalization_release as release
import node_fixed_backup as backup
from lan_pki import ca_pair,issue,pem


@pytest.fixture
def approvals(tmp_path,monkeypatch):
    monkeypatch.setattr(backup,"secure",lambda p:p)
    monkeypatch.setattr(release,"secure",lambda p:p)
    offline=Ed25519PrivateKey.generate()
    public=offline.public_key()
    fmt=serialization.PublicFormat.SubjectPublicKeyInfo
    (tmp_path/"operator.pub").write_bytes(public.public_bytes(serialization.Encoding.PEM,fmt))
    (tmp_path/"operator.spki-sha256").write_text(release.digest(public.public_bytes(serialization.Encoding.DER,fmt)))
    cp=Ed25519PrivateKey.generate()
    ca=ca_pair()
    scope=dict(operation=str(uuid4()),tenant=str(uuid4()),epoch=str(uuid4()),generation=1,
               node="nod_"+"A"*26,batch="1"*64)
    uri=f"spiffe://saintvision.ai/tenant/{scope['tenant']}/control-plane/epoch/{scope['epoch']}"
    cert=issue(*ca,cp.public_key(),uri)
    expected=dict(nodeId=scope["node"],committed=True)
    commit=release.canonical(dict(expected,controlSignature=cp.sign(release.canonical(expected)+b"\n").hex()))
    now=datetime.now(timezone.utc)
    doc=dict(scope,purpose=release.PURPOSE,verifiedAt=now.isoformat(),expires=(now+timedelta(minutes=4)).isoformat(),
             nonce=str(uuid4()),inventory="2"*64,checkpoint="3"*64,controlCommit=release.digest(commit),restoreEvidence=None)
    def sign(value):
        raw=release.canonical(value)
        return raw,offline.sign(release.PURPOSE.encode()+b"\0"+raw)
    args=dict(scope=scope,commit=commit,expected_commit=expected,control_certificate=pem(cert),trust=tmp_path)
    return doc,sign,args


def test_both_signatures_verify(approvals):
    doc,sign,args=approvals
    assert release.verify_node(*sign(doc),**args)==doc


@pytest.mark.parametrize("field,value",[("node","nod_"+"B"*26),("batch","4"*64)])
def test_release_cannot_cross_targets(approvals,field,value):
    doc,sign,args=approvals
    with pytest.raises(ValueError,match="binding differs"):
        release.verify_node(*sign(dict(doc,**{field:value})),**args)


def test_expired_release_and_missing_signatures(approvals):
    doc,sign,args=approvals
    with pytest.raises(ValueError,match="expired"):
        release.verify_node(*sign(dict(doc,expires=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat())),**args)
    raw,_=sign(doc)
    with pytest.raises(InvalidSignature):
        release.verify_node(raw,b"",**args)
    malformed=release.canonical(args["expected_commit"])
    with pytest.raises((KeyError,ValueError)):
        release.verify_node(*sign(dict(doc,controlCommit=release.digest(malformed))),**dict(args,commit=malformed))

def test_same_public_key_cannot_serve_both_authorities(approvals):
    _,_,args=approvals
    from cryptography import x509
    cert=x509.load_pem_x509_certificate(args["control_certificate"])
    spki=cert.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    (args["trust"]/"operator.spki-sha256").write_text(release.digest(spki))
    with pytest.raises(ValueError,match="distinct"):
        release.distinct_authorities(args["control_certificate"],args["trust"])
