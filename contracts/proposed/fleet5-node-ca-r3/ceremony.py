"""Offline ceremony helpers. Operate only on explicit files; no deployment or registry access."""
import argparse
import getpass
import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.x509.oid import NameOID


def save(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def create_request(directory, role):
    if directory.exists():
        raise ValueError("Use a new directory on the approved protected medium")
    password = getpass.getpass("New key passphrase: ").encode()
    if len(password) < 16 or password != getpass.getpass("Confirm: ").encode():
        raise ValueError("Passphrases differ or are too short")
    directory.mkdir(mode=0o700)
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SaintVision node " + role)])
    save(directory/"encrypted.key", key.private_bytes(serialization.Encoding.PEM,
         serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(password)))
    if role == "issuer":
        request = x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, None)
        save(directory/"request.pem", request.public_bytes(serialization.Encoding.PEM))
    else:
        save(directory/"root.pem", ca_certificate(name,key.public_key(),key,None).public_bytes(serialization.Encoding.PEM))


def ca_certificate(subject, public, key, root):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    start = now - timedelta(seconds=30)
    end = start + timedelta(days=365)
    if root is not None:
        end = min(end, root.not_valid_after_utc)
        if not root.not_valid_before_utc <= now or end-now < timedelta(days=45):
            raise ValueError("Root outside issuance window")
    return (x509.CertificateBuilder().subject_name(subject).issuer_name(root.subject if root else subject)
        .public_key(public).serial_number(x509.random_serial_number()).not_valid_before(start)
        .not_valid_after(end).add_extension(x509.BasicConstraints(True,0 if root else 1),True)
        .add_extension(x509.KeyUsage(False,False,False,False,False,True,True,None,None),True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public),False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),False)
        .sign(key,None))


def validate_ca(cert, depth, now):
    constraints = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage)
    if not (
        isinstance(cert.public_key(), Ed25519PublicKey)
        and constraints.critical and constraints.value == x509.BasicConstraints(True, depth)
        and usage.critical and usage.value.key_cert_sign and usage.value.crl_sign
        and cert.not_valid_before_utc <= now < cert.not_valid_after_utc
        and cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(days=365)
    ):
        raise ValueError("Unexpected CA profile or lifetime")


def sign_issuer(root_dir, request_path, approved_request, approved_root, output):
    pem = serialization.Encoding.PEM
    raw = request_path.read_bytes()
    root = x509.load_pem_x509_certificate((root_dir/"root.pem").read_bytes())
    if hashlib.sha256(raw).hexdigest()!=approved_request or hashlib.sha256(root.public_bytes(serialization.Encoding.DER)).hexdigest()!=approved_root:
        raise ValueError("Approved public inputs differ")
    req = x509.load_pem_x509_csr(raw)
    if not req.is_signature_valid or req.extensions or not isinstance(req.public_key(),Ed25519PublicKey):
        raise ValueError("Unexpected issuer request")
    if req.subject != x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"SaintVision node issuer")]):
        raise ValueError("Unexpected issuer name")
    root.verify_directly_issued_by(root)
    validate_ca(root, 1, datetime.now(timezone.utc))
    key = serialization.load_pem_private_key((root_dir/"encrypted.key").read_bytes(),getpass.getpass("Root passphrase: ").encode())
    if key.public_key().public_bytes_raw()!=root.public_key().public_bytes_raw():
        raise ValueError("Root custody mismatch")
    cert = ca_certificate(req.subject,req.public_key(),key,root)
    save(output,cert.public_bytes(pem)+root.public_bytes(pem))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(dest="action",required=True)
    for role in ("root","issuer"):
        actions.add_parser(role).add_argument("new_directory",type=Path)
    issue=actions.add_parser("sign-issuer")
    issue.add_argument("root_directory",type=Path)
    issue.add_argument("request",type=Path)
    issue.add_argument("approved_request_sha256")
    issue.add_argument("approved_root_der_sha256")
    issue.add_argument("new_public_chain",type=Path)
    args=parser.parse_args()
    if args.action=="sign-issuer":
        sign_issuer(args.root_directory,args.request,args.approved_request_sha256,args.approved_root_der_sha256,args.new_public_chain)
    else:
        create_request(args.new_directory,args.action)

if __name__=="__main__":
    main()
