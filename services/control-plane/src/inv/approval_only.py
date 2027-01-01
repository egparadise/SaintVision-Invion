"""A temporary, startup-only API for one interrupted founding operation.

Register and consume via the existing offline operator CLI. The kernel has
neither privilege. Stop both before collecting a new stop proof/checkpoint.
"""
from contextlib import contextmanager
from copy import deepcopy
import re
from uuid import UUID

from fastapi import Depends, FastAPI, Request
from starlette.concurrency import run_in_threadpool

from . import single_approval as sa
from .app import Boundary
from .contracts import validate_contract
from .db import Database
from .errors import DomainError
from .identity import AccessTokens, strict_object

PURPOSES = {
    "founding-cancel": "saintvision/node-fleet-founding/v1/cancel",
    "founding-succeed": "saintvision/node-fleet-founding/v1/succeed",
    "leaf-issuance": "saintvision/node-fleet-founding/issuance/v1",
}


def require(ok):
    if not ok:
        raise DomainError("AUTH-0031", "Approval-only operation unavailable", 503)


def target(options):
    t = deepcopy(options)
    require(isinstance(t, dict) and set(t) == {
        "epoch", "kill", "approvalMode", "approvalModeVersion", "operation",
        "predecessor", "purpose", "documentDigest", "planDigest", "newLeaf",
    })
    previous = t["predecessor"]
    require(isinstance(previous, dict) and set(previous) == {"operation", "digest", "phase", "checkpoint"})
    kill = t["kill"]
    require(isinstance(kill, list) and len(kill) == 2 and type(kill[0]) is int and kill[0] > 0)
    for key in (t["epoch"], t["operation"], previous["operation"], kill[1]):
        sa.uuid_value(key)
    require(t["operation"] != previous["operation"] and UUID(t["operation"]).version == 4)
    for value in (previous["digest"], previous["checkpoint"], t["documentDigest"], t["planDigest"]):
        require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value))
    phase, purpose = previous["phase"], t["purpose"]
    require(t["approvalMode"] in (sa.SINGLE, sa.TWO) and type(t["approvalModeVersion"]) is int
            and t["approvalModeVersion"] >= int(t["approvalMode"] == sa.SINGLE))
    require(phase in ("prepared", "switched", "superseded") and type(t["newLeaf"]) is bool
            and purpose in PURPOSES and (phase != "switched" or t["newLeaf"]))
    if purpose == "founding-cancel":
        require(phase == "prepared" and not t["newLeaf"])
    if purpose == "leaf-issuance":
        require(t["newLeaf"] and t["documentDigest"] == t["planDigest"])
    return t


class Restricted:
    """Database.transaction already holds epoch and tenant FOR SHARE until commit."""

    def __init__(self, db, tenant, options):
        self.db, self.tenant, self.t = db, tenant, target(options)
        self.recovery_epoch = db.recovery_epoch
        self.approval_origin = getattr(db, "approval_origin", None)
        self.receipt_key = getattr(db, "receipt_key", None)
        require(self.recovery_epoch == self.t["epoch"])
        if self.t["approvalMode"] == sa.SINGLE:
            require(self.approval_origin and (self.t["purpose"] != "leaf-issuance" or self.receipt_key))

    @contextmanager
    def transaction(self, tenant):
        require(tenant == self.tenant)
        t, prev = self.t, self.t["predecessor"]
        with self.db.transaction(tenant) as conn:
            conn.execute("SET LOCAL ROLE inv_kernel")
            m = sa.mode(conn, tenant)
            require((m["mode"], m["version"]) == (t["approvalMode"], t["approvalModeVersion"]))
            # Same proof as sv_transition.approved_kill, under kernel RLS. Do not
            # grant the runtime access to the independent installer's definer.
            gates = conn.execute(
                """SELECT g.version, a.approval_id,a.approval_mode,a.approval_mode_version
                   FROM inv.tenant_controls g
                   JOIN inv.containment_approvals a ON a.tenant_id=g.tenant_id
                   JOIN inv.containment_requests q ON q.tenant_id=g.tenant_id
                        AND q.request_id=a.consumed_request_id AND q.operation=a.operation
                  WHERE g.tenant_id=%s AND %s::uuid=nullif(current_setting('inv.tenant_id',true),'')::uuid
                    AND g.kill_switch AND a.operation='kill'
                    AND a.recovery_epoch=%s AND a.status='consumed'
                    AND a.gate_version=g.version-1 AND a.expected_version=a.gate_version
                    AND q.response->>'approvalId'=a.approval_id::text
                    AND ((a.approval_mode='single-operator' AND EXISTS (
                        SELECT FROM inv.single_use_proof(a.tenant_id,'containment',a.approval_id::text) p
                        WHERE p.decision='protective' AND p.digest=a.content_digest
                          AND p.use_ref=a.consumed_request_id::text AND p.approval_mode_version=a.approval_mode_version
                    )) OR (a.approval_mode='independent-two' AND (SELECT count(*)=2 AND count(DISTINCT v.person_id)=2
                                AND bool_and(v.decision='approve' AND v.person_id<>a.requester_person_id)
                           FROM inv.containment_votes v
                          WHERE v.tenant_id=a.tenant_id AND v.approval_id=a.approval_id)))
                  FOR SHARE OF g""", (tenant, tenant, t["epoch"])).fetchall()
            require(len(gates) == 1 and [gates[0]["version"], str(gates[0]["approval_id"])] == t["kill"]
                    and (gates[0]["approval_mode"], gates[0]["approval_mode_version"]) == (m["mode"], m["version"]))
            # Takes the same scope lock as the transition writer. No transition table grant.
            require(conn.execute(
                "SELECT sv_transition.approval_target_matches(%s,%s,%s,%s,%s,%s,%s) AS ok",
                (tenant, t["epoch"], prev["operation"], prev["digest"], prev["phase"],
                 t["planDigest"], t["newLeaf"])).fetchone()["ok"] is True)
            yield conn

    def check(self):
        with self.transaction(self.tenant):
            pass

    def document(self, row, raw):
        t = self.t
        doc = strict_object(raw)
        valid = (row["purpose"] == t["purpose"] and row["sha256"] == t["documentDigest"]
                 and str(row["operation"]) == t["operation"] and doc.get("tenant") == self.tenant
                 and doc.get("purpose") == PURPOSES[t["purpose"]]
                 and type(doc.get("approvalModeVersion")) is int
                 and row["approval_mode_version"] == t["approvalModeVersion"]
                 and all(doc.get(k) == t[k] for k in ("epoch", "operation", "approvalMode", "approvalModeVersion")))
        if t["purpose"] == "leaf-issuance":
            valid = valid and doc.get("renewal") is not None
        else:
            valid = (valid and doc.get("predecessor") == t["predecessor"]
                     and doc.get("planDigest") == t["planDigest"] and doc.get("kill") == t["kill"]
                     and type(doc["kill"][0]) is int)
        if not valid:
            raise DomainError("AUTH-0033", "Document outside approval scope", 403)


