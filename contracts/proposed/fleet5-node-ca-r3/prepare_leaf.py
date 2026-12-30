"""Prepare one replacement leaf from pinned public history. Never installs a file or updates a channel."""
import issuance_gate as gate
import argparse
import getpass
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from ceremony import save, validate_ca
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]/"tools"))
from lan_pki import csr_public_key, fingerprint, issue, pem


def reservation_set(rows, plan):
    existing = {n["id"] for n in plan["rotation"]} | {plan["unmappedRow"]}
    slots = {row["pc"]:row["ip"] for row in plan["enrollment"]}
    if not isinstance(rows, list) or len(rows) != 2 or {r["pc"] for r in rows} != {1,5}:
        raise ValueError("Both reservations required together")
    for key in ("nodeId","ip","csrSHA256","spkiSHA256"):
        if len({r[key] for r in rows}) != len(rows):
            raise ValueError("Reservation collision")
    for row in rows:
        deferred = str(row["pc"]) in plan.get("deferredEnrollment",[])
        pins = [row[k] for k in ("csrSHA256","spkiSHA256")]
        valid_pins = all(pin is None for pin in pins) if deferred else all(
            isinstance(pin,str) and re.fullmatch("[a-f0-9]{64}",pin) for pin in pins)
        if (row["tenant"] != plan["tenant"] or row["epoch"] != plan["epoch"]
                or row["ip"] != slots[row["pc"]] or row["nodeId"] in existing
                or row["ip"] in {n["ip"] for n in plan["rotation"]}
                or not re.fullmatch(r"nod_[0-9A-HJKMNP-TV-Z]{26}",row["nodeId"])
                or not valid_pins):
            raise ValueError("Invalid reserved identity")
    return {r["pc"]:r for r in rows}


def prepare(args):
    plan_raw = args.plan.read_bytes()
    if hashlib.sha256(plan_raw).hexdigest() != args.approved_plan_sha256:
        raise ValueError("Private plan differs from independently approved digest")
    plan = json.loads(plan_raw)
    if (not isinstance(plan, dict) or plan.get("docId") != "FLEET5-NODE-CA-R3"
            or plan.get("version") != "3.2.0" or any(field in plan for field in ("schema","revision","terminalAuthority"))):
        raise ValueError("Reviewed R3 issuance plan required")
    if plan.get("state") != "APPROVED" or plan.get("activation") != "AUTHORIZED":
        raise ValueError("Issuance is on HOLD")
    cp = args.slot == "CP"
    fresh = args.slot in ("1","5")
    if args.slot in plan.get("deferredEnrollment",[]):
        raise ValueError("Deferred device cannot receive a certificate")
    if fresh:
        if not args.reservation or not args.approved_reservation_sha256:
            raise ValueError("Owner-approved public reservation is required")
        raw = args.reservation.read_bytes()
        if hashlib.sha256(raw).hexdigest() != args.approved_reservation_sha256:
            raise ValueError("Reservation digest differs")
        record = reservation_set(json.loads(raw), plan)[int(args.slot)]
        ip = next(r["ip"] for r in plan["enrollment"] if r["pc"] == int(args.slot))
        node_id = record["nodeId"]
        expected = None
        if (record["tenant"] != plan["tenant"] or record["epoch"] != plan["epoch"]
                or record["pc"] != int(args.slot) or record["ip"] != ip
                or record["csrSHA256"] != hashlib.sha256(args.csr.read_bytes()).hexdigest()
                or not re.fullmatch(r"nod_[0-9A-HJKMNP-TV-Z]{26}",node_id)
                or node_id in {plan["unmappedRow"], *(n["id"] for n in plan["rotation"])}):
            raise ValueError("Reservation does not match the approved fresh slot")
    elif cp:
        node_id = "control-plane"
        expected = plan["previousControl"]
        ip = None
    else:
        entry = next(r for r in plan["rotation"] if r["pc"] == int(args.slot))
        node_id, expected, ip = entry["id"], entry["pin"], entry["ip"]
    subject = "control-plane" if cp else "node/"+node_id
    uri = f'spiffe://saintvision.ai/tenant/{plan["tenant"]}/{subject}/epoch/{plan["epoch"]}'
    public = csr_public_key(args.csr.read_bytes(),node_id)
    if fresh:
        der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if hashlib.sha256(der).hexdigest() != record["spkiSHA256"]:
            raise ValueError("Reserved public key differs")
    if not fresh:
        if args.old_leaf is None:
            raise ValueError("Historical leaf is required")
        old = x509.load_pem_x509_certificate(args.old_leaf.read_bytes())
        if fingerprint(old)!=expected:
            raise ValueError("Historical certificate pin differs")
        if public.public_bytes_raw()!=old.public_key().public_bytes_raw():
            raise ValueError("Historical public key differs")
    chain = args.chain.read_bytes()
    if hashlib.sha256(chain).hexdigest()!=args.approved_chain_sha256:
        raise ValueError("Approved authority differs")
    issuer,root = x509.load_pem_x509_certificates(chain)
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    now=datetime.now(timezone.utc)
    if issuer.not_valid_after_utc > root.not_valid_after_utc or issuer.not_valid_before_utc < root.not_valid_before_utc:
        raise ValueError("Issuer exceeds root validity")
    for cert,depth in [(issuer,0),(root,1)]:
        validate_ca(cert, depth, now)
        if cert.extensions.get_extension_for_class(x509.BasicConstraints).value != x509.BasicConstraints(True,depth):
            raise ValueError("Unexpected CA constraints")
        if not cert.not_valid_before_utc <= now or cert.not_valid_after_utc-now <= timedelta(days=45):
            raise ValueError("Authority outside lifecycle window")
    gate.authorized_leaf(plan,args.approved_plan_sha256,args.approved_chain_sha256,
                         args.approved_reservation_sha256 if fresh else None,args.slot,public,issuer,root)
    key=serialization.load_pem_private_key(args.issuer_key.read_bytes(),getpass.getpass("Issuer passphrase: ").encode())
    if key.public_key().public_bytes_raw()!=issuer.public_key().public_bytes_raw():
        raise ValueError("Issuing key mismatch")
    # Initial CP and replacement leaves must be eligible for normal renewal
    # during this maintenance window. Include the issuer's five-minute backdate.
    lifetime = timedelta(hours=72)
    leaf=issue(key,issuer,public,uri,address=ip,now=now,valid_for=lifetime-timedelta(minutes=5))
    leaf.verify_directly_issued_by(issuer)
    eku=leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    if (ExtendedKeyUsageOID.CLIENT_AUTH if cp else ExtendedKeyUsageOID.SERVER_AUTH) not in eku:
        raise ValueError("Issued leaf usage differs")
    if leaf.not_valid_after_utc-leaf.not_valid_before_utc > lifetime:
        raise ValueError("Issued leaf exceeds its role's validity limit")
    save(args.output,pem(leaf)+pem(issuer))
    print(node_id,fingerprint(leaf),leaf.not_valid_after_utc.isoformat())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot",choices=["CP","1","2","3","4","5"])
    for field in ["csr","chain","issuer_key","output"]:
        parser.add_argument(field,type=Path)
    parser.add_argument("approved_chain_sha256")
    parser.add_argument("--old-leaf",type=Path)
    parser.add_argument("--reservation",type=Path)
    parser.add_argument("--approved-reservation-sha256")
    parser.add_argument("--plan",type=Path,required=True)
    parser.add_argument("--approved-plan-sha256",required=True)
    prepare(parser.parse_args())


if __name__=="__main__":
    main()
