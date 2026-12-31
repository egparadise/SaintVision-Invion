"""Device-local replacement CSR and proof, with no private-key import interface."""
if __name__ == "__main__":
    raise SystemExit("Replacing a withdrawn device is not supported in this release. "
                       "Keep the slot vacant and continue operating with the remaining nodes. "
                       "Replacement is planned for the next release. Nothing was changed.")

import os

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from lan_pki import csr_public_key, fingerprint
from node_transition_approval import NODE, HEX, require, secure

DOMAIN = b"saintvision/device-replacement-possession/v1\0"


def challenge(node, nonce):
    require(NODE.fullmatch(node) and HEX.fullmatch(nonce) and int(nonce,16)!=0,
            "fresh registration nonce and identity required")
    return DOMAIN + node.encode("ascii") + b"\0" + bytes.fromhex(nonce)


def generate(directory, node, nonce):
    payload = challenge(node, nonce)
    secure(directory.parent)
    directory.mkdir(mode=0o700)
    key = Ed25519PrivateKey.generate()
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node)])).sign(key, None)
    for name, data in (
        ("node-key.pem", key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption())),
        ("node.csr", csr.public_bytes(serialization.Encoding.PEM)),
        ("possession.sig", key.sign(payload)),
    ):
        fd = os.open(directory/name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    for target in (directory, directory.parent):
        fd = os.open(target, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def verify_keys(node, nonce, csr, proof, leaf, original, history, archived):
    """Compare all committed keys and each available historical public certificate."""
    key = csr_public_key(csr, node)
    key.verify(proof, challenge(node, nonce))
    public = key.public_bytes_raw()
    require(len(original)==5 and len({fingerprint(c) for c in original})==5, "five committed certificates required")
    require(leaf.public_key().public_bytes_raw()==public and fingerprint(leaf) not in history,
            "replacement certificate or proof differs")
    known = {fingerprint(c): c for c in original}
    require(set(known)<=history, "committed certificate absent from channel history")
    for cert in archived:
        known[fingerprint(cert)] = cert
    require(all(cert.public_key().public_bytes_raw()!=public for cert in known.values()),
            "replacement requires a new key")
    return len(history - set(known))


def archived_certificates(directory, history):
    if not directory.exists() and not directory.is_symlink():
        return []
    result = []
    for name in sorted(history):
        path = secure(directory)/(name+".pem")
        if path.exists() or path.is_symlink():
            cert = x509.load_pem_x509_certificate(secure(path).read_bytes())
            require(fingerprint(cert)==name, "historical certificate filename differs")
            result.append(cert)
    return result
