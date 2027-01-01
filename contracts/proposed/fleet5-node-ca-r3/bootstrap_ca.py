"""Issue a pinned first root or issuer from a pre-existing installation grant."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID

from ceremony import ca_certificate, validate_ca

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
from node_bootstrap_issuance import issue_once, pin, read
from node_issuance_authority import append, unlock
from node_transition_approval import TRUST, require, secure


def issue_ca(trust, tenant, key, now, *, root=None, csr=None):
    role = "root" if root is None else "issuer"
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SaintVision node " + role)])
    require((root is None) == (csr is None), "issuer needs both root and request")
    public = key.public_key()
    if root is not None:
        root.verify_directly_issued_by(root)
        validate_ca(root, 1, now)
        require(pin(public) == pin(root.public_key()) and csr.is_signature_valid
                and not csr.extensions and csr.subject == subject, "incorrect issuer request or root key")
        public = csr.public_key()
    return issue_once(trust, tenant, role, public, now,
                      lambda: ca_certificate(subject, public, key, root), chain=root)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--root-key", type=Path, required=True)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--issuer-csr", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        secure(args.output.parent)
        root = x509.load_pem_x509_certificate(read(args.root)) if args.root else None
        csr = x509.load_pem_x509_csr(read(args.issuer_csr)) if args.issuer_csr else None
        key = unlock(args.root_key)
        cert = issue_ca(TRUST, args.tenant, key, datetime.now(timezone.utc), root=root, csr=csr)
        chain = [cert, root] if root else [cert]
        append(args.output, b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain))
    except Exception as exc:
        sys.exit(f"First CA issuance refused ({type(exc).__name__}).")


if __name__ == "__main__":
    main()
