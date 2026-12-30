from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import pytest

from lan_pki import ca_pair, fingerprint, issue
from node_replacement_key import challenge, verify_keys


@pytest.fixture
def registration():
    ca = ca_pair()
    node = "nod_" + "A" * 26
    nonce = "3" * 64
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node)])
    csr = x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, None)
    def cert(k):
        return issue(*ca, k.public_key(), "spiffe://fixture.invalid/test")
    original = [cert(Ed25519PrivateKey.generate()) for _ in range(5)]
    previous = cert(key)
    return dict(node=node, nonce=nonce, csr=csr.public_bytes(serialization.Encoding.PEM),
                proof=key.sign(challenge(node, nonce)), leaf=cert(key), original=original,
                history={fingerprint(c) for c in original} | {fingerprint(previous)}, archived=[]), previous


def test_retained_certificates_and_missing_count(registration):
    values, previous = registration
    assert verify_keys(**values) == 1
    with pytest.raises(ValueError, match="new key"):
        verify_keys(**dict(values, archived=[previous]))
    with pytest.raises(InvalidSignature):
        verify_keys(**dict(values, nonce="4"*64))
    with pytest.raises(ValueError, match="proof differs"):
        verify_keys(**dict(values, history=values["history"] | {fingerprint(values["leaf"])}))


@pytest.mark.parametrize("index",range(5))
def test_all_original_keys_excluded(registration,index):
    values, previous = registration
    values["original"][index] = previous
    with pytest.raises(ValueError,match="new key"):
        verify_keys(**values)
