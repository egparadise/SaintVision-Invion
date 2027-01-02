"""Run against staged fieldtrial/s12.py. Synthetic ephemeral signature material only."""
from fieldtrial import s12
from datetime import datetime, timezone, timedelta
from uuid import uuid4
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
import peer_policy_phase as peer


def test_public_boundaries():
    key = Ed25519PrivateKey.generate()
    tenant, epoch, node = str(uuid4()), str(uuid4()), "nod_"+"A"*26
    scope = dict(tenantId=tenant,recoveryEpoch=epoch,nodeId=node)
    name = x509.Name([])
    uri = f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now-timedelta(hours=1)).not_valid_after(now+timedelta(hours=1))
            .add_extension(x509.BasicConstraints(False,None),True)
            .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]),False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),False)
            .sign(key,None))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    body = dict.fromkeys(s12.relay.DIGESTS,"a"*64)
    body.update(scope,observedAt=int(now.timestamp()),peerPolicyVersion=1,journalUID=1000,
                servingPID=1,plainServingProcess=True,schemaVersion="saintvision-node-peer-policy-floor:3",
                certificateDER_SHA256=cert.fingerprint(hashes.SHA256()).hex())
    data = peer.INSTANCE_DOMAIN+peer.floor_canonical(body)
    value = dict(body,nodeSignature=key.sign(data).hex())
    def check(v,delay=0):
        peer.verify_floor(s12.public(v,node,body["nonce"]),pem,scope,nonce=body["nonce"],
                          now=now+timedelta(seconds=delay))
    check(value,120)
    check(value,-30)
    for delay in (121,-31):
        with pytest.raises(ValueError):
            check(value,delay)
    with pytest.raises(InvalidSignature):
        check(dict(value,nodeSignature=Ed25519PrivateKey.generate().sign(data).hex()))
    for invalid in (dict(value,privateKey="x"),dict(value,nonce="b"*64),dict(value,nodeId="../key.pem")):
        with pytest.raises(ValueError):
            check(invalid)


def test_fixed_targets_and_timeout(monkeypatch):
    q = dict(operation=str(uuid4()),approvalDigest="1"*64)
    s12.target(q)
    for extra in ({"filename":"node-key.pem"},{"operation":"../key"},{"host":"other"}):
        with pytest.raises(ValueError):
            s12.target(dict(q,**extra))
    monkeypatch.setattr(s12.time,"monotonic",lambda:300)
    with pytest.raises(ValueError):
        s12.left(300)
