"""Synthetic renewal papers for NB-273a, NB-273b, NB-274 and NB-275: real product signatures, no live key."""
from base64 import b64encode
from datetime import timedelta
import os
from pathlib import Path
import sys
from uuid import uuid4

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / p) for p in ("tools", "deploy/lan", "contracts/proposed/fleet5-node-ca-r3")]
import node_offline_renewal as r  # noqa: E402  first: it also opens deploy/lan
import lan_pki  # noqa: E402
from rehearse import authority  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import serialization as ser  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

TENANT, EPOCH = "12345678-1234-4234-8234-123456789012", "12345678-1234-4234-8234-123456789013"


class Fleet:
    """One CA, one server and five nodes whose certificates have a day left."""
    def __init__(self):
        root = authority("root", 30)
        self.issuer = authority("issuer", 14, root)
        self.ca = r.pem(self.issuer[1]) + r.pem(root[1])
        self.owner, self.cp = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        self.keys = {"nod_" + str(i) * 26: Ed25519PrivateKey.generate() for i in range(1, 6)}

    def request(self, channel=1, age=2):
        at = r.now().replace(microsecond=0)
        b = dict(tenant=TENANT, epoch=EPOCH, operation=str(uuid4()), purpose=r.PURPOSE, approvalMode=r.ONE, approvalModeVersion=1,
                 requester=None, caDigest=r.digest(self.ca), created=r.stamp(at - timedelta(minutes=age)), expires=r.stamp(at + timedelta(hours=3)),
                 leafSeconds=518400, overlapSeconds=14400, safetyHours=48, nodes={})

        def current(key, slot, address=None):
            uri = r.identity(b, slot)[0][0].value
            return r.pem(lan_pki.issue(*self.issuer, key.public_key(), uri, address=address, valid_for=timedelta(hours=24))).decode()
        b["control"] = current(self.cp, "CP")
        for i, (slot, key) in enumerate(self.keys.items(), 1):
            csr = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, slot)])).sign(key, None)
            row = b["nodes"][slot] = dict(channel=channel, address=f"10.0.0.{i}", policy="d" * 64, policyVersion=1, csr=b64encode(csr.public_bytes(ser.Encoding.PEM)).decode())
            row["current"] = current(key, slot, row["address"])
        b["serials"] = r.serials(b)
        return b["operation"], r.canonical(dict(request=b, source=r.sign(r.SOURCE, b, self.cp))), r.inventory(b)

    def approve(self, raw):
        b = r.parse(raw)["request"]
        said = r.confirmation(b, raw, r.now())
        return r.canonical(dict(confirmation=said, signature=r.sign(r.CONFIRM, said, self.owner)))

    def public(self, issuance):
        (issuance / "bootstrap.pub").write_bytes(self.owner.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
        (issuance / "bootstrap.spki-sha256").write_text(r.pin(self.owner.public_key()))


def locked(key, phrase):
    return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(phrase.encode()))


def phrase():
    return "synthetic " + os.urandom(12).hex()
