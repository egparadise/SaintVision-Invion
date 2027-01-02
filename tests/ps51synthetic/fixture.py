"""Synthetic renewals signed with throwaway keys, in the file format of the product. No real value.
usage: fixture.py OUT SLOT   -> OUT/trust, OUT/plans/CASE/BATCH/..., OUT/cases.txt (case batch)"""
from base64 import b64encode
from datetime import timedelta
import json
from pathlib import Path
import shutil
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import node_offline_renewal as r

SLOTS = ["node1", "node2", "node3", "node4", "node5"]
ID = dict(zip(SLOTS, ["nod_" + c * 26 for c in "12345"]))
NOW = r.now().replace(microsecond=0)
new = Ed25519PrivateKey.generate


def name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def authority(text, depth, parent=None):
    key = new()
    cert = (x509.CertificateBuilder().subject_name(name(text)).issuer_name(parent[1].subject if parent else name(text))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(NOW - timedelta(days=2)).not_valid_after(NOW + timedelta(days=30))
            .add_extension(x509.BasicConstraints(True, depth), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), True)
            .sign(parent[0] if parent else key, None))
    return key, cert


ROOT = authority("trial root", 1)
CA_KEY, CA_CERT = authority("trial issuer", 0, ROOT)
CHAIN = r.pem(CA_CERT) + r.pem(ROOT[1])
CP, OWNER, KEYS = new(), new(), {slot: new() for slot in SLOTS}
TENANT, EPOCH = str(uuid4()), str(uuid4())


def old_leaf(b, slot, key, created):
    cert = (x509.CertificateBuilder().subject_name(r.SUBJECT).issuer_name(CA_CERT.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(created - timedelta(hours=20)).not_valid_after(created + timedelta(hours=24)))
    for ext, critical in r.profile(b, slot, key.public_key(), CA_CERT):
        cert = cert.add_extension(ext, critical)
    return r.pem(cert.sign(CA_KEY, None)).decode()


def renewal(created=None, life=3600 * 2, owner=OWNER, tenant=TENANT, epoch=EPOCH, address="10.0.0.", assembled=None, mode=r.ONE, slots=SLOTS, ids=ID, overlap=3600):
    """request -> confirmation -> leaves, all by the product's own functions."""
    created = created or NOW - timedelta(minutes=3)
    policy = {s: json.dumps({"version": 1, "node": ids[s]}).encode() for s in slots}
    b = dict(tenant=tenant, epoch=epoch, operation=str(uuid4()), purpose=r.PURPOSE, approvalMode=mode,
             approvalModeVersion=1, requester=None if mode == r.ONE else str(uuid4()), caDigest=r.digest(CHAIN), created=r.stamp(created),
             expires=r.stamp(created + timedelta(seconds=life)), leafSeconds=172800, overlapSeconds=overlap, safetyHours=48, nodes={})
    b["control"] = old_leaf(b, "CP", CP, created)
    for i, s in enumerate(slots, 1):
        csr = x509.CertificateSigningRequestBuilder().subject_name(name(ids[s])).sign(KEYS[s], None).public_bytes(ser.Encoding.PEM)
        row = b["nodes"][ids[s]] = dict(channel=1, address=address + str(i), policy=r.digest(policy[s]), policyVersion=1, csr=b64encode(csr).decode())
        row["current"] = old_leaf(b, ids[s], KEYS[s], created)
    b["serials"] = r.serials(b)
    raw = r.canonical(dict(request=b, source=r.sign(r.SOURCE, b, CP)))
    confirmed = created + timedelta(seconds=70)
    ack = r.confirmation(b, raw, confirmed)
    proof = r.canonical(dict(confirmation=ack, signature=r.sign(r.CONFIRM, ack, owner)))
    issued = confirmed + timedelta(seconds=5)
    _, _, current = r.validate(raw, CHAIN, issued)
    leaves = {s: r.issue(b, s, c.public_key(), CA_CERT, CA_KEY, issued) for s, c in current.items()}
    response = r.canonical(dict(requestHash=r.digest(raw), leaves=leaves))
    return dict(b=b, raw=raw, proof=proof, response=response, current=current, policy=policy, slots=slots, ids=ids, made=assembled or issued + timedelta(seconds=5))


