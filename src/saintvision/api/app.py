"""FastAPI application.

Boundaries kept: identity, resource and storage are separate routers over
separate service modules (PLAN-BACKEND-001). Everything shared by requests —
trace propagation, tenant scope, error shape, audit of denials — lives in the
middleware and the dependencies, not repeated per endpoint.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from ..config import Settings, unresolved_s01_settings
from ..db.partitions import PartitionExhausted, assert_partitions_available
from ..errors import PROBLEM_CONTENT_TYPE, VAL_SCHEMA, InvError
from ..ids import is_id, is_trace_id, new_span_id, new_trace_id
from ..identity.principal import PrincipalVerifier
from ..services.audit import record_denial_out_of_band
from . import denial_recorder
from .audit_action import audit_action
from .problem import canonical_response, install_canonical_problem_handler, legacy_not_found_problem
from .v1 import adapters as adapters_router
from .v1 import nodes as nodes_router
from .v1 import pools as pools_router
from .v1 import projects as projects_router
from .v1 import readiness as readiness_router
from .v1 import release_acceptance as release_acceptance_router
from .v1 import release_manifests as release_manifests_router
from .v1 import settings as settings_router
from .v1 import storage as storage_router
from .v1 import storage_project as storage_project_router

TRACEPARENT_VERSION = "00"


def parse_traceparent(header: str | None) -> str:
    """Extract the trace-id from a W3C traceparent, or mint a new one.

    ADR-004: traceparent is the wire format; runId/stepId are business keys and
    are never used as trace or span IDs.
    """
    if header:
        parts = header.split("-")
        # An all-zero trace-id or parent-id is invalid per W3C and is treated as absent
        # rather than propagated, or every such request would share one trace.
        if (
            len(parts) >= 3
            and parts[0] == TRACEPARENT_VERSION
            and is_trace_id(parts[1])
            and parts[1] != "0" * 32
            and parts[2] != "0" * 16
        ):
            return parts[1]
    return new_trace_id()


def create_app(
    *,
    engine: Engine,
    settings: Settings,
    verifier: PrincipalVerifier,
    clock: Callable[[], dt.datetime] | None = None,
    check_partitions_on_startup: bool = True,
) -> FastAPI:
    now = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    app = FastAPI(
        title="Saint Vision INV Control Plane",
        version="0.1.0",
        docs_url="/v1/docs",
        openapi_url="/v1/openapi.json",
    )
    app.state.engine = engine
    app.state.settings = settings
    app.state.verifier = verifier
    app.state.clock = now

    @app.on_event("startup")
    def _startup() -> None:
        # CR-06: refuse to serve rather than discover an exhausted partition at
        # the first insert, which would stop Runs from completing.
        if check_partitions_on_startup:
            with engine.connect() as connection:
                assert_partitions_available(
                    connection,
                    now=now(),
                    minimum_months=settings.partition_minimum_months,
                )
        app.state.unresolved_settings = unresolved_s01_settings()

    @app.middleware("http")
    async def _trace(request: Request, call_next):
        trace_id = getattr(request.state, "trace_id", None) or parse_traceparent(
            request.headers.get("traceparent")
        )
        request.state.trace_id = trace_id
        response = await call_next(request)
        # W3C forbids an all-zero parent-id: a conforming consumer discards the
        # whole header, trace id included.
        response.headers["traceparent"] = (
            f"{TRACEPARENT_VERSION}-{trace_id}-{new_span_id()}-01"
        )
        return response

    #: Denial categories that are audited (AC-02). Both handlers use the shared
    #: set rather than their own copy -- see ``api/denial_recorder.py``, which the
    #: kernel's handler now calls as well (card 266).
    DENIAL_CATEGORIES = denial_recorder.DENIAL_CATEGORIES

    def _record_denial(request: Request, *, code: str, trace_id: str | None) -> None:
        """Record one denial through the one shared recorder.

        It used to be written here. It moved to ``api/denial_recorder.py`` when the
        kernel needed the same rule: the kernel's handlers write no audit row of
        their own, so the choice was to duplicate ``DENIAL_CATEGORIES``, the
        bounded-action rule and the verified-credential rule, or to share them.
        This function stays as the engine-bound adapter the handlers already call.
        """
        # The two collaborators are resolved here, from this module's names, so a
        # test that patches them on this module still intercepts and the rule
        # itself stays in one file.
        denial_recorder.record_denial(
            engine,
            request,
            code=code,
            trace_id=trace_id,
            now=now,
            writer=record_denial_out_of_band,
            action_for=audit_action,
        )

    def _problem(request: Request, error: InvError, *, trace_id: str) -> JSONResponse:
        body = error.to_problem(trace_id=trace_id, instance=str(request.url.path))
        return JSONResponse(
            status_code=error.status or 500,
            content=body,
            media_type=PROBLEM_CONTENT_TYPE,
            headers={"WWW-Authenticate": "Bearer"} if error.status == 401 else {},
        )

    @app.exception_handler(InvError)
    async def _inv_error(request: Request, exc: InvError) -> JSONResponse:
        # AC-02 requires authentication failures to be recorded. The denial is
        # written in its own transaction so the request rollback cannot erase
        # it, and with the trace id the response carries.
        trace_id = getattr(request.state, "trace_id", None) or new_trace_id()
        not_found = legacy_not_found_problem(exc)
        if not_found is not None:
            return canonical_response(not_found, trace_id=trace_id)
        if exc.category.value in DENIAL_CATEGORIES:
            _record_denial(request, code=exc.code, trace_id=trace_id)
        return _problem(request, exc, trace_id=trace_id)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Field names are safe to return; submitted values are not, so only the
        # locations are echoed.
        locations = [".".join(str(p) for p in err["loc"]) for err in exc.errors()]
        error = InvError(
            VAL_SCHEMA, "request does not match the schema", extra={"fields": locations}
        )
        trace_id = getattr(request.state, "trace_id", None) or new_trace_id()
        return _problem(request, error, trace_id=trace_id)

    @app.get("/v1/health")
    def health() -> dict[str, Any]:
        """Liveness plus the honest configuration state.

        ``unresolvedSettings`` lists the S01-owned values that are still
        undecided, so a reader never has to guess whether OIDC is configured.
        """
        return {
            "status": "ok",
            "unresolvedSettings": unresolved_s01_settings(),
        }

    @app.get("/v1/readiness", response_model=None)
    def readiness() -> dict[str, Any] | JSONResponse:
        """Whether each partitioned table has its monthly partitions, by name, without a gap.

        Counted from this month for ``partition_minimum_months``; nothing else is checked.
        Degraded answers 503, so a probe that reads only the status sees it.
        """
        with engine.connect() as connection:
            try:
                statuses = assert_partitions_available(
                    connection,
                    now=now(),
                    minimum_months=settings.partition_minimum_months,
                )
            except PartitionExhausted as exc:
                return JSONResponse({"status": "degraded", "reason": str(exc)}, status_code=503)
        return {
            "status": "ok",
            "partitions": [{"table": s.table, "monthsAhead": s.months_ahead} for s in statuses],
        }

    # One registration, beside the existing handlers rather than replacing
    # them: legacy InvError stays on existing routes except for the closed set
    # of unambiguous not-found codes translated above.
    # The canonical handler records AUTH/SEC 401/403 through the same recorder
    # as the legacy handler; ``problem.py`` takes it as a callback so it keeps
    # no database dependency.
    install_canonical_problem_handler(app, on_denial=_record_denial)

    app.include_router(nodes_router.router)
    app.include_router(storage_router.router)
    app.include_router(storage_project_router.router)
    app.include_router(pools_router.router)
    app.include_router(settings_router.router)
    app.include_router(adapters_router.router)
    app.include_router(projects_router.router)
    app.include_router(readiness_router.router)
    app.include_router(release_manifests_router.router)
    # Registered so its contract can be exercised, and refused at the door until an
    # operator enables it and the prerequisites exist (design #282 §0-1.5).
    app.include_router(release_acceptance_router.router)
    return app
