"""Offline verification of consumed issuance plans. No DB or client-supplied trust roots."""
from base64 import b64decode, b64encode
from datetime import timezone
import json
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from node_overlap_authorization import public_key as linux_public_key, utc, uuid_text
from node_overlap_recovery import canonical
from node_transition_approval import digest, require, secure, unique

PURPOSE = "saintvision/single-operator-issuance/v1"
PLAN = "saintvision/node-fleet-founding/issuance/v1"
PRODUCT = b"saintvision/single-use-receipt\0"
TRANSFER = b"saintvision/single-transfer\0"
SLOTS = {"CP", *(f"node{i}" for i in range(1, 6))}


def parse(raw):
    require(isinstance(raw, bytes) and len(raw) <= 65536, "invalid evidence size")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(doc, dict) and canonical(doc) == raw, "noncanonical evidence")
    return doc


def stamp(time):
    require(time.tzinfo is not None, "explicit time zone required")
    return time.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def receipt(plan, raw, *, request_id, operator_person_id, decided_at, used_at, expires):
    """Called by the product with timestamps and identities from the committed use."""
    require(plan["purpose"] == PLAN and canonical(plan) == raw and plan["renewal"] is not None
            and plan["approvalMode"] == "single-operator"
            and type(plan["approvalModeVersion"]) is int and plan["approvalModeVersion"] > 0,
            "single-operator full issuance required")
    for value in (request_id, operator_person_id, plan["operation"], plan["tenant"], plan["epoch"]):
        uuid_text(value)
    require(decided_at <= used_at < expires <= utc(plan["expires"]), "invalid receipt times")
    items = {k: v["spki"] for k, v in plan["members"].items()}
    require(set(items) == SLOTS - {"CP"}, "five receipt slots required")
    items["CP"] = plan["control"]["spki"]
    scope = {k: plan[k] for k in ("tenant", "epoch", "operation", "approvalMode", "approvalModeVersion")}
    return dict(scope, purpose=PURPOSE, requestId=request_id, planSha256=digest(raw),
                operatorPersonId=operator_person_id, decidedAt=stamp(decided_at), usedAt=stamp(used_at),
                expires=stamp(expires), items=items)


def sign(domain, doc, key):
    require(isinstance(key, Ed25519PrivateKey), "unexpected signing key")
    return b64encode(key.sign(domain + canonical(doc))).decode("ascii")


def sign_receipt(doc, key):
    return dict(receipt=doc, productSignature=sign(PRODUCT, doc, key))


def public_key(directory, name, pin):
    if os.name != "nt":
        return linux_public_key(directory, name, pin)
    from cryptography.hazmat.primitives import serialization
    from node_bootstrap_issuance import pin as fingerprint
    from node_bootstrap_windows import secure as windows_secure
    key = serialization.load_pem_public_key(windows_secure(directory / name).read_bytes())
    value = fingerprint(key)
    require(windows_secure(directory / pin).read_text("ascii").strip() == value, "wrong PC5 key")
    return key, value


def verify(trust, role, signature, message):
    key, pin = public_key(trust / "issuance", role + ".pub", role + ".spki-sha256")
    raw = b64decode(signature, validate=True)
    require(b64encode(raw).decode("ascii") == signature, "noncanonical signature")
    try:
        key.verify(raw, message)
    except InvalidSignature as exc:
        raise ValueError("invalid issuance signature") from exc
    return pin


def _product(plan, raw, proof, trust):
    doc = proof["receipt"]
    expected = receipt(plan, raw, request_id=doc["requestId"], operator_person_id=doc["operatorPersonId"],
                       decided_at=utc(doc["decidedAt"]), used_at=utc(doc["usedAt"]), expires=utc(doc["expires"]))
    require(canonical(doc) == canonical(expected), "receipt differs from plan")
    return verify(trust, "product", proof["productSignature"], PRODUCT + canonical(doc))


def transfer(plan, raw, proof, key, trust):
    require(set(proof) == {"receipt", "productSignature"}, "product proof required")
    _product(plan, raw, proof, trust)
    signatures = canonical(dict(proof, transferSignature=sign(TRANSFER, proof["receipt"], key)))
    verify_issuance(plan, raw, signatures, trust)
    return signatures


def verify_issuance(plan, raw, signatures, trust):
    require(plan["purpose"] == PLAN and canonical(plan) == raw and plan["approvalMode"] == "single-operator",
            "unexpected issuance plan")
    proof = parse(signatures)
    if plan["renewal"] is None:
        from node_bootstrap_issuance import verify_control
        require(set(proof) == {"bootstrap"}, "only bootstrap authority permitted")
        return {verify_control(plan, raw, proof["bootstrap"], trust)}
    require(set(proof) == {"receipt", "productSignature", "transferSignature"}, "both signatures required")
    product = _product(plan, raw, proof, trust)
    other = verify(trust, "transfer", proof["transferSignature"], TRANSFER + canonical(proof["receipt"]))
    _, owner = public_key(trust / "issuance", "bootstrap.pub", "bootstrap.spki-sha256")
    require(len({owner, product, other}) == 3, "bootstrap, receipt and transfer keys must differ")
    return {product, other}


def append(path, data):
    """A reservation remains spent even if writing or signing later fails."""
    if os.name == "nt":
        from node_bootstrap_windows import secure as check
    else:
        check = secure
    check(path.parent)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name == "posix":
        fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def reserve(trust, raw, slot):
    require(slot in SLOTS, "unknown issuance slot")
    name = digest(raw) + "-" + slot
    append(trust / "issuance" / "spent" / name, canonical(dict(planSha256=digest(raw), slot=slot)))


def unlock(path):
    import getpass
    import sys
    import warnings
    from cryptography.hazmat.primitives import serialization

    require(sys.stdin.isatty(), "interactive terminal required")
    if os.name == "nt":
        from node_bootstrap_windows import secure as check
        require(check(path).is_file(), "private key required")
    else:
        require(secure(path).is_file() and not path.stat().st_mode & 0o077, "private key required")
    data = path.read_bytes()
    require(data.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"), "encrypted PKCS8 required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Key passphrase: ").encode()
    key = serialization.load_pem_private_key(data, password)
    require(isinstance(key, Ed25519PrivateKey), "Ed25519 key required")
    return key


def close_bootstrap(conn, tenant, closed_by, trust):
    """Caller owns the DB transaction. A DB rollback never unlocks the offline ledger."""
    from node_bootstrap_exchange import verify_closure
    require(not conn.autocommit or conn.info.transaction_status.name == "INTRANS",
            "bootstrap closure requires a transaction")
    tenant = str(tenant)
    plan, ledger_hash = verify_closure(trust, tenant)
    row = conn.execute("SELECT system_identifier::text AS cluster, current_database() AS db "
                       "FROM pg_control_system()").fetchone()
    identity = (row["cluster"], row["db"]) if isinstance(row, dict) else tuple(row)
    require(identity == (plan["systemIdentifier"], plan["database"]), "wrong bootstrap database")
    row = conn.execute("SELECT epoch::text AS epoch FROM inv.control_epoch WHERE singleton FOR SHARE").fetchone()
    require(row is not None and (row["epoch"] if isinstance(row, dict) else row[0]) == plan["epoch"],
            "bootstrap epoch missing or changed")
    plan_hash = digest(canonical(plan))
    row = conn.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,%s) AS closed_at",
                       (tenant, plan_hash, ledger_hash, closed_by)).fetchone()
    return dict(planSha256=plan_hash, ledgerSha256=ledger_hash,
                closedAt=stamp(row["closed_at"] if isinstance(row, dict) else row[0]))
