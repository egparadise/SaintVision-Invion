"""Project model and evaluation-suite collections."""
from __future__ import annotations

from datetime import timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ...config import Settings
from ...db.models.evaluation import EvalSuite
from ...db.models.lineage import Model
from ...db.session import make_session_factory, tenant_scope
from ...errors import InvError
from ...identity.principal import Principal
from ...ids import new_id
from ...services.audit import record_event
from ...services.evaluation import CaseDefinition, create_suite
from ...services.projects import require_project_access
from ..deps import (
    get_principal, get_settings, replay_or_reserve, serialise_idempotent_write,
    store_idempotent_response,
)
from ..lock_wait import bounded_lock_wait
from ..problem import (
    GRAPH_PRECONDITION, CanonicalProblem, read_bounded_body, strict_json_object,
    translate, validate_strict,
)
from ..schemas import Strict
from .model_versions import TRANSLATION, _require_approval, _require_idempotency_key


class ModelInput(Strict):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^@/\s\x00]+$")
    task: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=4096)


class CaseInput(Strict):
    key: str = Field(min_length=1, max_length=128)
    category: str = Field(min_length=1, max_length=32)
    definition: dict[str, Any]
    forbidden_behaviour: bool = Field(default=False, alias="forbiddenBehaviour")
    weight: int = Field(default=1, ge=1, le=2147483647)


class SuiteInput(Strict):
    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=4096)
    cases: list[CaseInput] = Field(min_length=1, max_length=1000)


def _view(row):
    fields = dict(projectId=row.project_id, name=row.name, description=row.description,
                  createdAt=row.created_at.astimezone(timezone.utc).isoformat())
    if isinstance(row, Model):
        return dict(fields, modelId=row.model_id, task=row.task)
    return dict(fields, suiteId=row.suite_id, version=row.version,
                caseCount=row.case_count, definitionSha256=row.definition_sha256)


def _insert(session, proposal, tenant_id, project_id, now):
    if isinstance(proposal, ModelInput):
        row = Model(model_id=new_id("model"), tenant_id=tenant_id, project_id=project_id,
                    created_at=now, **proposal.model_dump())
        session.add(row)
        session.flush()
        return row
    return create_suite(
        session, tenant_id=tenant_id, project_id=project_id, now=now,
        cases=[CaseDefinition(**case.model_dump()) for case in proposal.cases],
        **proposal.model_dump(exclude={"cases"}),
    )


def _collection(router, path, kind, schema, table, identifier, unique):
    endpoint = "POST /v1" + path

    async def create(
        project_id: str, request: Request,
        principal: Principal = Depends(get_principal),
        settings: Settings = Depends(get_settings),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        factory = make_session_factory(request.app.state.engine)
        tenant = principal.tenant_id
        wait = settings.business_lock_timeout_ms
        access = dict(principal=principal, project_id=project_id)
        with factory.begin() as session, tenant_scope(session, tenant), bounded_lock_wait(session, timeout_ms=wait):
            _require_approval(session, **access)
        key = _require_idempotency_key(idempotency_key)
        proposal = validate_strict(schema, strict_json_object(
            await read_bounded_body(request), content_type=request.headers.get("content-type"),
            content_encoding=request.headers.get("content-encoding"),
        ))
        with factory.begin() as session, tenant_scope(session, tenant), bounded_lock_wait(session, timeout_ms=wait):
            serialise_idempotent_write(session, tenant_id=tenant, endpoint=endpoint,
                                       idempotency_key=key, project_id=project_id)
            _require_approval(session, **access)
            now = request.app.state.clock()
            ledger = dict(**access, endpoint=endpoint, idempotency_key=key,
                          payload=proposal.model_dump(by_alias=True, mode="json"),
                          now=now, ttl_seconds=settings.idempotency_ttl_seconds)
            try:
                replay = replay_or_reserve(session, **ledger)
                if replay is not None:
                    return replay
                row = _insert(session, proposal, tenant, project_id, now)
            except InvError as exc:
                raise translate(exc, table=TRANSLATION) from None
            except IntegrityError as exc:
                if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != unique:
                    raise
                raise CanonicalProblem(GRAPH_PRECONDITION, 409, "That name is unavailable.") from None
            body = _view(row)
            record_event(
                session, now=now, actor_type="user", actor_id=principal.user_id,
                action=kind + ".create", outcome="allow", tenant_id=tenant,
                trace_id=getattr(request.state, "trace_id", None), target_type=kind,
                target_id=getattr(row, identifier.key), detail={"projectId": project_id},
                source_ip=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
            )
            store_idempotent_response(session, **ledger, response_status=201, response_body=body)
            return body

    def listing(
        project_id: str, request: Request, after: str | None = Query(None, max_length=30),
        limit: int = Query(50, ge=1, le=100), principal: Principal = Depends(get_principal),
        settings: Settings = Depends(get_settings),
    ):
        tenant = principal.tenant_id
        factory = make_session_factory(request.app.state.engine)
        with factory.begin() as session, tenant_scope(session, tenant), bounded_lock_wait(
            session, timeout_ms=settings.business_lock_timeout_ms
        ):
            try:
                require_project_access(session, tenant_id=tenant, project_id=project_id,
                                       user_id=principal.user_id)
            except InvError as exc:
                raise translate(exc, table=TRANSLATION) from None
            query = select(table).where(table.tenant_id == tenant, table.project_id == project_id)
            if after is not None:
                query = query.where(identifier > after)
            rows = session.scalars(query.order_by(identifier).limit(limit + 1)).all()
            return {"items": [_view(row) for row in rows[:limit]],
                    "nextCursor": getattr(rows[limit-1], identifier.key) if len(rows) > limit else None}

    router.add_api_route(path, create, methods=["POST"], status_code=201, name="create_" + kind)
    router.add_api_route(path, listing, methods=["GET"], name="list_" + kind + "s")


def register(router: APIRouter) -> None:
    _collection(router, "/projects/{project_id}/models", "model", ModelInput,
                Model, Model.model_id, "uq_models_tenant_id_name")
    _collection(router, "/projects/{project_id}/eval/suites", "eval_suite", SuiteInput,
                EvalSuite, EvalSuite.suite_id, "uq_eval_suites_name_version")
