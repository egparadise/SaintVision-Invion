"""Cron-compatible public-file check. Exit 0 healthy, 1 renewal due, 2 critical/invalid."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
from cryptography import x509


def check(ca, leaves, policy, now):
    checks=[]
    for c in x509.load_pem_x509_certificates(ca.read_bytes()):
        checks.append(("CA",c.not_valid_after_utc,45*24,30*24))
    if not checks:
        raise ValueError("No CA certificates")
    for file in leaves:
        leaf=x509.load_pem_x509_certificates(file.read_bytes())[0]
        checks.append((file.name,leaf.not_valid_after_utc,72,24))
    checks.append(("policy",policy,24,12))
    result=0
    for name,expiry,warn,critical in checks:
        if expiry.tzinfo is None:
            raise ValueError("Timezone required")
        hours=(expiry-now).total_seconds()/3600
        level=2 if hours<=critical else 1 if hours<=warn else 0
        print(name,("OK","WARN","CRITICAL")[level],expiry.isoformat())
        result=max(result,level)
    return result

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--chain",type=Path,required=True)
    p.add_argument("--leaf",type=Path,action="append",required=True)
    p.add_argument("--policy-expiry",type=datetime.fromisoformat,required=True)
    a=p.parse_args()
    try:
        status=check(a.chain,a.leaf,a.policy_expiry,datetime.now(timezone.utc))
    except (OSError,ValueError,IndexError):
        print("CRITICAL missing or invalid public expiry input")
        status=2
    raise SystemExit(status)
