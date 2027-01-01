"""Authenticated browser API factory; explicit deployment configuration required."""

import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from threading import BoundedSemaphore
from fastapi import FastAPI, Request, Depends, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from . import __version__
from .contracts import validate_contract
from .control import Control
from .db import Database
from .errors import DomainError
from .identity import AccessTokens, ServiceIdentity, strict_object, trusted_file
from .tracing import bound_trace, request_trace, nonzero_id


def problem(error, trace_id=None):
    body = {
        "type": "about:blank",
        "title": "Request rejected",
        "status": error.status,
        "code": error.code,
        "category": error.code.split("-", 1)[0],
        # Error details are already intentionally safe for clients. Bound them to
        # the canonical wire limit so a long internal message cannot break error
        # serialization while the ProblemDetails contract is being enforced.
        "detail": str(error.detail)[:1000],
        "retryable": bool(error.retryable),
        "traceId": trace_id or nonzero_id(16),
        "causeRef": None,
        "evidenceId": error.evidence_id,
    }
    # Keep one backend anchor for domain errors, FastAPI errors, capacity
    # rejection, and the middleware's sanitized internal-error response.
    validate_contract("ProblemDetails", body)
    return JSONResponse(
        body,
        status_code=error.status,
        headers={
            "Cache-Control": "no-store",
            **({"Retry-After": str(error.retry_after)} if hasattr(error, "retry_after") else {}),
            **({"WWW-Authenticate": "Bearer"} if error.status == 401 else {}),
        },
        media_type="application/problem+json",
    )


def artifact_content_response(content: bytes, artifact: dict):
    """Build a raw artifact response from schema-checked transport metadata.

    The body remains opaque bytes; the contract binds status and HTTP headers to
    the digest and byte length of those exact bytes.
    """
    import hashlib
    from starlette.responses import Response

    if len(content) != artifact.get("byteSize") or hashlib.sha256(
        content
    ).hexdigest() != artifact.get("checksumSha256"):
        raise DomainError("VERIFY-0023", "Committed artifact bytes differ")
    response = {
        "statusCode": 200,
        "contentType": "application/octet-stream",
        "contentDisposition": 'attachment; filename="artifact.bin"',
        "artifact": artifact,
        "contentTypeOptions": "nosniff",
    }
    validate_contract("ArtifactContentResponse", response)
    return Response(
        content,
        status_code=response["statusCode"],
        media_type=response["contentType"],
        headers={
            "Content-Disposition": response["contentDisposition"],
            "X-Content-SHA256": response["artifact"]["checksumSha256"],
            "Content-Length": str(response["artifact"]["byteSize"]),
            "X-Content-Type-Options": response["contentTypeOptions"],
        },
    )


