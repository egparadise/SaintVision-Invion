"""Verify the registered requester's detached signature over exact command bytes."""
import re
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import digest, require, secure


def request_message(purpose, raw):
    return purpose.encode("ascii") + b"/request\0" + raw


def verify_request(trust, purpose, raw, person, signature_hex):
    require(str(UUID(person)) == person, "noncanonical requester")
    require(isinstance(signature_hex, str) and re.fullmatch("[0-9a-f]{128}", signature_hex),
            "invalid requester signature encoding")
    directory = secure(trust / "requesters" / person)
    key = serialization.load_pem_public_key(secure(directory / "requester.pub").read_bytes())
    require(isinstance(key, Ed25519PublicKey), "registered requester must use Ed25519")
    fingerprint = digest(key.public_bytes(serialization.Encoding.DER,
                                          serialization.PublicFormat.SubjectPublicKeyInfo))
    require(secure(directory / "requester.spki-sha256").read_text("ascii").strip() == fingerprint,
            "requester key differs from installed pin")
    key.verify(bytes.fromhex(signature_hex), request_message(purpose, raw))
    return fingerprint
