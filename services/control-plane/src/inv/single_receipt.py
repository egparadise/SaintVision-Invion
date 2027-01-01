"""Sign only a committed, consumed issuance plan with the pinned product key."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .errors import DomainError
from .identity import strict_object
from .node_transport import private_key


def read_key(value):
    path = Path(private_key(value))
    if os.name != "nt" and path.stat().st_uid != os.geteuid():
        raise ValueError("Receipt key must belong to the server")
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Ed25519 receipt key required")
    return key


def fingerprint(key):
    return hashlib.sha256(key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def sign(conn, db, row, ref, raw):
    from .single_approval import SINGLE, mode
    key = getattr(db, "receipt_key", None)
    if not key or row["purpose"] != "leaf-issuance":
        raise DomainError("AUTH-0032", "Issuance proof unavailable", 403)
    locked = mode(conn, row["tenant_id"])
    proof = conn.execute("SELECT * FROM inv.single_use_proof(%s,'document',%s)",
                         (row["tenant_id"], ref)).fetchone()
    if (not proof or proof["used_now"] or proof["decision"] != "approve"
            or proof["digest"] != row["sha256"] or proof["use_ref"] != row["sha256"]
            or proof["approval_mode_version"] != row["approval_mode_version"]
            or locked["receipt_spki"] != fingerprint(key)):
        raise DomainError("AUTH-0032", "Committed issuance use and pinned key required", 403)
    try:
        plan = strict_object(raw)
        expires = datetime.fromisoformat(plan["expires"].replace("Z", "+00:00"))
        if (plan["tenant"] != str(row["tenant_id"]) or plan["operation"] != str(row["operation"])
                or plan["approvalMode"] != SINGLE or plan["approvalModeVersion"] != row["approval_mode_version"]
                or plan["epoch"] != db.recovery_epoch or expires.utcoffset() is None
                or expires.utcoffset().total_seconds() != 0):
            raise ValueError()
        slots = ["node" + str(i) for i in range(1, 6)]
        items = {"CP": plan["control"]["spki"], **{n: plan["members"][n]["spki"] for n in slots}}
        if set(plan["members"]) != set(slots) or len(set(items.values())) != 6:
            raise ValueError()
        doc = dict(purpose="saintvision/single-operator-issuance/v1",
                   tenant=plan["tenant"], epoch=plan["epoch"], approvalMode=SINGLE,
                   approvalModeVersion=row["approval_mode_version"], operation=plan["operation"],
                   requestId=str(proof["request_id"]), planSha256=row["sha256"],
                   operatorPersonId=str(proof["operator_person_id"]), decidedAt=utc(proof["decided_at"]),
                   usedAt=utc(proof["used_at"]), expires=utc(min(expires, row["expires_at"])), items=items)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise DomainError("AUTH-0032", "Invalid issuance plan", 403) from None
    canonical = json.dumps(doc, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    sig = key.sign(b"saintvision/single-use-receipt\0" + canonical)
    return dict(receipt=doc, productSignature=base64.b64encode(sig).decode("ascii"))