class Boundary:
    def __init__(self, app, origins):
        self.app, self.origins = app, frozenset(origins)
        self.slots = BoundedSemaphore(64)
        self.part_slots = BoundedSemaphore(2)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        trace_id, parent = request_trace(scope["headers"])
        scope.setdefault("state", {})["trace_id"] = trace_id

        async def traced_send(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers[:] = [
                    (k, v)
                    for k, v in headers
                    if k not in {b"traceparent", b"cache-control", b"x-content-type-options"}
                ]
                headers.extend(
                    [
                        (b"traceparent", parent.encode("ascii")),
                        (b"cache-control", b"no-store"),
                        (b"x-content-type-options", b"nosniff"),
                    ]
                )
            await send(message)

        if not self.slots.acquire(blocking=False):
            return await problem(
                DomainError("RES-0007", "Request capacity reached", 429), trace_id
            )(scope, receive, traced_send)
        try:
            with bound_trace(trace_id):
                return await self.handle(scope, receive, traced_send)
        finally:
            self.slots.release()

    async def handle(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def safe_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            if sum(len(k) + len(v) for k, v in scope["headers"]) > 32768:
                raise DomainError("VAL-0003", "Request headers exceed limit", 431)
            headers = {}
            for name, value in scope["headers"]:
                if (
                    name
                    in {
                        b"authorization",
                        b"origin",
                        b"content-type",
                        b"content-length",
                        b"idempotency-key",
                        b"last-event-id",
                    }
                    and name in headers
                ):
                    raise DomainError("VAL-0003", "Ambiguous request headers", 400)
                headers[name] = value
            if b"origin" in headers and headers[b"origin"].decode("latin1") not in self.origins:
                raise DomainError("AUTH-0051", "Browser origin rejected", 403)
            if (
                scope["path"].startswith("/v1/")
                and b"access_token" in scope.get("query_string", b"").lower()
            ):
                raise DomainError("AUTH-0050", "Use the Authorization header", 401)
            if scope["method"] == "PUT" and re.fullmatch(
                r"/v1/projects/prj_[0-9A-HJKMNP-TV-Z]{26}/storage/uploads/[a-f0-9-]{36}/parts/[0-9]{1,4}",
                scope["path"],
            ):
                if (headers.get(b"content-type") != b"application/octet-stream"
                        or b"content-encoding" in headers or b"transfer-encoding" in headers):
                    raise DomainError("VAL-0003", "Raw file part required", 415)
                length_header = headers.get(b"content-length", b"")
                if not re.fullmatch(rb"[1-9][0-9]{0,7}", length_header) or int(length_header)>16777216:
                    raise DomainError("VAL-0003", "Invalid part length", 413)
                scope["state"]["file_part_length"] = int(length_header)
                if not self.part_slots.acquire(blocking=False):
                    raise DomainError("RES-0007", "Upload capacity reached", 429, True)
                try:
                    return await self.app(scope, receive, safe_send)
                finally:
                    self.part_slots.release()
            chunks, length = [], 0

            async def read_body():
                nonlocal length
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        raise DomainError("VAL-0003", "Request interrupted", 400)
                    chunk = message.get("body", b"")
                    length += len(chunk)
                    if length > 65536:
                        raise DomainError("VAL-0003", "Request exceeds limit", 413)
                    chunks.append(chunk)
                    if not message.get("more_body", False):
                        return

            await asyncio.wait_for(read_body(), 5)
            body = b"".join(chunks)
            if scope["method"] in {"POST", "PUT", "PATCH"}:
                if (
                    headers.get(b"content-type") != b"application/json"
                    or b"content-encoding" in headers
                ):
                    raise DomainError("VAL-0003", "JSON content type required", 415)
                try:
                    strict_object(body)
                except (ValueError, TypeError, RecursionError, UnicodeError):
                    raise DomainError("VAL-0003", "Unambiguous JSON object required", 422) from None
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            await self.app(scope, replay, safe_send)
        except Exception as error:
            if started:
                return  # No internal diagnostics after streaming has begun.
            if not isinstance(error, DomainError):
                error = DomainError("SYS-0001", "Service temporarily unavailable", 503)
            await problem(error, scope["state"]["trace_id"])(scope, receive, send)


def _configured_object_stores(workspace, remote=None):
    """Build the read registry from the same Local root used for recovery."""

    from .object_store import LocalObjectStore, ObjectStoreRegistry, registered_provider

    providers = []
    recovery = getattr(workspace, "recovery", None) if workspace is not None else None
    snapshots = getattr(recovery, "snapshots", None)
    if snapshots is not None:
        local = registered_provider(snapshots.provider)
        if not isinstance(local, LocalObjectStore):
            raise ValueError("Workspace recovery must use the bounded Local provider")
        providers.append(local)
    if remote is not None:
        providers.append(remote)
    registry = ObjectStoreRegistry(providers)
    if snapshots is not None:
        snapshots.object_stores = registry
    return registry


def _utc_now():
    """The denial recorder's clock. A function so the handler holds no datetime
    import of its own and a test can see one name to patch."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


def create_app(
    database=None,
    tokens=None,
    *,
    allowed_origins=(),
    workspace=None,
    business=None,
    model_retry=None,
    unresolved_settings=None,
    object_stores=None,
    upload_provider=None,
    monitor_uploads=False,
    build_admission_entry=None,
    build_preparations=None,
    storage_sample_collector=None,
    denial_engine=None,
):
    @asynccontextmanager
    async def lifespan(api):
        if business is None:
            yield
        else:
            async with business.router.lifespan_context(business):
                yield

    api = FastAPI(
        title="Saint Vision INV Control Plane",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    # Trusted in-process product seam only.  Deliberately not attached to any
    # route dependency, request handler, CLI, or user-controlled payload.
    if build_admission_entry is not None:
        api.state.build_admission_entry = build_admission_entry
    if build_preparations is not None:
        api.state.build_preparations = build_preparations
    if business is not None:
        from .business_surface import BusinessDispatch

        api.add_middleware(BusinessDispatch, business=business)
    api.add_middleware(Boundary, origins=allowed_origins)
    control = Control(database) if database else None

    @api.exception_handler(DomainError)
    async def domain_error(request, error):
        # Card 266: this handler used to build a ProblemDetails and stop, so a
        # kernel refusal was never audited. AC-02 asks for AUTH/SEC refusals to be
        # recorded, and the rule for *how* lives in exactly one place -- the core
        # app's recorder, which this now calls. No route records a denial itself:
        # a route sits inside a transaction the refusal rolls back.
        if denial_engine is not None:
            from saintvision.api import denial_recorder

            category = str(error.code).split("-", 1)[0]
            if denial_recorder.is_denial(category):
                try:
                    await run_in_threadpool(
                        denial_recorder.record_denial,
                        denial_engine,
                        request,
                        code=error.code,
                        trace_id=request.state.trace_id,
                        now=_utc_now,
                    )
                except Exception:
                    # The shared invariant (tests/integration/test_canonical_denial_audit_real_pg.py)
                    # is that an audit failure is a **generic 500** with nothing done --
                    # never the tidy refusal it could not record, and never confused
                    # with the 503s that mean "not observed". The Boundary turns an
                    # arbitrary exception into SYS-0001/503, so the status is named
                    # here instead of inherited, and the refusal's own code is dropped
                    # so a caller cannot read the decision out of the failure.
                    raise DomainError("SYS-0001", "Internal error", 500) from None
        return problem(error, request.state.trace_id)

    @api.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return problem(DomainError("VAL-0003", "Invalid request", 422), request.state.trace_id)

    @api.exception_handler(HTTPException)
    async def http_error(request, error):
        return problem(
            DomainError("HTTP-0001", "Request unavailable", error.status_code),
            request.state.trace_id,
        )

    def resolve(request: Request):
        """A verified person (``Identity``) or the configured node observer (``ServiceIdentity``).

        A token is read as a person first; only a token every user check refused is tried as the
        service principal, and only when one is configured. Nothing is widened for people.
        """
        if control is None or tokens is None:
            raise DomainError("AUTH-0050", "Identity configuration unavailable", 503)
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer ") or header.count(" ") != 1:
            raise DomainError("AUTH-0050", "A current access token is required", 401)
        try:
            identity = tokens.verify(header[7:])
        except DomainError:
            if getattr(tokens, "node_observer", None) is None:
                raise
            service = tokens.verify_service(header[7:])
            # Pinned for the denial recorder like a person, but as a non-human actor whose
            # identifier is namespaced ``service:``; the audit row can never read as a user.
            request.state.actor_type = "system"
            request.state.actor_id = service.subject_id
            request.state.tenant_id = service.tenant_id
            return service
        # Card 266: pin what the credential proved, for the denial recorder.
        # Its contract is that the actor comes only from a *verified* credential
        # pinned on request.state -- never parsed again from the header or body. The
        # kernel never pinned it, so an authenticated refusal was recorded as
        # ``anonymous`` with no tenant (Codex r1 F4). Set after verification, so an
        # unauthenticated request still records as anonymous.
        request.state.actor_type = "user"
        request.state.actor_id = getattr(identity.principal, "subject_id", None)
        request.state.tenant_id = getattr(identity.principal, "tenant_id", None)
        return identity

    def service_refused():
        return DomainError(
            "AUTH-0064", "This service principal may only read its project's node list", 403
        )

    def authenticated(request: Request):
        identity = resolve(request)
        if isinstance(identity, ServiceIdentity):
            # Every route but the node list: writes, other reads, approvals, sessions.
            raise service_refused()
        return identity

    def approval_reader(request: Request):
        try:
            return authenticated(request)
        except DomainError as original:
            header = request.headers.get("authorization", "")
            if (not getattr(database, "approval_origin", None) or not header.startswith("Bearer ")
                    or header.count(" ") != 1 or not hasattr(tokens, "verify_approval")):
                raise
            try:
                identity = tokens.verify_approval(header[7:])
            except DomainError:
                raise original from None
            request.state.actor_type = "user"
            request.state.actor_id = identity.principal.subject_id
            request.state.tenant_id = identity.principal.tenant_id
            return identity

    def node_list_reader(request: Request, project: str):
        identity = resolve(request)
        if isinstance(identity, ServiceIdentity) and project != identity.project_id:
            raise service_refused()
        return identity

    def key(request):
        value = request.headers.get("idempotency-key")
        if not value or len(value) > 200 or any(ord(c) < 33 or ord(c) > 126 for c in value):
            raise DomainError("VAL-0003", "Idempotency-Key required", 422)
        return value

    @api.get("/healthz")
    def health():
        return {"status": "ok", "version": __version__}

    @api.get("/readyz")
    def ready():
        if control is None or tokens is None:
            return JSONResponse(
                {
                    "status": "not_ready",
                    "reason": "identity-and-database-configuration-pending",
                },
                status_code=503,
            )
        tokens._keys()
        with database.transaction(tokens.tenant_id) as conn:
            conn.execute("SELECT event_sequence FROM inv.runs LIMIT 0")
        return {
            "status": "ready",
            "scope": "authenticated-control-api",
            "executionDispatcher": "external-worker-required" if workspace else "not_configured",
            "workspaceAdmission": "configured" if workspace else "not_configured",
            "workspaceRecovery": (
                "configured"
                if workspace is not None and getattr(workspace, "recovery", None) is not None
                else "not_configured"
            ),
        }

    @api.get("/v1/session")
    def session(identity=Depends(authenticated)):
        # Resource-server identity, not browser-decoded claims or IdP roles.
        value = {
            "subjectId": identity.principal.subject_id,
            "tenantId": identity.principal.tenant_id,
            "expiresAt": identity.expires_at,
        }
        validate_contract("SessionView", value)
        return value

    @api.get("/v1/operations/configuration-readiness")
    def configuration_readiness(identity=Depends(authenticated)):
        """Name unresolved operator inputs without exposing their values.

        ``ready`` means each input is present and well formed. No connection to the
        object store or to a Node is made, so it does not mean that either works.
        """
        from .containment import operator

        with database.transaction(identity.principal.tenant_id) as conn:
            operator(conn, identity.principal)
        if unresolved_settings is None:
            raise DomainError("SYS-0001", "Configuration observation unavailable", 503)
        unresolved = unresolved_settings()
        response = {
            "status": "ready" if not unresolved else "blocked",
            "unresolvedSettings": unresolved,
        }
        validate_contract("ConfigurationReadinessView", response)
        return response

    @api.get("/v1/operations/execution-queue")
    def execution_queue(identity=Depends(authenticated)):
        """Waiting work of this tenant; it does not say that a worker is alive."""
        from .execution_queue import observe

        with database.transaction(identity.principal.tenant_id) as conn:
            response = observe(conn, identity.principal)
        validate_contract("ExecutionQueueView", response)
        return response

    @api.get("/v1/projects")
    def projects(identity=Depends(authenticated)):
        return control.projects(identity.principal)

    from . import single_approval as sa
    single_ops = sa.Operations(database)

    def check_review(identity, kind, ref):
        if sa.dedicated(identity):
            with database.transaction(identity.principal.tenant_id) as conn:
                sa.bind_reader(conn, identity, kind, ref)

    @api.get("/v1/operations/approval-mode")
    def approval_mode(identity=Depends(authenticated)):
        return single_ops.current(identity.principal)

    @api.post("/v1/operations/approval-login")
    async def start_login(request: Request, identity=Depends(authenticated)):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(single_ops.start, identity.principal)

    @api.post("/v1/operations/approval-login/{measurement_id}/finish")
    async def finish_login(measurement_id: str, request: Request, identity=Depends(approval_reader)):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(single_ops.finish, identity, measurement_id)

    @api.post("/v1/operations/containment-suggestions", status_code=202)
    async def containment_suggestion(request: Request, identity=Depends(authenticated)):
        return await run_in_threadpool(single_ops.suggest, identity.principal, await request.json())

    @api.get("/v1/operations/single-documents/{document_id}")
    def single_document(document_id: str, identity=Depends(approval_reader)):
        return single_ops.document(identity, document_id, "view")

    @api.get("/v1/operations/single-documents/{document_id}/use-receipt")
    def use_receipt(document_id: str, identity=Depends(authenticated)):
        return single_ops.document(identity, document_id, "receipt")

    @api.post("/v1/operations/single-documents/{document_id}/challenge")
    async def document_challenge(document_id: str, request: Request, identity=Depends(authenticated)):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(single_ops.document, identity, document_id, "challenge")

    @api.post("/v1/operations/single-documents/{document_id}/decision")
    async def document_decision(document_id: str, request: Request, identity=Depends(approval_reader)):
        return await run_in_threadpool(single_ops.document, identity, document_id, "decision", await request.json())

    @api.get("/v1/operations/kill-switch")
    def kill_status(identity=Depends(authenticated)):
        from .containment import Containment

        return Containment(database).get(identity.principal)

    @api.post("/v1/operations/containment-approvals", status_code=201)
    async def propose_containment(request: Request, identity=Depends(authenticated)):
        from .containment_approvals import ControlApprovals

        return await run_in_threadpool(
            ControlApprovals(database).propose,
            identity.principal,
            await request.json(),
            key(request),
        )

    @api.get("/v1/operations/containment-approvals")
    def pending_containment_approvals(identity=Depends(authenticated)):
        from .containment_approvals import ControlApprovals

        return ControlApprovals(database).pending(identity.principal)

    @api.get("/v1/operations/containment-approvals/{approval_id}")
    def containment_approval(approval_id: str, identity=Depends(approval_reader)):
        check_review(identity, "containment", approval_id)
        from .containment_approvals import ControlApprovals

        return ControlApprovals(database).get(identity.principal, approval_id)

    @api.post("/v1/operations/containment-approvals/{approval_id}/challenge")
    async def containment_challenge(
        approval_id: str, request: Request, identity=Depends(authenticated)
    ):
        from .containment_approvals import ControlApprovals

        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(
            ControlApprovals(database).challenge, identity.principal, approval_id
        )

    @api.post("/v1/operations/containment-approvals/{approval_id}/decision")
    async def decide_containment(
        approval_id: str, request: Request, identity=Depends(approval_reader)
    ):
        from .containment_approvals import ControlApprovals

        return await run_in_threadpool(
            ControlApprovals(database).decide,
            identity.principal,
            approval_id,
            await request.json(),
            key(request),
            login=identity,
        )

    @api.get("/v1/operations/long-run-gate")
    def long_run_gate(identity=Depends(authenticated)):
        from .long_run_gate import LongRunGate

        return LongRunGate(database).get(identity.principal)

    @api.post("/v1/operations/kill-switch", status_code=202)
    async def kill_switch(request: Request, identity=Depends(authenticated)):
        from .containment import Containment

        return await run_in_threadpool(
            Containment(database).change,
            identity.principal,
            "kill",
            await request.json(),
            key(request),
        )

    @api.post("/v1/operations/kill-switch/clear")
    async def clear_kill_switch(request: Request, identity=Depends(authenticated)):
        from .containment import Containment

        return await run_in_threadpool(
            Containment(database).change,
            identity.principal,
            "clear",
            await request.json(),
            key(request),
        )

    @api.get("/v1/nodes/{node_id}/control")
    def node_control(node_id: str, identity=Depends(authenticated)):
        from .containment import Containment

        return Containment(database).get(identity.principal, node_id)

    @api.post("/v1/nodes/{node_id}/drain", status_code=202)
    async def drain_node(node_id: str, request: Request, identity=Depends(authenticated)):
        from .containment import Containment

        return await run_in_threadpool(
            Containment(database).change,
            identity.principal,
            "drain",
            await request.json(),
            key(request),
            node_id,
        )

    @api.get("/v1/nodes/{node_id}/quarantine-source")
    def quarantine_source(node_id: str, identity=Depends(authenticated)):
        from .operator_quarantine import source

        return source(database, identity.principal, node_id)

    @api.post("/v1/nodes/{node_id}/quarantine", status_code=202)
    async def quarantine_node(node_id: str, request: Request, identity=Depends(authenticated)):
        from .containment import Containment

        return await run_in_threadpool(
            Containment(database).change,
            identity.principal,
            "quarantine",
            await request.json(),
            key(request),
            node_id,
        )

    @api.post("/v1/nodes/{node_id}/resume")
    async def resume_node(node_id: str, request: Request, identity=Depends(authenticated)):
        from .containment import Containment

        return await run_in_threadpool(
            Containment(database).change,
            identity.principal,
            "resume",
            await request.json(),
            key(request),
            node_id,
        )

    @api.get("/v1/projects/{project}/runs")
    def runs(
        project: str,
        after: str | None = None,
        limit: int = 50,
        identity=Depends(authenticated),
    ):
        return control.list_runs(identity.principal, project, after=after, limit=limit)

    @api.post("/v1/projects/{project}/runs", status_code=201)
    async def create(project: str, request: Request, identity=Depends(authenticated)):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(control.create, identity.principal, project, key(request))

    @api.get("/v1/projects/{project}/runs/{run_id}")
    def run(project: str, run_id: str, identity=Depends(authenticated)):
        return control.get(identity.principal, project, run_id)

    # Both URL forms use the canonical kernel, never public.runs CRUD state.
    from .result_view import ResultView

    if control is not None:
        from .user_upload_api import register
        from .user_uploads import Uploads

        register(api, Uploads(control, upload_provider, object_stores, monitored=monitor_uploads), authenticated, key)
    result_view = ResultView(database, object_stores)
    if business is not None and getattr(business.state, "integrated", False):
        from functools import partial
        from .business_seal import read_pinned_file

        business.state.read_pinned_file = partial(read_pinned_file, result_view)

    from .storage_view import StorageObservationView

    storage_view = StorageObservationView(database)

    from .model_view import ModelCommitObservation, ModelExecutionManifestObservation
    from .model_uri_resolver import ModelUriResolver

    model_view = ModelCommitObservation(database)
    model_execution_view = ModelExecutionManifestObservation(database)
    model_uri_resolver = (
        ModelUriResolver(database, business.state.engine)
        if business is not None and getattr(business.state, "engine", None) is not None
        else None
    )

    @api.get("/v1/projects/{project}/models/{model_id}/versions/{version}/commitment")
    def model_commitment(
        project: str, model_id: str, version: str, identity=Depends(authenticated)
    ):
        return model_view.get(identity.principal, project, model_id, version)

    @api.get("/v1/projects/{project}/models/{model_id}/versions/{version}/execution-manifest")
    def model_execution_manifest(
        project: str, model_id: str, version: str, identity=Depends(authenticated)
    ):
        return model_execution_view.get(identity.principal, project, model_id, version)

    @api.get("/v1/projects/{project}/models/resolve")
    def resolve_model_uri(project: str, uri: str, identity=Depends(authenticated)):
        if model_uri_resolver is None:
            raise DomainError("SYS-0001", "Business model resolver unavailable", 503)
        return model_uri_resolver.get(identity.principal, project, uri)

    @api.get("/v1/projects/{project}/runs/{run_id}/storage-samples/{request_id}")
    def storage_observation(
        project: str, run_id: str, request_id: str, identity=Depends(authenticated)
    ):
        return storage_view.result(identity.principal, project, run_id, request_id)

    @api.post("/v1/projects/{project_id}/runs/{run_id}/storage-samples", status_code=201)
    async def collect_storage_sample(
        request: Request, project_id: str, run_id: str, identity=Depends(authenticated)
    ):
        """Record one signed folder check, idempotently, against an active Run.

        The **only** public write surface for this protocol: ``issue`` and
        ``accept`` stay internal steps, because exposing both would let a caller
        issue and vanish, let ``accept`` be called with a different envelope, and
        create two public key spaces for one operation.

        ``run_id`` comes from the path only and the body carries no ``requestId``:
        the ``Idempotency-Key`` header is the single authority, and the protocol's
        own request id is derived from the scope and that key (card 263 §5-1-1).

        The path parameter is ``project_id`` rather than this file's usual
        ``project`` because the denial recorder's contract reads
        ``path_params["project_id"]`` to decide the audited target; with the other
        spelling an audited refusal recorded no project at all (Codex r1 F4).

        Unconfigured is 503 and writes nothing. A deployment without the node mTLS
        material cannot observe a folder, and "not observed" must never be recorded
        as a check -- that is the thing this whole card exists to stop.
        """
        if storage_sample_collector is None:
            raise DomainError("SYS-0001", "Storage sample collection is not configured", 503)
        body = await request.json()
        if not isinstance(body, dict) or set(body) - {"contributionId", "sampleLimit"}:
            raise DomainError("VAL-0003", "Unknown storage sample field", 422)
        contribution = body.get("contributionId")
        if not isinstance(contribution, str) or not contribution:
            raise DomainError("VAL-0003", "contributionId is required", 422)
        sample = body.get("sampleLimit", storage_sample_collector.MAX_SAMPLE)
        response, replayed = await run_in_threadpool(
            storage_sample_collector.collect,
            identity.principal,
            project_id,
            run_id,
            contribution=contribution,
            key=key(request),
            sample=sample,
        )
        # A replay is the same answer, and says so rather than pretending to be new.
        return JSONResponse(response, status_code=200 if replayed else 201)

    @api.get("/v1/projects/{project}/runs/{run_id}/result")
    @api.get("/v1/runs/{run_id}/result")
    def run_result(run_id: str, project: str | None = None, identity=Depends(authenticated)):
        return result_view.result(identity.principal, run_id, project)

    @api.get("/v1/projects/{project}/runs/{run_id}/artifacts")
    @api.get("/v1/runs/{run_id}/artifacts")
    def run_artifacts(run_id: str, project: str | None = None, identity=Depends(authenticated)):
        return result_view.artifacts(identity.principal, run_id, project)

    @api.get("/v1/projects/{project}/runs/{run_id}/artifacts/content")
    @api.get("/v1/runs/{run_id}/artifacts/content")
    def run_file(
        run_id: str, path: str, project: str | None = None, identity=Depends(authenticated)
    ):
        download = result_view.download(identity.principal, run_id, path, project)
        return artifact_content_response(download["content"], download["artifact"])

    @api.get("/v1/projects/{project}/runs/{run_id}/logs")
    @api.get("/v1/runs/{run_id}/logs")
    def run_logs(run_id: str, project: str | None = None, identity=Depends(authenticated)):
        return result_view.logs(identity.principal, run_id, project)

    @api.get("/v1/projects/{project}/runs/{run_id}/attempts")
    @api.get("/v1/runs/{run_id}/attempts")
    def run_attempts(
        run_id: str,
        project: str | None = None,
        after: int = 0,
        limit: int = 50,
        identity=Depends(authenticated),
    ):
        return result_view.attempts(identity.principal, run_id, project, after=after, limit=limit)

    @api.post("/v1/projects/{project}/runs/{run_id}/cancel")
    async def cancel(project: str, run_id: str, request: Request, identity=Depends(authenticated)):
        data = await request.json()
        validate_contract("RunCancelInput", data)
        return await run_in_threadpool(
            control.cancel,
            identity.principal,
            project,
            run_id,
            data["expectedVersion"],
            key(request),
            trace_id=request.state.trace_id,
        )

    from .model_runs import ModelRuns, ResourceObservations

    model_observations = ResourceObservations(database)

    def model_runs():
        if model_retry is None:
            raise DomainError("MODEL-0002", "Local model execution is not configured", 503)
        return ModelRuns(model_retry, workspace_service())

    @api.get("/v1/projects/{project}/runs/{parent}/model-retry-eligibility")
    def model_retry_eligibility(project: str, parent: str, nodeId: str | None = None,
                                identity=Depends(authenticated)):
        return model_runs().eligibility(identity.principal, project, parent, nodeId)

    @api.post("/v1/projects/{project}/model-runs/prepare", status_code=201)
    async def prepare_model_run(project: str, request: Request, identity=Depends(authenticated)):
        return await model_runs().prepare(identity.principal, project, await request.json(),
                                          key(request), model_observations, request.is_disconnected)

    @api.post("/v1/projects/{project}/runs/{run_id}/model-enqueue", status_code=202)
    async def enqueue_model_run(project: str, run_id: str, request: Request,
                                identity=Depends(authenticated)):
        return await run_in_threadpool(model_runs().enqueue, identity.principal, project, run_id,
                                       await request.json(), key(request))

    @api.post("/v1/projects/{project}/runs/{parent}/model-retries", status_code=201)
    async def prepare_model_retry(
        project: str,
        parent: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        if model_retry is None:
            raise DomainError("MODEL-0002", "Model retry is not configured", 503)
        data = await request.json()
        validate_contract("ModelRetryPrepareInput", data)
        from .scheduler import Request as PlacementRequest

        result = await run_in_threadpool(
            model_retry.prepare,
            identity.principal,
            project,
            parent,
            PlacementRequest(
                data["cpuMillis"],
                data["memoryBytes"],
                data["gpuCount"],
                data["minVramBytes"],
                data["requiredBytes"],
                Decimal(str(data["maxHostLoad"])),
                data["runtime"],
            ),
            key=key(request),
            policy_version=data["policyVersion"],
            node_ids=data.get("nodeIds"),
            ttl_seconds=data.get("ttlSeconds", 30),
        )
        reservation = result["reservation"]
        placement = reservation["placement"]
        response = {
            "rootRunId": result["rootRunId"],
            "parentRunId": result["parentRunId"],
            "generation": result["generation"],
            "run": result["run"],
            "placement": {
                "runId": reservation["runId"],
                "nodeId": placement["nodeId"],
                "snapshotId": placement["snapshotId"],
                "policyVersion": placement["policyVersion"],
                "leases": reservation["leases"],
            },
            "requiresFrozenInputAndApproval": result["requiresFrozenInputAndApproval"],
        }
        validate_contract("ModelRetryPrepareResult", response)
        return response

    @api.get("/v1/projects/{project}/nodes")
    def nodes(project: str, identity=Depends(node_list_reader)):
        if isinstance(identity, ServiceIdentity):
            return control.observed_nodes(identity, project)
        return control.nodes(identity.principal, project)

    @api.get("/v1/projects/{project}/node-slots")
    def node_slots(project: str, identity=Depends(authenticated)):
        from .run_waiting import serve_node_slots

        return JSONResponse(
            serve_node_slots(control, identity.principal, project),
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/v1/projects/{project}/node-certificates")
    def node_certificates(project: str, identity=Depends(authenticated)):
        from .node_certificates import serve

        return JSONResponse(
            serve(control, identity.principal, project),
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/v1/projects/{project}/nodes/{node_id}/resource-usage")
    def node_resource_usage(project: str, node_id: str, identity=Depends(authenticated)):
        from .node_resource_usage import serve

        return serve(control, identity.principal, project, node_id)

    @api.get("/v1/projects/{project}/capacity")
    def capacity(project: str, identity=Depends(authenticated)):
        return control.capacity(identity.principal, project)

    @api.get("/v1/projects/{project}/approvals")
    def approvals(
        project: str,
        after: str | None = None,
        limit: int = 50,
        runId: str | None = None,
        identity=Depends(authenticated),
    ):
        return control.list_approvals(
            identity.principal, project, after=after, limit=limit, run_id=runId
        )

    @api.get("/v1/projects/{project}/approvals/{approval_id}/review")
    def approval_review(project: str, approval_id: str, identity=Depends(approval_reader)):
        check_review(identity, "run", approval_id)
        from fastapi.responses import JSONResponse

        return JSONResponse(
            control.approvals.review(identity.principal, project, approval_id),
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/v1/projects/{project}/approvals/{approval_id}/changes")
    def resume_changes(project: str, approval_id: str, identity=Depends(approval_reader)):
        check_review(identity, "run", approval_id)
        from fastapi.responses import JSONResponse
        from .resume_changes import review_changes

        snapshots = getattr(getattr(workspace, "recovery", None), "snapshots", None)
        return JSONResponse(
            review_changes(control.approvals, identity.principal, project, approval_id, snapshots),
            headers={"Cache-Control": "no-store"},
        )

    def build_preparation_service():
        if build_preparations is None:
            raise DomainError("RES-0006", "Build preparation authority is unavailable", 503, True)
        return build_preparations

    @api.post("/v1/projects/{project}/runs/{run_id}/builds", status_code=201)
    async def prepare_build(project: str, run_id: str, request: Request,
                            identity=Depends(authenticated)):
        from .build_preparations import validate_build_input

        data = await request.json()
        validate_contract("ProjectId", project)
        validate_contract("RunId", run_id)
        validate_build_input("BuildPreparationInput", data)
        return await run_in_threadpool(
            build_preparation_service().prepare, identity.principal, project, run_id, data,
            key=key(request),
        )

    @api.post("/v1/projects/{project}/runs/{run_id}/builds/{build_id}/enqueue")
    async def enqueue_build(project: str, run_id: str, build_id: str, request: Request,
                            identity=Depends(authenticated)):
        from .build_preparations import validate_build_input

        data = await request.json()
        validate_contract("ProjectId", project)
        validate_contract("RunId", run_id)
        if not isinstance(build_id, str) or not __import__("re").fullmatch(
            r"bld_[0-9A-HJKMNP-TV-Z]{26}", build_id
        ):
            raise DomainError("VAL-0003", "Invalid build identifier", 422)
        validate_build_input("BuildEnqueueInput", data)
        return await run_in_threadpool(
            build_preparation_service().enqueue, identity.principal, project, run_id, build_id,
            data, key=key(request),
        )

    @api.get("/v1/projects/{project}/approvals/{approval_id}")
    def approval(project: str, approval_id: str, identity=Depends(authenticated)):
        return control.get_approval(identity.principal, project, approval_id)

    @api.get("/v1/projects/{project}/runs/{run_id}/shards")
    def shards(project: str, run_id: str, identity=Depends(authenticated)):
        return control.shards(identity.principal, project, run_id)

    @api.post("/v1/projects/{project}/approvals/{approval_id}/challenge")
    async def challenge(
        project: str,
        approval_id: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        validate_contract("EmptyRequest", await request.json())
        validate_contract("ProjectId", project)
        validate_contract("ApprovalId", approval_id)
        return await run_in_threadpool(
            control.approvals.challenge, identity.principal, project, approval_id
        )

    @api.post("/v1/projects/{project}/approvals/{approval_id}/decision")
    async def decision(
        project: str,
        approval_id: str,
        request: Request,
        identity=Depends(approval_reader),
    ):
        data = await request.json()
        if not (isinstance(data, dict) and set(data) == {"decision", "actionDigest"} and data["decision"] == "reject"):
            validate_contract("ApprovalDecisionInput", data)
        return await run_in_threadpool(
            control.approvals.decide,
            identity.principal,
            project,
            approval_id,
            data["decision"],
            data.get("nonce"),
            identity=identity,
            action_digest=data["actionDigest"],
            key=key(request),
        )

    def workspace_service():
        if workspace is None:
            raise DomainError("SYS-0001", "Workspace admission is not configured", 503)
        return workspace

    @api.get("/v1/projects/{project}/execution-limits")
    def execution_limits(project: str, identity=Depends(authenticated)):
        return workspace_service().execution_limits(identity.principal, project)

    terminal_slots = BoundedSemaphore(32)

    @api.post("/v1/projects/{project}/runs/{run_id}/checkouts/{checkout_id}/git", status_code=201)
    async def propose_git(
        project: str,
        run_id: str,
        checkout_id: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        from .workspace_git import WorkspaceGit

        data = await request.json()
        return await run_in_threadpool(
            WorkspaceGit(workspace_service()).propose,
            identity.principal,
            project,
            run_id,
            checkout_id,
            data,
            key(request),
        )

    @api.get("/v1/projects/{project}/git")
    def list_git_pushes(
        project: str,
        after: str | None = None,
        limit: int = 50,
        identity=Depends(authenticated),
    ):
        from .workspace_git import WorkspaceGit

        return WorkspaceGit(workspace_service()).list_pushes(
            identity.principal, project, after=after, limit=limit
        )

    @api.get("/v1/projects/{project}/git/{operation_id}")
    def get_git(project: str, operation_id: str, identity=Depends(approval_reader)):
        check_review(identity, "git", operation_id)
        from .workspace_git import WorkspaceGit

        return WorkspaceGit(workspace_service()).get(identity.principal, project, operation_id)

    @api.post("/v1/projects/{project}/git/{operation_id}/challenge")
    async def challenge_git(project: str, operation_id: str, request: Request, identity=Depends(authenticated)):
        from .workspace_git import WorkspaceGit

        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(WorkspaceGit(workspace_service()).challenge, identity.principal, project, operation_id)

    @api.post("/v1/projects/{project}/git/{operation_id}/votes")
    async def vote_git(
        project: str, operation_id: str, request: Request, identity=Depends(approval_reader)
    ):
        from .workspace_git import WorkspaceGit

        return await run_in_threadpool(
            WorkspaceGit(workspace_service()).vote,
            identity.principal,
            project,
            operation_id,
            await request.json(),
            login=identity,
        )

    @api.post("/v1/projects/{project}/git/{operation_id}/apply")
    def apply_git(project: str, operation_id: str, identity=Depends(authenticated)):
        from .workspace_git import WorkspaceGit

        return WorkspaceGit(workspace_service()).apply(identity.principal, project, operation_id)

    @api.post("/v1/projects/{project}/git/{operation_id}/reconcile")
    def reconcile_git(project: str, operation_id: str, identity=Depends(authenticated)):
        from .workspace_git import WorkspaceGit

        return WorkspaceGit(workspace_service()).reconcile(
            identity.principal, project, operation_id
        )

    @api.post("/v1/workspaces/{workspace_id}/terminal-tickets", status_code=201)
    async def terminal_ticket(workspace_id: str, request: Request, identity=Depends(authenticated)):
        from .terminal import TerminalService

        data = await request.json()
        return await run_in_threadpool(
            TerminalService(workspace_service(), allowed_origins).issue,
            identity,
            workspace_id,
            data,
            request.headers.get("origin", ""),
        )

    @api.websocket("/v1/workspaces/{workspace_id}/terminals/{session_id}")
    async def terminal_socket(websocket: WebSocket, workspace_id: str, session_id: str):
        from .terminal import TerminalEnding, TerminalService, TerminalText
        import secrets

        origin = websocket.headers.get("origin", "")
        if (
            origin not in allowed_origins
            or websocket.scope.get("query_string")
            or websocket.headers.get("sec-websocket-protocol") != "inv-terminal-v1"
            or len([h for h in websocket.scope["headers"] if h[0] == b"origin"]) != 1
            or len([h for h in websocket.scope["headers"] if h[0] == b"sec-websocket-protocol"])
            != 1
            or sum(len(k) + len(v) for k, v in websocket.scope["headers"]) > 32768
        ):
            await websocket.close(code=4403)
            return
        if not terminal_slots.acquire(blocking=False):
            await websocket.close(code=4429)
            return
        attachment = None
        service = None
        try:
            service = TerminalService(workspace_service(), allowed_origins)
            await websocket.accept(subprotocol="inv-terminal-v1")
            first = await asyncio.wait_for(websocket.receive_text(), timeout=5)
            if len(first) > 200:
                raise DomainError("AUTH-0070", "Terminal authentication frame exceeds bound", 403)
            auth = strict_object(first)
            if not isinstance(auth, dict) or set(auth) != {"ticket"}:
                raise DomainError("AUTH-0070", "Single-use terminal ticket required", 403)
            validate_contract("TerminalTicketAuthFrame", auth)
            attachment = await run_in_threadpool(
                service.redeem, tokens.tenant_id, workspace_id, session_id, auth["ticket"], origin
            )
            text = TerminalText()
            sequence = 0
            # Start from zero on every attachment; never redact only a suffix
            # whose secret/escape prefix was seen by a previous connection.
            data = {
                "sequence": 0,
                "cursor": 0,
                "operation": "poll",
                "dataBase64": "",
                "rows": 24,
                "columns": 80,
                "nonce": secrets.token_hex(32),
            }
            while True:
                if data["cursor"] != text.cursor:
                    raise DomainError(
                        "AUTH-0070", "Terminal cursor must follow acknowledged output", 403
                    )
                try:
                    result = await run_in_threadpool(service.frame, attachment, data)
                except DomainError as error:
                    # A short-lived PTY can vanish before the delivery worker
                    # collects its signed stop. Never replay the input.
                    if not isinstance(error, TerminalEnding) and error.code not in {
                        "NODE-0030", "NODE-0074"
                    }:
                        raise

                    async def completed_output():
                        while True:
                            stdout = await run_in_threadpool(service.final_output, attachment)
                            if stdout is not None:
                                return text.finish(stdout)
                            await asyncio.sleep(0.25)

                    # Normal delivery polls every ten seconds. Waiting is
                    # bounded separately from the final browser write.
                    output = await asyncio.wait_for(completed_output(), timeout=15)
                    finished = True
                else:
                    output = text.accept(result)
                    sequence = result["sequence"]
                    finished = False
                browser_output = {
                    "sessionId": session_id,
                    "sequence": sequence,
                    "cursor": text.cursor,
                    "text": output,
                    "outputMode": "redacted-complete-lines",
                }
                validate_contract("TerminalBrowserOutput", browser_output)
                await asyncio.wait_for(
                    websocket.send_json(browser_output),
                    timeout=2,
                )
                if finished:
                    await asyncio.wait_for(websocket.close(code=1000), timeout=2)
                    return
                try:
                    raw = await asyncio.wait_for(websocket.receive_text(), timeout=0.5)
                    if len(raw) > 8192:
                        raise DomainError("VAL-0003", "Terminal frame exceeds bound", 422)
                    data = strict_object(raw)
                    validate_contract("TerminalFrameInput", data)
                except asyncio.TimeoutError:
                    data = {
                        "sequence": 0,
                        "cursor": text.cursor,
                        "operation": "poll",
                        "dataBase64": "",
                        "rows": 24,
                        "columns": 80,
                        "nonce": secrets.token_hex(32),
                    }
        except WebSocketDisconnect:
            return
        except (asyncio.TimeoutError, DomainError, ValueError, TypeError) as error:
            incomplete = attachment is not None and isinstance(error, (asyncio.TimeoutError, ValueError))
            code = 1011 if incomplete else 4403
            try:
                await asyncio.wait_for(websocket.close(code=code), timeout=2)
            except (RuntimeError, asyncio.TimeoutError):
                pass
        except Exception:
            # Never put raw frames, credentials or driver exceptions on the wire.
            try:
                await asyncio.wait_for(websocket.close(code=1011), timeout=2)
            except (RuntimeError, asyncio.TimeoutError):
                pass
        finally:
            if attachment is not None:
                try:
                    await run_in_threadpool(service.release, attachment)
                except Exception:
                    pass  # Durable lease expires; this never grants a new execution.
            terminal_slots.release()

    @api.get("/v1/projects/{project}/runs/{run_id}/checkouts/{checkout_id}/files")
    def checkout_files(
        project: str, run_id: str, checkout_id: str, identity=Depends(authenticated)
    ):
        from .workspace_editor import WorkspaceEditor

        return WorkspaceEditor(workspace_service()).get(
            identity.principal, project, run_id, checkout_id
        )

    @api.post("/v1/projects/{project}/runs/{run_id}/checkouts/{checkout_id}/files")
    async def edit_checkout_files(
        project: str,
        run_id: str,
        checkout_id: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        from .workspace_editor import WorkspaceEditor

        data = await request.json()
        return await run_in_threadpool(
            WorkspaceEditor(workspace_service()).edit,
            identity.principal,
            project,
            run_id,
            checkout_id,
            data,
            key(request),
        )

    def business_service():
        from .business_handoff import BusinessHandoff

        return BusinessHandoff(workspace_service())

    @api.get("/v1/projects/{project}/permission")
    def business_permission(project: str, identity=Depends(authenticated)):
        from .business_auth import permission

        with database.transaction(identity.principal.tenant_id) as conn:
            effective = control.grant(conn, identity.principal, project)
            value = permission(conn, project, identity.principal.subject_id, linked=True)
            return {
                "projectId": project,
                "userId": value["userId"],
                "roleCode": value["roleCode"],
                "canRequest": effective["can_request"],
                "canApprove": effective["can_approve"],
            }

    @api.post("/v1/workspaces/{workspace_id}/edit-lock", status_code=201)
    async def stop_business_editing(
        workspace_id: str, request: Request, identity=Depends(authenticated)
    ):
        return await run_in_threadpool(
            business_service().stop,
            identity.principal,
            workspace_id,
            await request.json(),
            key(request),
        )

    @api.delete("/v1/edit-locks/{lock_id}")
    async def release_business_editing(
        lock_id: str, request: Request, identity=Depends(authenticated)
    ):
        return await run_in_threadpool(
            business_service().release, identity.principal, lock_id, key(request)
        )

    @api.post("/v1/runs/{run_id}/bindings", status_code=201)
    async def prepare_business_binding(
        run_id: str, request: Request, identity=Depends(authenticated)
    ):
        return await run_in_threadpool(
            business_service().prepare,
            identity.principal,
            run_id,
            await request.json(),
            key(request),
        )

    @api.get("/v1/bindings/{binding_id}")
    def business_binding(binding_id: str, identity=Depends(authenticated)):
        return business_service().get(identity.principal, binding_id)

    @api.post("/v1/bindings/{binding_id}/approval")
    async def business_approval(binding_id: str, request: Request, identity=Depends(authenticated)):
        return await run_in_threadpool(
            business_service().approved, identity.principal, binding_id, await request.json()
        )

    @api.post("/v1/bindings/{binding_id}/enqueue", status_code=202)
    async def enqueue_business_binding(
        binding_id: str, request: Request, identity=Depends(authenticated)
    ):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(
            business_service().enqueue, identity.principal, binding_id, key(request)
        )

    @api.post("/v1/bindings/{binding_id}/reconcile")
    async def reconcile_business_binding(
        binding_id: str, request: Request, identity=Depends(authenticated)
    ):
        validate_contract("EmptyRequest", await request.json())
        return await run_in_threadpool(
            business_service().reconcile, identity.principal, binding_id, key(request)
        )

    @api.post("/v1/bindings/{binding_id}/state")
    async def reject_business_state(
        binding_id: str, request: Request, identity=Depends(authenticated)
    ):
        await run_in_threadpool(business_service().get, identity.principal, binding_id)
        raise DomainError("AUTH-0045", "Binding state is derived from execution evidence", 403)

    def first_workspace_service():
        from .workspace_start import WorkspaceStart

        return WorkspaceStart(workspace_service())

    def workspace_recovery_service():
        from .workspace_recovery import WorkspaceRecoveryService

        service = workspace_service()
        recovery = getattr(service, "recovery", None)
        if recovery is None:
            raise DomainError("SYS-0001", "Workspace recovery is not configured", 503)
        return WorkspaceRecoveryService(recovery, service.working)

    @api.post("/v1/projects/{project}/runs/{run_id}/restores/{restore_id}", status_code=201)
    async def restore_workspace(
        project: str,
        run_id: str,
        restore_id: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        return await run_in_threadpool(
            workspace_recovery_service().restore,
            identity.principal,
            project,
            run_id,
            restore_id,
            await request.json(),
        )

    @api.post(
        "/v1/projects/{project}/runs/{run_id}/restores/{restore_id}/checkouts/{checkout_id}",
        status_code=201,
    )
    async def checkout_restored_workspace(
        project: str,
        run_id: str,
        restore_id: str,
        checkout_id: str,
        request: Request,
        identity=Depends(authenticated),
    ):
        return await run_in_threadpool(
            workspace_recovery_service().checkout,
            identity.principal,
            project,
            run_id,
            restore_id,
            checkout_id,
            await request.json(),
        )

    @api.post("/v1/projects/{project}/runs/{run_id}/start/prepare", status_code=201)
    async def prepare_first_workspace(
        project: str, run_id: str, request: Request, identity=Depends(authenticated)
    ):
        return await run_in_threadpool(
            first_workspace_service().prepare,
            identity.principal,
            project,
            run_id,
            await request.json(),
            key(request),
        )

    @api.post("/v1/projects/{project}/runs/{run_id}/start/enqueue", status_code=202)
    async def enqueue_first_workspace(
        project: str, run_id: str, request: Request, identity=Depends(authenticated)
    ):
        return await run_in_threadpool(
            first_workspace_service().enqueue,
            identity.principal,
            project,
            run_id,
            await request.json(),
            key(request),
        )

    @api.get("/v1/projects/{project}/start-readiness")
    def first_workspace_readiness(
        project: str, workspaceId: str, identity=Depends(authenticated)
    ):
        return first_workspace_service().readiness(identity.principal, project, workspaceId)

    @api.get("/v1/projects/{project}/runs/{run_id}/start")
    def first_workspace_input(project: str, run_id: str, identity=Depends(authenticated)):
        return first_workspace_service().get(identity.principal, project, run_id)

    @api.get("/v1/projects/{project}/runs/{run_id}/starts/{start_id}")
    def first_workspace_status(
        project: str, run_id: str, start_id: str, identity=Depends(authenticated)
    ):
        return first_workspace_service().get(identity.principal, project, run_id, start_id)

    @api.post("/v1/projects/{project}/runs/{run_id}/resume/prepare", status_code=201)
    async def prepare_workspace(
        project: str, run_id: str, request: Request, identity=Depends(authenticated)
    ):
        data = await request.json()
        return await run_in_threadpool(
            workspace_service().prepare, identity.principal, project, run_id, data, key(request)
        )

    @api.post("/v1/projects/{project}/runs/{run_id}/resume/enqueue", status_code=202)
    async def enqueue_workspace(
        project: str, run_id: str, request: Request, identity=Depends(authenticated)
    ):
        data = await request.json()
        return await run_in_threadpool(
            workspace_service().enqueue, identity.principal, project, run_id, data, key(request)
        )

    @api.get("/v1/projects/{project}/runs/{run_id}/resumptions/current")
    def current_resumption(project: str, run_id: str, identity=Depends(authenticated)):
        return workspace_service().current_resumption(identity.principal, project, run_id)

    @api.get("/v1/projects/{project}/runs/{run_id}/resumptions/{resume_id}")
    def workspace_status(
        project: str, run_id: str, resume_id: str, identity=Depends(authenticated)
    ):
        return workspace_service().get(identity.principal, project, run_id, resume_id)

    @api.get("/v1/projects/{project}/runs/{run_id}/events")
    async def events(project: str, run_id: str, request: Request, identity=Depends(authenticated)):
        cursor = request.headers.get("last-event-id")
        await run_in_threadpool(control.events, identity.principal, project, run_id, cursor)
        bearer = request.headers["authorization"][7:]

        async def stream():
            current, deadline = cursor, time.monotonic() + 25
            while time.monotonic() < deadline:
                try:
                    fresh = await run_in_threadpool(tokens.verify, bearer)
                    if fresh.principal != identity.principal:
                        return
                    pending = await run_in_threadpool(
                        control.events, fresh.principal, project, run_id, current
                    )
                except Exception:
                    yield 'event: inv.stream.closed\ndata: {"reason":"authorization-or-service-unavailable"}\n\n'
                    return
                for item in pending:
                    current = item["id"]
                    item["serverTime"] = datetime.now(timezone.utc).isoformat()
                    yield "id: " + current + "\nevent: inv.event\ndata: " + json.dumps(
                        item, separators=(",", ":")
                    ) + "\n\n"
                if len(pending) < 200:
                    yield ": keepalive\n\n"
                    await asyncio.sleep(1)
            yield ": reconnect\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no",
                     "serverTime": datetime.now(timezone.utc).isoformat()},
        )

    return api


app = create_app()


def create_configured_app():
    """Production factory: explicit operator configuration, never seeded demo data."""
    try:
        settings = strict_object(trusted_file(os.environ["INV_API_CONFIG"]))
        if "approvalOnly" in settings:
            # A separate composition, before constructing any business or node services.
            from .approval_only import configured
            return configured(settings, os.environ)
        if (
            not {"identity"}
            <= settings.keys()
            <= {
                "identity",
                "allowedOrigins",
                "approvalLogin",
                "workspace",
                "business",
                "modelRegistryPolicy",
                "modelVerifier",
                "placementShortCommit",
                "configurationReadiness",
                "buildCapsuleProviderId",
                "buildPlanAuthority",
                "storageSample",
                "userUploads",
            }
        ):
            raise ValueError()
        identity = AccessTokens(**settings["identity"])
        registry_policy = None
        if "modelRegistryPolicy" in settings:
            from .model_registry_config import configured_registry_policy

            registry_policy = configured_registry_policy(settings["modelRegistryPolicy"])
        database = Database(
            os.environ["INV_RUNTIME_DSN"],
            recovery_epoch=os.environ["INV_RECOVERY_EPOCH"],
            registry_binding_policy=registry_policy,
            placement_short_commit=settings.get("placementShortCommit", False),
        )
        if "approvalLogin" in settings:
            from .single_approval import configure
            configure(database, settings["approvalLogin"], settings.get("allowedOrigins", []))
        workspace = None
        if "workspace" in settings:
            from .workspace_config import configured_workspace

            workspace = configured_workspace(database, identity.tenant_id, settings["workspace"])
        business = None
        denial_engine = None
        if "business" in settings:
            if settings["business"] is not True:
                raise ValueError()
            from .business_surface import configured_business
            from .deployment_approval import DeploymentDecisions

            business = configured_business(database, identity)
            business.state.working = workspace.working if workspace is not None else None
            business.state.deployment_decision = DeploymentDecisions(database).decide
            if workspace is not None:
                from .workspace_git import WorkspaceGit

                business.state.model_git_source = WorkspaceGit(workspace).model_source
            denial_engine = getattr(business.state, "denial_engine", None)
        model_retry = None
        if "modelVerifier" in settings:
            from .model_replica import SignedModelVerifier
            from .model_registry_config import configured_model_roots
            from .model_retry import ModelRetryStore

            model_retry = ModelRetryStore(
                database,
                SignedModelVerifier(
                    workspace.runtime.client if workspace else None,
                    **configured_model_roots(settings["modelVerifier"]),
                ),
            )
        from .configuration_readiness import configured_s01_readiness
        from .object_store_config import (
            configured_object_store,
            parse_object_store_configuration,
            unresolved_object_store,
        )

        readiness_settings = settings.get("configurationReadiness")
        unresolved_settings = configured_s01_readiness(readiness_settings)
        remote_object_store = None
        if isinstance(readiness_settings, dict) and "objectStore" in readiness_settings:
            object_store_configuration = parse_object_store_configuration(
                readiness_settings["objectStore"]
            )
            if not unresolved_object_store(object_store_configuration):
                remote_object_store = configured_object_store(object_store_configuration)
        object_stores = _configured_object_stores(workspace, remote_object_store)
        enabled = settings.get("userUploads", False)
        if type(enabled) is not bool:
            raise ValueError()
        if enabled:
            from .user_upload_maintenance import check_deployment
            if business is not None:
                from .stored_models import StoredModels
                from .model_commit import ModelManifestStore
                files = StoredModels(database, object_stores)
                business.state.measure_stored_model = files.measure
                business.state.dataset_file_matches = files.dataset_file_matches
                business.state.stored_commitments = ModelManifestStore(database, files)

            try:
                check_deployment(database, identity.tenant_id, remote_object_store)
            except Exception:
                # The authenticated limits and begin routes recheck on demand.
                import logging

                logging.getLogger(__name__).warning("New file uploads unavailable at startup")
        from .build_product_runtime import TrustedBuildAdmissionEntry

        build_preparations = None
        if "buildCapsuleProviderId" in settings:
            from .build_execution import PRODUCT_ENABLE_SETTING, PRODUCT_ENABLE_VALUE
            from .build_preparations import (
                BuildPreparationService,
                configured_build_plan_authority,
            )

            plan_authority = None
            if os.environ.get(PRODUCT_ENABLE_SETTING) == PRODUCT_ENABLE_VALUE:
                plan_authority = configured_build_plan_authority(
                    database,
                    settings.get("buildPlanAuthority"),
                    environment=os.environ,
                )

            build_preparations = BuildPreparationService(
                database,
                object_stores.resolve(settings["buildCapsuleProviderId"]),
                plan_factory=plan_authority,
            )

        storage_sample_collector = None
        if "storageSample" in settings:
            from .storage_check_collect import configured_storage_sample_collector

            if denial_engine is None:
                # The collect surface records AUTH/SEC refusals, and the recorder
                # needs the app-role engine the business composition builds. Without
                # it an audited refusal would quietly write nothing, so the process
                # refuses to start instead (Codex r1 F4).
                raise ValueError(
                    "Storage sample collection requires the business surface for"
                    " catalogue reads and denial recording"
                )
            storage_sample_collector = configured_storage_sample_collector(
                database, settings["storageSample"], denial_engine
            )

        return create_app(
            database,
            identity,
            allowed_origins=settings.get("allowedOrigins", []),
            workspace=workspace,
            business=business,
            model_retry=model_retry,
            unresolved_settings=unresolved_settings,
            object_stores=object_stores,
            build_admission_entry=TrustedBuildAdmissionEntry(database),
            upload_provider=remote_object_store if enabled else None,
            monitor_uploads=enabled,
            build_preparations=build_preparations,
            storage_sample_collector=storage_sample_collector,
            denial_engine=denial_engine,
        )
    except Exception:
        raise RuntimeError(
            "Explicit Control Plane identity/database/Workspace configuration unavailable"
        ) from None


def main():
    import uvicorn

    uvicorn.run(
        create_configured_app(),
        host="127.0.0.1",
        port=8080,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=64,
        ws="websockets",
        ws_max_size=8192,
        ws_max_queue=1,
        ws_per_message_deflate=False,
        timeout_keep_alive=5,
        h11_max_incomplete_event_size=32768,
    )
