"""Check the complete installed fleet against the operator-owned public inventory."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json

from cryptography import x509
from cryptography.hazmat.primitives import hashes

ROLES = {"CP", "1", "2", "3", "4", "5"}


def check(chain, leaves, inventory, policy_expiry, now):
    if set(leaves) != ROLES or set(inventory) != ROLES:
        raise ValueError("Incomplete fleet")
    wanted = [inventory[role]["uri"] for role in ROLES]
    pins = [inventory[role]["pin"] for role in ROLES]
    if len(set(wanted)) != len(ROLES) or len(set(pins)) != len(ROLES):
        raise ValueError("Duplicate inventory identity")
    authorities = x509.load_pem_x509_certificates(chain.read_bytes())
    if len(authorities) != 2:
        raise ValueError("Incomplete authority chain")
    checks = [("CA", cert.not_valid_after_utc, 45*24, 30*24) for cert in authorities]
    for role, path in leaves.items():
        cert = x509.load_pem_x509_certificates(path.read_bytes())[0]
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (cert.fingerprint(hashes.SHA256()).hex() != inventory[role]["pin"]
                or san.get_values_for_type(x509.UniformResourceIdentifier) != [inventory[role]["uri"]]):
            raise ValueError("Fleet identity mismatch")
        checks.append((role, cert.not_valid_after_utc, 72, 24))
    checks.append(("policy", policy_expiry, 24, 12))
    result = 0
    for label, expiry, warn, critical in checks:
        hours = (expiry-now).total_seconds()/3600
        level = 2 if hours <= critical else 1 if hours <= warn else 0
        print(label, ("OK","WARN","CRITICAL")[level], expiry.isoformat())
        result = max(result, level)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--leaf", nargs=2, action="append", required=True, metavar=("ROLE","PEM"))
    parser.add_argument("--policy-expiry", type=lambda s: datetime.fromisoformat(s.replace("Z","+00:00")), required=True)
    args = parser.parse_args()
    try:
        leaves = {role:Path(path) for role, path in args.leaf}
        if len(leaves) != len(args.leaf):
            raise ValueError("Duplicate role")
        return check(args.chain, leaves, json.loads(args.inventory.read_bytes()),
                     args.policy_expiry, datetime.now(timezone.utc))
    except (ValueError, TypeError, KeyError, OSError, IndexError, x509.ExtensionNotFound):
        print("CRITICAL missing or invalid public expiry input")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
