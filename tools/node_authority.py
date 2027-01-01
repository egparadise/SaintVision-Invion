"""Document authority at the installation boundary. Prior use is never a fresh grant."""
import hashlib
import json
from uuid import UUID

TWO = "independent-two"
SINGLE = "single-operator"
BASE = "saintvision/node-fleet-founding/v1"
PURPOSES = {
    BASE: "founding-begin", BASE+"/cancel": "founding-cancel", BASE+"/succeed": "founding-succeed",
    "saintvision/node-fleet-founding/issuance/v1": "leaf-issuance",
    **{"saintvision/renewal-revoked-"+s+"/v1": "node-departure" for s in ("install","switched","abort")},
    **{"saintvision/device-permanent-failure/"+s: "node-withdrawal" for s in ("v2","v3")},
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def canonical(doc):
    return json.dumps(doc,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()


def identity(doc, raw, purpose):
    require(isinstance(raw,bytes) and 0 < len(raw) <= 65536 and canonical(doc) == raw
            and PURPOSES[doc["purpose"]] == purpose, "document or purpose differs")
    op = doc["authorization" if purpose in ("node-departure","node-withdrawal") else "operation"]
    require(str(UUID(op)) == op and str(UUID(doc["tenant"])) == doc["tenant"], "invalid document scope")
    mode, version = doc["approvalMode"], doc["approvalModeVersion"]
    require(mode in (TWO,SINGLE) and type(version) is int and 0 <= version < 2**63, "invalid mode version")
    checksum = hashlib.sha256(raw).hexdigest()
    return doc["tenant"],op,checksum,checksum if purpose == "leaf-issuance" else op


def lock_mode(conn, tenant):
    require(not conn.autocommit or conn.info.transaction_status.name == "INTRANS", "transaction required")
    row, = conn.execute("SELECT mode,version FROM inv.lock_approval_mode(%s)",(tenant,)).fetchall()
    require(row[0] in (TWO,SINGLE) and type(row[1]) is int and row[1] >= int(row[0]==SINGLE),
            "unknown approval mode")
    return row


def require_two(conn, tenant):
    require(lock_mode(conn,tenant)[0] == TWO, "operation requires independent approval")


def verify_authority(plan, raw, signatures, trust):
    purpose = PURPOSES[plan["purpose"]]
    identity(plan,raw,purpose)
    if plan["approvalMode"] == TWO:
        from node_founding_approval import verify_independent
        return verify_independent(plan,raw,signatures,trust)
    require(purpose == "leaf-issuance" and (plan["approvalModeVersion"] == 0) == (plan["renewal"] is None),
            "offline authorization restricted to issuance")
    from node_issuance_authority import verify_issuance
    return verify_issuance(plan,raw,signatures,trust)


def verify_document_use(conn, doc, raw, purpose, *, current=False):
    tenant,op,checksum,use_ref = identity(doc,raw,purpose)
    require(doc["approvalMode"] == SINGLE and doc["approvalModeVersion"] > 0, "missing single approval")
    row, = conn.execute("""SELECT digest,approval_mode_version,decision,use_ref,used_now
        FROM inv.single_use_proof(%s,'document',%s)""",(tenant,purpose+"/"+op)).fetchall()
    require(row[:4] == (checksum,doc["approvalModeVersion"],"approve",use_ref)
            and (not current or row[4] is True), "document use differs")


def authorize_operation(conn, doc, raw, signatures, trust, purpose, current_kill):
    tenant,op,checksum,use_ref = identity(doc,raw,purpose)
    require(lock_mode(conn,tenant) == (doc["approvalMode"],doc["approvalModeVersion"]), "approval mode changed")
    if purpose.startswith("founding-"):
        require(current_kill and current_kill == doc["kill"], "current kill required")
    else:
        require(current_kill is None, "unexpected kill")
    if doc["approvalMode"] == TWO:
        require(purpose.startswith("founding-"), "use the original independent verifier")
        return verify_authority(doc,raw,signatures,trust)
    require(signatures in (None,b"{}"), "unexpected offline proof")
    result, = conn.execute("""SELECT approval_mode_version FROM
        inv.consume_single_document(%s,%s,%s,%s,%s)""",(tenant,purpose,op,checksum,use_ref)).fetchall()
    require(result == (doc["approvalModeVersion"],), "consumed mode differs")
    verify_document_use(conn,doc,raw,purpose,current=True)
    return set()
