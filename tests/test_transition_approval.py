import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from node_transition_approval import DOMAIN, PURPOSE, digest, read_approval


def sample():
    def h(x):
        return hashlib.sha256(str(x).encode()).hexdigest()
    def node(i):
        return "nod_" + str(i).zfill(26)
    return dict(deviceFiles={"node"+str(i):dict(directory="/config",ca="client-ca.pem",leaf="node-cert.pem",policy="peer-policy.json") for i in range(1,6)},purpose=PURPOSE, operation=str(uuid4()), tenant=str(uuid4()), epoch=str(uuid4()),
                expires=(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat(),
                oldChain=h("past"),newChain=h("next"),oldControl=h("oldcp"),newControl=h("newcp"),
                batch=h("batch"),policySigner=h("policy"),
                executables={"node"+str(i):h(i) for i in range(1,6)}|{"cp":h("cp")},
                nodes={"node"+str(i):dict(id=node(i),before=h(10+i),after=h(20+i),version=1,nextVersion=2,floor=1,nextPolicy=2,policy=h(50+i)) for i in (2,3,4)},
                enrollments={"node"+str(i):dict(id=node(i),before=None,version=0,nextVersion=1,csr=h(30+i),leaf=h(40+i),endpoint=f"https://192.0.2.{i}:8443") for i in (1,5)})


@pytest.mark.parametrize("case",["valid","self","missing","different","expired","tampered","wrong-purpose","wrong-pin"])
def test_detached_approval(tmp_path,case):
    approved=Ed25519PrivateKey.generate()
    foreign=Ed25519PrivateKey.generate()
    pub=approved.public_key()
    pem=pub.public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    spki=pub.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    if case!="missing":
        (tmp_path/"operator.pub").write_bytes(pem)
    (tmp_path/"operator.spki-sha256").write_text("0"*64 if case=="wrong-pin" else digest(spki))
    d=sample()
    if case=="self":
        d["operatorPublicKey"]=foreign.public_key().public_bytes_raw().hex()
    if case=="expired":
        d["expires"]="2001-01-01T00:00:00+00:00"
    if case=="wrong-purpose":
        d["purpose"]="fixture/unrelated"
    raw=json.dumps(d).encode()
    sig=(foreign if case in ("self","different") else approved).sign(DOMAIN+raw)
    if case=="tampered":
        raw=raw.replace(b'"floor": 1',b'"floor": 2',1)
    if case=="valid":
        assert read_approval(raw,sig,trust=tmp_path)==d
    else:
        with pytest.raises((ValueError,InvalidSignature,FileNotFoundError)):
            read_approval(raw,sig,trust=tmp_path)
