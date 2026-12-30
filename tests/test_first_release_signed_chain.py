"""Historical operator signatures remain verifiable after a prepared membership is superseded."""
import json
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import node_first_release_lineage as chain
from node_membership_approval import PURPOSE,SUCCESSION
from node_transition_approval import digest


@pytest.mark.parametrize("fault",["none","gap","wrong-signature","wrong-receipt","old-authority"])
def test_signed_replacement_after_prepare(tmp_path,monkeypatch,fault):
    key=Ed25519PrivateKey.generate()
    pub=key.public_key()
    (tmp_path/"operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    (tmp_path/"operator.spki-sha256").write_text(digest(pub.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)))
    monkeypatch.setattr(chain,"TRUST",tmp_path)
    now=datetime.now(timezone.utc)
    members=["nod_"+x*26 for x in "ABCD"]
    original=dict(id=str(uuid4()),tenant=str(uuid4()),epoch=str(uuid4()),expires=(now+timedelta(hours=1)).isoformat(),
                  before=members[:3],after=members,added=members[-1],purpose=PURPOSE,
                  generation=1,certificate="a"*64,previousArchive="b"*64)
    def sign(doc):
        raw=json.dumps(doc,sort_keys=True).encode()
        return raw,key.sign(doc["purpose"].encode()+b"\0"+raw)
    raw,sig=sign(original)
    evidence=json.dumps(dict(authorization=raw.decode(),operatorSignature=sig.hex())).encode()
    candidate="c"*64
    previous=digest(raw)
    replacement=dict(original,purpose=SUCCESSION,phase="enrolled",predecessor=previous,
                     candidate=candidate,receipt=digest(evidence) if fault!="wrong-receipt" else "d"*64)
    data,signature=sign(replacement)
    new=digest(data)
    rows=[(previous,new,data,signature if fault!="wrong-signature" else b"invalid","enrolled",now)]
    if fault=="gap":
        rows=[]
    conn=SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchall=lambda:rows))
    if fault=="none":
        assert chain.membership_chain(conn,evidence,new,candidate)==original
    else:
        with pytest.raises(ValueError):
            chain.membership_chain(conn,evidence,previous if fault=="old-authority" else new,candidate)