def configured(settings, environment):
    require(set(settings) <= {"approvalOnly", "identity", "allowedOrigins", "approvalLogin"})
    tokens = AccessTokens(**settings["identity"])
    db = Database(environment["INV_RUNTIME_DSN"], recovery_epoch=environment["INV_RECOVERY_EPOCH"])
    origins = settings.get("allowedOrigins", [])
    if "approvalLogin" in settings:
        sa.configure(db, settings["approvalLogin"], origins)
    return create(db, tokens, settings["approvalOnly"], origins)


def create(db, tokens, options, origins):
    guard = Restricted(db, tokens.tenant_id, options)
    guard.check()
    ops = sa.Operations(guard)
    api = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    api.add_middleware(Boundary, origins=origins)

    def authenticate(request, *, review=False):
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or header.count(" ") != 1:
            raise DomainError("AUTH-0050", "A current access token is required", 401)
        try:
            identity = tokens.verify(header[7:])
        except DomainError:
            if not review:
                raise
            identity = tokens.verify_approval(header[7:])
        require(identity.principal.tenant_id == guard.tenant)
        return identity

    def ordinary(request: Request):
        return authenticate(request)

    def reviewer(request: Request):
        return authenticate(request, review=True)

    @api.get("/healthz")
    def health():
        guard.check()
        return {"status": "ok", "approvalOnly": True}

    @api.get("/v1/session")
    def session(identity=Depends(ordinary)):
        guard.check()
        return dict(subjectId=identity.principal.subject_id, tenantId=guard.tenant, expiresAt=identity.expires_at)

    @api.get("/v1/operations/approval-mode")
    def mode(identity=Depends(ordinary)):
        return ops.current(identity.principal)

    # Independent signatures are verified offline. Never turn them into online votes.
    if guard.t["approvalMode"] == sa.TWO:
        return api

    path = "/v1/operations/single-documents/{document_id}"

    @api.get(path)
    def view(document_id: str, identity=Depends(reviewer)):
        return ops.document(identity, document_id, "view", check_document=guard.document)

    @api.post(path + "/challenge")
    async def challenge(document_id: str, request: Request, identity=Depends(ordinary)):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(ops.document, identity, document_id, "challenge", check_document=guard.document)

    @api.post(path + "/decision")
    async def decision(document_id: str, request: Request, identity=Depends(reviewer)):
        return await run_in_threadpool(ops.document, identity, document_id, "decision",
                                       await request.json(), check_document=guard.document)

    if guard.t["purpose"] == "leaf-issuance":
        @api.get(path + "/use-receipt")
        def receipt(document_id: str, identity=Depends(ordinary)):
            return ops.document(identity, document_id, "receipt", check_document=guard.document)

    return api
