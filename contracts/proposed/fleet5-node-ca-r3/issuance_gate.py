"""Operator-installed, independently signed, short-lived offline ceremony grant."""
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
import os
import stat
import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

TRUST = Path("/etc/saintvision/node-transition-approval")
DOMAIN = b"saintvision/offline-node-issuance/v1\x00"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def spki(key):
    return sha(key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))


def installed(name):
    path=TRUST/name
    if os.name!="posix" or not path.is_absolute():
        raise ValueError("Protected offline Linux installation required")
    for component in (path,*path.parents):
        info=component.lstat()
        if info.st_uid!=0 or stat.S_ISLNK(info.st_mode) or info.st_mode & 0o022:
            raise ValueError("Insecure issuance approval installation")
    return path


def authorize(action, bindings):
    if not TRUST.is_absolute():
        raise ValueError("Independent trust directory unavailable")
    key=serialization.load_pem_public_key(installed("operator.pub").read_bytes())
    if not isinstance(key,Ed25519PublicKey) or spki(key)!=installed("operator.spki-sha256").read_text().strip():
        raise ValueError("Installed approval key mismatch")
    raw=installed("issuance-grant.json").read_bytes()
    try:
        key.verify(installed("issuance-grant.sig").read_bytes(),DOMAIN+raw)
    except InvalidSignature as exc:
        raise ValueError("Independent issuance signature rejected") from exc
    grant=json.loads(raw)
    for field, expected in (("purpose", DOMAIN[:-1].decode()), ("action", action),
                            ("bindings", bindings), ("activation", "AUTHORIZED"), ("state", "APPROVED")):
        if grant[field] != expected:
            raise ValueError("Independent issuance " + field + " mismatch")
    try:
        reference = str(UUID(grant["approvalRef"]))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid issuance approval reference") from exc
    if reference != grant["approvalRef"]:
        raise ValueError("Invalid issuance approval reference")
    if datetime.fromisoformat(grant["expires"]) <= datetime.now(timezone.utc):
        raise ValueError("Independent issuance approval expired")
    return grant


def authorized_leaf(plan,plan_hash,chain_hash,reservations_hash,slot,public,issuer,root):
    if plan["state"]!="APPROVED" or plan["activation"]!="AUTHORIZED" or not plan.get("approvalRef"):
        raise ValueError("Issuance is on HOLD")
    if plan["newAuthorityPin"]!=chain_hash:
        raise ValueError("Approved plan authority differs")
    if plan["leafMaxSeconds"]!=518400:
        raise ValueError("Approved leaf lifetime exceeds program contract")
    grant=authorize("leaf",dict(plan=plan_hash,chain=chain_hash,reservations=reservations_hash,slot=slot))
    if plan["approvalRef"]!=grant["approvalRef"]:
        raise ValueError("Plan approval reference differs")
    roles=plan["keyPins"]
    deferred=plan.get("deferredEnrollment",[])
    if grant.get("deferredEnrollment",[]) != deferred:
        raise ValueError("Deferred enrollment approval differs")
    if slot in deferred:
        raise ValueError("Deferred device cannot receive a certificate")
    check_key_pins(roles,issuer.public_key(),root.public_key(),deferred)
    if roles[slot]!=spki(public):
        raise ValueError("Issuance role key mismatch")


def check_key_pins(roles,issuer,root,deferred=()):
    required={"root","issuer","login","policy","approval","CP","1","2","3","4","5"}
    if list(deferred) not in ([],["5"]):
        raise ValueError("Invalid deferred enrollment scope")
    active=[pin for role,pin in roles.items() if role not in deferred]
    if (set(roles)!=required or any(roles[r] is not None for r in deferred)
        or len(set(active))!=len(active)
        or any(not isinstance(pin,str) or len(pin)!=64 or any(c not in "0123456789abcdef" for c in pin) for pin in active)
        or roles["issuer"]!=spki(issuer) or roles["root"]!=spki(root)
        or roles["approval"]!=installed("operator.spki-sha256").read_text().strip()):
        raise ValueError("Issuance role key mismatch")
