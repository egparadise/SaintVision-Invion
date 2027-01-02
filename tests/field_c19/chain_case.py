"""One synthetic founding paper with its chain, for NB-270a and NB-270b."""
import datetime
import hashlib
import json

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.x509.oid import NameOID

TENANT = "12345678-1234-4234-8234-123456789012"
sha = lambda raw: hashlib.sha256(raw).hexdigest()


def made(days=30, backwards=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    usage = dict(digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False)
    keys, certs = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)], []
    names = [x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)]) for n in ("root", "issuing")]
    for n in range(2):
        certs.append(x509.CertificateBuilder().subject_name(names[n]).issuer_name(names[0]).public_key(keys[n].public_key()).serial_number(x509.random_serial_number())
                     .not_valid_before(now - datetime.timedelta(days=60)).not_valid_after(now + datetime.timedelta(days=days))
                     .add_extension(x509.BasicConstraints(ca=True, path_length=1 - n), critical=True).add_extension(x509.KeyUsage(**usage), critical=True).sign(keys[0], SHA256()))
    order = certs if backwards else certs[::-1]
    return b"".join(c.public_bytes(ser.Encoding.PEM) for c in order)


def paper(ca, tenant=TENANT):
    return json.dumps(dict(tenant=tenant, caDigest=sha(ca)), sort_keys=True, separators=(",", ":")).encode()
