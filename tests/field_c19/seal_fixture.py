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
