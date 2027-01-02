"""Check the PC4 permit against the request independently confirmed at PC5."""
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from node_transition_approval import digest, require
import node_finalization_release as release
from node_first_release_signing import review


def match(request, expected, scope, raw, signature, pem, pin):
    """The PC5 side uses the independently confirmed request and pinned public key."""
    grant, signed, _ = review(request, expected)
    release.validate_scope(scope)
    require(grant["purpose"] == release.PURPOSE and signed == raw, "wrong signed body")
    release.check_terms(grant, scope)
    key = ser.load_pem_public_key(pem)
    require(isinstance(key, Ed25519PublicKey) and digest(key.public_bytes(
        ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo)) == pin, "wrong operator")
    key.verify(signature,release.PURPOSE.encode("ascii")+b"\0"+raw)
    return grant["nonce"]
