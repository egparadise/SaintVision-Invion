"""Issue one founding leaf offline from the installed five-device authorization."""
import argparse
from datetime import datetime, timedelta, timezone
import getpass
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

if __package__:
    from . import issuance_gate as gate
else:
    import issuance_gate as gate

from lan_pki import csr_public_key, fingerprint, issue, pem
from node_transition_approval import TRUST, digest, require, secure


def authority(chain, forbidden, now):
    issuer, root = x509.load_pem_x509_certificates(chain)
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    require(issuer.not_valid_before_utc >= root.not_valid_before_utc
            and issuer.not_valid_after_utc <= root.not_valid_after_utc, "issuer exceeds root validity")
    keys = gate.pins([gate.spki(cert.public_key()) for cert in (issuer, root)])
    require(keys.isdisjoint(forbidden), "reused founding CA key")
    for depth, cert in enumerate((issuer, root)):
        constraints = cert.extensions.get_extension_for_class(x509.BasicConstraints)
        usage = cert.extensions.get_extension_for_class(x509.KeyUsage)
        require(isinstance(cert.public_key(), Ed25519PublicKey)
                and constraints.critical and constraints.value == x509.BasicConstraints(True, depth)
                and usage.critical and usage.value.key_cert_sign and usage.value.crl_sign
                and cert.not_valid_before_utc <= now
                and cert.not_valid_after_utc - now > timedelta(days=45)
                and cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(days=365),
                "unexpected founding CA profile or lifetime")
    return issuer


def check(slot, csr, chain, raw, signatures, trust, now, *, initial_01b=False):
    require(not initial_01b or slot == "CP", "01b authorizes only the temporary control leaf")
    plan, forbidden, times = gate.verified_roles(raw, signatures, trust, now, initial_01b=initial_01b)
    require(slot in gate.SLOTS | {"CP"}, "invalid founding slot")
    require(digest(chain) == plan["caDigest"], "founding authority differs")
    issuer = authority(chain, forbidden, now)
    cp = slot == "CP"
    role = plan["control"] if cp else plan["members"][slot]
    identity = "control-plane" if cp else role["id"]
    public = csr_public_key(csr, identity)
    require(digest(csr) == role["csr"] and gate.spki(public) == role["spki"],
            "founding CSR or key differs")
    subject = identity if cp else "node/" + identity
    uri = f'spiffe://saintvision.ai/tenant/{plan["tenant"]}/{subject}/epoch/{plan["epoch"]}'
    address = None if cp else urlsplit(role["endpoint"]).hostname
    expiry = now.replace(microsecond=0) + gate.LIFETIME - gate.BACKDATE if initial_01b else times[slot]
    return issuer, public, uri, address, plan["use01b"]["leaves"], expiry


def issue_checked(key, slot, csr, chain, raw, signatures, trust, now, *, initial_01b=False):
    issuer, public, uri, address, used, expiry = check(
        slot, csr, chain, raw, signatures, trust, now, initial_01b=initial_01b)
    require(isinstance(key, Ed25519PrivateKey) and gate.spki(key.public_key()) == gate.spki(issuer.public_key()),
            "founding issuer key mismatch")

    def make():
        if plan["approvalMode"] == "single-operator" and initial_01b:
            from node_bootstrap_exchange import clock
            check(slot, csr, chain, raw, signatures, trust, clock(), initial_01b=True)
        return issue(key, issuer, public, uri, address=address, now=now, valid_for=expiry - now)

    plan = gate.document(raw, gate.FIELDS)
    if plan["approvalMode"] == "single-operator" and initial_01b:
        from node_bootstrap_issuance import issue_once
        leaf = issue_once(trust, plan["tenant"], slot, public, now, make,
                          chain=x509.load_pem_x509_certificates(chain), founding=plan)
    else:
        if plan["approvalMode"] == "single-operator":
            from node_issuance_authority import reserve
            reserve(trust, raw, slot)
        leaf = make()
    leaf.verify_directly_issued_by(issuer)
    require(fingerprint(leaf) not in used and leaf.not_valid_after_utc == expiry
            and leaf.not_valid_after_utc - leaf.not_valid_before_utc <= gate.LIFETIME,
            "reused or overlong founding leaf")
    return pem(leaf) + pem(issuer)


def prepare(args):
    home = gate.directory(TRUST, args.operation)
    raw = gate.read(home / "plan.json")
    signatures = gate.read(home / "plan-signatures.json")
    require(gate.document(raw, gate.FIELDS)["operation"] == args.operation, "wrong installed operation")
    inputs = (args.slot, gate.read(args.csr), gate.read(args.chain), raw, signatures, TRUST)
    check(*inputs, datetime.now(timezone.utc), initial_01b=args.initial_01b)
    secure(args.output.parent)
    if gate.document(raw, gate.FIELDS)["approvalMode"] == "single-operator":
        from node_issuance_authority import unlock
        key = unlock(args.issuer_key)
    else:
        password = getpass.getpass("Issuer passphrase: ").encode()
        key = serialization.load_pem_private_key(gate.read(args.issuer_key), password)
    # A changed approval or use ledger during the prompt must block issuance.
    data = issue_checked(key, *inputs, datetime.now(timezone.utc), initial_01b=args.initial_01b)
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("slot", choices=["CP", *sorted(gate.SLOTS)])
    parser.add_argument("--operation", required=True)
    parser.add_argument("--initial-01b", action="store_true")
    for field in ("csr", "chain", "issuer-key", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args()
    try:
        prepare(args)
    except Exception as exc:
        sys.exit(f"Founding issuance refused ({type(exc).__name__}).")
    print("Founding leaf issued.")


if __name__ == "__main__":
    main()
