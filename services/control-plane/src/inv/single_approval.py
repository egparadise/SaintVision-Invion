"""Approval authority is the tenant barrier and the migration's guarded functions.

The ordinary login is never added to the dedicated client's verifier. The
challenge nonce is carried only in the login response and the signed token.
"""
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timezone
from uuid import UUID, uuid4

from .contracts import validate_contract
from .errors import DomainError

SINGLE = "single-operator"
TWO = "independent-two"
CLIENT = "sv-approval"


def configure(db, options, origins):
    if not isinstance(options, dict) or set(options) - {"portalOrigin", "receiptKeyFile"}:
        raise ValueError("Invalid approval login settings")
    origin = options.get("portalOrigin")
    if not isinstance(origin, str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", origin) or origin not in origins:
        raise ValueError("An allowed HTTPS portal origin is required")
    db.approval_origin = origin
    if "receiptKeyFile" in options:
        from .single_receipt import read_key
        db.receipt_key = read_key(options["receiptKeyFile"])


def uuid_value(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise DomainError("VAL-0003", "Canonical UUID required", 422)


def mode(conn, tenant):
    row = conn.execute("SELECT * FROM inv.lock_approval_mode(%s)", (tenant,)).fetchone()
    if not row or row["mode"] not in (TWO, SINGLE):
        raise DomainError("AUTH-0031", "Approval mode unavailable", 503)
    return row


def check(conn, row):
    locked = mode(conn, row["tenant_id"])
    if (row["approval_mode"], row["approval_mode_version"]) != (locked["mode"], locked["version"]):
        raise DomainError("AUTH-0083", "Approval mode changed", 409)
    return locked


def single(row):
    return row.get("approval_mode") == SINGLE


def open_request(conn, row, kind, ref):
    if single(row):
        conn.execute("SELECT * FROM inv.open_single_request(%s,%s,%s)",
                     (row["tenant_id"], kind, str(ref))).fetchone()


def request(conn, row, kind, ref):
    item = conn.execute(
        """SELECT r.*,d.decision,d.self_requested,d.decided_at FROM inv.single_requests r
           LEFT JOIN inv.single_decisions d USING(tenant_id,request_id)
           WHERE r.tenant_id=%s AND r.kind=%s AND r.ref=%s""",
        (row["tenant_id"], kind, str(ref))).fetchone()
    if not item or item["approval_mode_version"] != row["approval_mode_version"] or item["digest"] != (
            row["action_digest"] if kind == "run" else row["sha256"] if kind == "document" else row["content_digest"]):
        raise DomainError("AUTH-0032", "Approval binding unavailable", 403)
    return item


def fields(conn, row, kind, ref):
    if "approval_mode" not in row:
        return {}
    result = dict(approvalMode=row["approval_mode"], approvalModeVersion=row["approval_mode_version"])
    if single(row):
        r = request(conn, row, kind, ref)
        result.update(requestId=str(r["request_id"]), risk=r["risk"], notBefore=r["not_before"].isoformat(),
                      operatorDecision=None if not r["decision"] else dict(
                          decision=r["decision"], operatorSubject=r["operator_subject"],
                          selfRequested=r["self_requested"], decidedAt=r["decided_at"].isoformat()))
    return result


def hash_nonce(nonce):
    return hashlib.sha256(nonce.encode()).hexdigest()


def login(db, nonce):
    if not getattr(db, "approval_origin", None):
        raise DomainError("AUTH-0082", "Approval login is not configured", 403)
    return dict(client_id=CLIENT, nonce=nonce, redirect_uri=db.approval_origin+"/approval-callback",
                scope="openid inv.api", prompt="login", max_age=300, response_type="code",
                code_challenge_method="S256")


def issue(conn, db, principal, row, kind, ref):
    check(conn, row)
    r = request(conn, row, kind, ref)
    nonce = secrets.token_urlsafe(32)
    params = login(db, nonce)
    issued = conn.execute("SELECT * FROM inv.issue_single_challenge(%s,%s,%s,%s,%s)",
                          (principal.tenant_id, r["request_id"], principal.subject_id, CLIENT, hash_nonce(nonce))).fetchone()
    result = dict(requestId=str(r["request_id"]), nonce=nonce, expiresAt=issued["expires_at"].isoformat(), login=params)
    validate_contract("SingleChallenge", result)
    return result


def dedicated(identity):
    return getattr(identity, "client_id", None) == CLIENT


def proof(identity):
    if not dedicated(identity) or not identity.approval_nonce:
        raise DomainError("AUTH-0082", "Approval login required", 403)
    try:
        when = datetime.fromtimestamp(identity.auth_time, timezone.utc) if identity.auth_time is not None else None
    except (OverflowError, ValueError, OSError):
        when = None
    return CLIENT, hash_nonce(identity.approval_nonce), when, list(identity.amr)


def bind_reader(conn, identity, kind, ref):
    if not dedicated(identity):
        return
    p = identity.principal
    if set(identity.amr) != {"pwd", "otp"} or not identity.auth_time:
        raise DomainError("AUTH-0082", "Password and OTP required", 403)
    if not conn.execute(
        """SELECT 1 FROM inv.single_challenges c JOIN inv.single_requests r USING(tenant_id,request_id)
           JOIN inv.tenant_controls t USING(tenant_id)
           WHERE r.tenant_id=%s AND r.kind=%s AND r.ref=%s AND c.operator_subject=%s
           AND c.operator_client_id=%s AND c.nonce_hash=%s AND c.state='open'
           AND c.approval_mode_version=t.approval_mode_version AND c.digest=r.digest
           AND to_timestamp(%s)>c.issued_at
           AND to_timestamp(%s) BETWEEN clock_timestamp()-interval '300 seconds' AND clock_timestamp()
           AND c.expires_at>clock_timestamp() AND r.expires_at>clock_timestamp()""",
        (p.tenant_id, kind, str(ref), p.subject_id, CLIENT, hash_nonce(identity.approval_nonce), identity.auth_time, identity.auth_time)).fetchone():
        raise DomainError("AUTH-0082", "Login does not belong to this request", 403)


def decide(conn, principal, row, kind, ref, data, identity):
    validate_contract("SingleDecisionInput", data)
    check(conn, row)
    r = request(conn, row, kind, ref)
    args = (None, None, None, None)
    if data["contentDigest"] != r["digest"] or (data["decision"] == "protective") != (r["risk"] == "protective" and data["decision"] != "reject"):
        raise DomainError("AUTH-0033", "Decision scope differs", 403)
    if data["decision"] == "approve":
        args = proof(identity)
        if (identity.principal != principal or not hmac.compare_digest(data.get("nonce", ""), identity.approval_nonce)
                or not args[2] or set(args[3]) != {"pwd", "otp"}):
            raise DomainError("AUTH-0082", "Fresh password and OTP login required", 403)
    elif dedicated(identity) or "nonce" in data:
        raise DomainError("AUTH-0082", "Ordinary portal login required", 403)
    return conn.execute(
        "SELECT * FROM inv.decide_single_request(%s,%s,%s,%s,%s,%s,%s,%s,%s::text[])",
        (principal.tenant_id, r["request_id"], data["decision"], data["contentDigest"],
         principal.subject_id, *args)).fetchone()


def run_actors(conn, approval, votes, *, used):
    if not single(approval):
        return {v["actor_id"] for v in votes}
    if used:
        r = conn.execute(
            """SELECT p.* FROM inv.single_use_proof(%s,'run',%s) p
               JOIN inv.approval_dispatches d ON d.tenant_id=%s AND d.approval_id=%s
                 AND d.command_id::text=p.use_ref""",
            (approval["tenant_id"], approval["approval_id"],
             approval["tenant_id"], approval["approval_id"])).fetchone()
    else:
        check(conn, approval)
        r = request(conn, approval, "run", approval["approval_id"])
    if (votes or approval["required_approvals"] != 1 or not r or r["decision"] != "approve"
            or r["digest"] != approval["action_digest"] or r["approval_mode_version"] != approval["approval_mode_version"]):
        raise DomainError("AUTH-0033", "Operator approval proof required", 403)
    return {r["operator_subject"]}


def build_proof(conn, decision):
    if decision.get("approvalMode") != SINGLE:
        return False
    rows = conn.execute(
        """SELECT * FROM inv.approval_requests WHERE tenant_id=%s AND project_id=%s
           AND policy_decision_id=%s AND action_digest=%s AND requester_id=%s
           AND status='dispatched' AND approval_mode='single-operator'
           AND approval_mode_version=%s LIMIT 2""",
        (decision["tenantId"], decision["projectId"], decision["decisionId"], decision["actionDigest"],
         decision["subjectId"], decision.get("approvalModeVersion"))).fetchall()
    return len(rows) == 1 and sorted(run_actors(conn, rows[0], [], used=True)) == decision["approvedBy"]


class Operations:
    def __init__(self, db):
        self.db = db

    def current(self, principal):
        with self.db.transaction(principal.tenant_id) as conn:
            m = mode(conn, principal.tenant_id)
            changed = conn.execute("SELECT changed_at FROM inv.approval_mode_changes WHERE tenant_id=%s AND version=%s",
                                   (principal.tenant_id, m["version"])).fetchone()
            return dict(approvalMode=m["mode"], approvalModeVersion=m["version"],
                        changedAt=changed["changed_at"].isoformat() if changed else None)

    def start(self, principal):
        nonce = secrets.token_urlsafe(32)
        params = login(self.db, nonce)
        with self.db.transaction(principal.tenant_id) as conn:
            row = conn.execute("SELECT * FROM inv.start_login_measurement(%s,%s,%s,%s)",
                               (principal.tenant_id, principal.subject_id, CLIENT, hash_nonce(nonce))).fetchone()
            return dict(measurementId=str(row["measurement_id"]), expiresAt=row["expires_at"].isoformat(), login=params)

    def finish(self, identity, measurement_id):
        p = identity.principal
        args = proof(identity)
        with self.db.transaction(p.tenant_id) as conn:
            row = conn.execute("SELECT * FROM inv.finish_login_measurement(%s,%s,%s,%s,%s,%s,%s::text[])",
                               (p.tenant_id, uuid_value(measurement_id), p.subject_id, *args)).fetchone()
            return dict(measurementId=measurement_id, clientId=CLIENT, authTime=identity.auth_time,
                        amr=list(identity.amr), passed=row["passed"], resultSha256=row["result_sha256"])

    def suggest(self, principal, data):
        validate_contract("ContainmentSuggestionInput", data)
        if (data["operation"] == "kill") != ("nodeId" not in data):
            raise DomainError("VAL-0003", "Suggestion scope differs", 422)
        with self.db.transaction(principal.tenant_id) as conn:
            row = conn.execute("SELECT * FROM inv.suggest_containment(%s,%s,%s,%s,%s,%s)",
                               (principal.tenant_id, uuid4(), principal.subject_id, data["operation"],
                                data.get("nodeId"), data["reasonCode"])).fetchone()
            return dict(suggestionId=str(row["suggestion_id"]), accepted=True, applied=False)

    def document(self, identity, document_id, action, data=None, *, check_document=None):
        from .containment import operator
        p = identity.principal
        with self.db.transaction(p.tenant_id) as conn:
            operator(conn, p, "can_approve")
            row = conn.execute("SELECT * FROM inv.single_documents WHERE tenant_id=%s AND document_id=%s",
                               (p.tenant_id, uuid_value(document_id))).fetchone()
            if not row:
                raise DomainError("RES-0004", "Document unavailable", 404)
            row = dict(row, approval_mode=SINGLE)
            ref = f"{row['purpose']}/{row['operation']}"
            raw = bytes(row["document"])
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise DomainError("AUTH-0032", "Document hash differs", 403)
            if check_document is not None:
                check_document(row, raw)
            if action == "receipt":
                from .single_receipt import sign
                return sign(conn, self.db, row, ref, raw)
            if action == "challenge":
                return issue(conn, self.db, p, row, "document", ref)
            if action == "decision":
                decide(conn, p, row, "document", ref, data, identity)
            else:
                bind_reader(conn, identity, "document", ref)
            return dict(documentId=document_id, document=raw.decode("utf-8"), contentDigest=row["sha256"],
                        expiresAt=row["expires_at"].isoformat(), **fields(conn, row, "document", ref))
