"""Validate installed public material, operator-pinned inventory and per-node policy."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json
import sys

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from ceremony import validate_ca
import issuance_gate as gate

ROLES = {"CP", "1", "2", "3", "4", "5"}


def check(chain, leaves, inventory, policies, now):
    if set(leaves)!=ROLES or set(inventory)!=ROLES or set(policies)!=ROLES-{"CP"}:
        raise ValueError("Incomplete fleet")
    if any(len({inventory[role][field] for role in ROLES})!=len(ROLES) for field in ("uri","pin")):
        raise ValueError("Duplicate inventory identity")
    authorities=x509.load_pem_x509_certificates(chain.read_bytes())
    if len(authorities)!=2:
        raise ValueError("Incomplete authority chain")
    issuer,root=authorities
    if gate.spki(issuer.public_key())==gate.spki(root.public_key()):
        raise ValueError("Repeated CA key")
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    for cert,depth in ((issuer,0),(root,1)):
        validate_ca(cert,depth,now)
    if issuer.not_valid_before_utc<root.not_valid_before_utc or issuer.not_valid_after_utc>root.not_valid_after_utc:
        raise ValueError("Issuer exceeds root validity")
    checks=[("CA",cert.not_valid_after_utc,90*24,60*24) for cert in authorities]
    for role,path in sorted(leaves.items()):
        cert=x509.load_pem_x509_certificates(path.read_bytes())[0]
        try:
            cert.verify_directly_issued_by(issuer)
        except (ValueError,InvalidSignature) as exc:
            raise ValueError("Leaf issuer differs") from exc
        if not cert.not_valid_before_utc<=now<cert.not_valid_after_utc:
            raise ValueError("Leaf outside validity")
        san=cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if cert.fingerprint(hashes.SHA256()).hex()!=inventory[role]["pin"]:
            raise ValueError("Leaf pin differs")
        if san.get_values_for_type(x509.UniformResourceIdentifier)!=[inventory[role]["uri"]]:
            raise ValueError("Leaf identity differs")
        checks.append((role,cert.not_valid_after_utc,72,24))
        if role!="CP":
            raw=policies[role].read_bytes()
            if gate.sha(raw)!=inventory[role]["policy"]:
                raise ValueError("Installed policy digest differs")
            policy=json.loads(raw)
            expiry=datetime.fromisoformat(policy["expiresAt"].replace("Z","+00:00"))
            if expiry>cert.not_valid_after_utc:
                raise ValueError("Policy outlives leaf")
            checks.append(("policy-"+role,expiry,72,24))
    result=0
    for label,end,warn,critical in checks:
        hours=(end-now).total_seconds()/3600
        level=2 if hours<=critical else 1 if hours<=warn else 0
        print(label,("OK","WARN","CRITICAL")[level],end.isoformat())
        result=max(result,level)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("inventory","chain"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--leaf",nargs=2,action="append",required=True)
    parser.add_argument("--policy",nargs=2,action="append",default=[])
    parser.add_argument("--policy-expiry",help=argparse.SUPPRESS)
    args=parser.parse_args()
    try:
        leaves={role:Path(path) for role,path in args.leaf}
        policies={role:Path(path) for role,path in args.policy}
        if len(leaves)!=len(args.leaf) or len(policies)!=len(args.policy):
            raise ValueError("Duplicate role")
        if set(leaves)!=ROLES or set(policies)!=ROLES-{"CP"}:
            raise ValueError("Incomplete fleet")
        raw=args.inventory.read_bytes()
        if gate.sha(raw)!=gate.installed("expiry-inventory.sha256").read_text().strip():
            raise ValueError("Installed inventory pin differs")
        inventory=json.loads(raw)
        if gate.sha(args.chain.read_bytes())!=inventory["chain"]:
            raise ValueError("Installed authority differs")
        return check(args.chain,leaves,inventory["roles"],policies,datetime.now(timezone.utc))
    except (InvalidSignature,ValueError,TypeError,KeyError,OSError,IndexError,x509.ExtensionNotFound) as exc:
        print("CRITICAL",type(exc).__name__,str(exc),file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
