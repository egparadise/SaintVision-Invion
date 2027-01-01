"""Projects and workspaces: creating them, and seeing the ones you may see.

The entry point for "select a project with a real account". Two things run
through every endpoint here.

**Access is read from the database on every request.** Not from the credential:
a project created a moment ago belongs to the person who created it, and a
membership revoked a moment ago is gone — neither of which a set fixed at
sign-in can express. It is also the same row the execution kernel reads, so the
screen and the kernel cannot disagree about who may do what.

Integrated creation may include a mode-bound approval grant. Assignment still requires
separate node authorization.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.models import Workspace
from ...errors import AUTH_PROJECT_SCOPE, RES_NODE_NOT_FOUND, InvError
from ...identity.principal import Principal
from ...services import projects as project_service
from ...services.audit import record_event
from .. import schemas
from ..deps import (
    get_now,
    get_principal,
    get_session,
    get_settings,
    get_write_session,
    optional_idempotent_write,
)

router = APIRouter(prefix="/v1", tags=["projects"])

# Declared in its own module, added here on purpose: ``BusinessDispatch`` reads
# this router's ``routes``, so a separate top-level router would be registered
# and never reached, and a nested ``include_router`` would only leave a lazy
# placeholder. ``register`` adds the real route.
from . import (  # noqa: E402
    catalog,
    datasets,
    conformance_status,
    context_bundles,
    eval_runs,
    lineage_query,
    model_release,
    model_retention,
    model_deployments,
    deployment_decisions,
    stored_models,
    model_verify,
    model_versions,
    run_records,
    run_seal,
)

catalog.register(router)
datasets.register(router)
model_release.register(router)
lineage_query.register(router)
run_records.register(router)
run_seal.register(router)
context_bundles.register(router)
model_versions.register(router)
conformance_status.register(router)
eval_runs.register(router)
model_retention.register(router)
model_verify.register(router)
model_deployments.register(router)
deployment_decisions.register(router)
stored_models.register(router)


@router.get("/projects", response_model=schemas.ProjectListResponse)
def list_projects(
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    """Every project this caller is a member of, with what they may do in each.

    The role is returned beside ``canRequest``/``canApprove`` rather than
    instead of them: a suspended user keeps their role and may do nothing, so a
    screen rendering the role alone would offer controls the platform refuses.
    """
    items = project_service.list_projects(
        session, tenant_id=principal.tenant_id, user_id=principal.user_id
    )
    return {"projects": items, "count": len(items)}


@router.post(
    "/projects",
    status_code=201,
    response_model=schemas.ProjectCreateResponse,
    response_model_exclude_unset=True,
)
def create_project(
    payload: schemas.ProjectCreateRequest,
    request: Request,
    response: Response,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_write_session, scope="function"),
    now: dt.datetime = Depends(get_now),
    settings: Settings = Depends(get_settings),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Create a project. The creator becomes its owner in the same transaction.

    A project with no members is one nobody can administer, including whoever
    just made it — and that failure shows up a request later, looking like an
    authorisation bug rather than a missing step here.
    """
    with optional_idempotent_write(
        session, principal=principal, endpoint="POST /v1/projects", idempotency_key=idempotency_key,
        payload={"actor": principal.user_id, "request": payload.model_dump(by_alias=True)},
        now=now, ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            project_service.require_project_access(
                session, tenant_id=principal.tenant_id, project_id=replay["projectId"], user_id=principal.user_id
            )
            body = replay
        else:
            body = project_service.create_project(
                session,
                tenant_id=principal.tenant_id,
                code=payload.code,
                display_name=payload.display_name,
                created_by_user_id=principal.user_id,
                now=now,
            )
            detail = {"projectId": body["projectId"], "code": payload.code}
            if session.info.get("integrated") and session.scalar(
                text("SELECT current_setting('inv.new_project_approval',true)")
            ) == body["projectId"]:
                detail["singleOperatorApprovalGranted"] = True
            record_event(
                session,
                now=now,
                actor_type="user",
                actor_id=principal.user_id,
                action="project.created",
                outcome="allow",
                tenant_id=principal.tenant_id,
                trace_id=getattr(request.state, "trace_id", None),
                detail=detail,
            )
            finish(body, 201)
    response.headers["Location"] = f"/v1/projects/{body['projectId']}"
    return body


@router.get("/projects/{project_id}")
def read_project(
    project_id: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    permission = project_service.require_project_access(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
    )
    from ...db.models import Project

    project = session.get(Project, project_id)
    body = project_service.project_body(session, project, tenant_id=principal.tenant_id)
    body["permission"] = permission
    return body


@router.get("/projects/{project_id}/workspaces", response_model=schemas.ProjectWorkspacesResponse)
def list_workspaces(
    project_id: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    items = project_service.list_workspaces(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
    )
    return {"projectId": project_id, "workspaces": items, "count": len(items)}


@router.post(
    "/projects/{project_id}/workspaces",
    status_code=201,
    response_model=schemas.WorkspaceSummaryResponse,
)
def create_workspace(
    project_id: str,
    payload: schemas.WorkspaceCreateRequest,
    request: Request,
    response: Response,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_write_session, scope="function"),
    now: dt.datetime = Depends(get_now),
    settings: Settings = Depends(get_settings),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Report readiness only after verifying the configured checkout storage."""
    permission = project_service.require_project_access(
        session, tenant_id=principal.tenant_id, project_id=project_id, user_id=principal.user_id
    )
    if not permission["canRequest"]:
        raise InvError(AUTH_PROJECT_SCOPE, "workspace creation requires request permission", status=403)
    with optional_idempotent_write(
        session, principal=principal, endpoint="POST /v1/projects/{project_id}/workspaces", idempotency_key=idempotency_key,
        payload=dict(actor=principal.user_id, projectId=project_id, name=payload.name), now=now, ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            body = replay
        else:
            body = project_service.create_workspace(
                session,
                tenant_id=principal.tenant_id,
                project_id=project_id,
                name=payload.name,
                created_by_user_id=principal.user_id,
                now=now,
            )
            if getattr(request.app.state, "working", None) is not None:
                from ..workspace_prepare import prepare
                row = session.get(Workspace, body["workspaceId"])
                prepare(request.app.state.working, row.workspace_id)
                row.status = "ready"
                session.flush()
                body = project_service.workspace_body(row)
            record_event(
                session,
                now=now,
                actor_type="user",
                actor_id=principal.user_id,
                action="workspace.created",
                outcome="allow",
                tenant_id=principal.tenant_id,
                trace_id=getattr(request.state, "trace_id", None),
                detail={"projectId": project_id, "workspaceId": body["workspaceId"]},
            )
            finish(body, 201)
    response.headers["Location"] = f"/v1/workspaces/{body['workspaceId']}"
    return body


@router.put(
    "/workspaces/{workspace_id}/tool",
    response_model=schemas.WorkspaceToolResultResponse,
)
def set_workspace_tool(
    workspace_id: str,
    payload: schemas.WorkspaceToolRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Choose which development tool this workspace uses.

    The response carries the choice **and** whether that tool is usable on this
    machine right now, because the two are different facts with different
    lifetimes: the choice is a property of the workspace and persists, while
    installed-and-signed-in is a property of a node and can change between two
    requests. A screen that shows only the choice will eventually offer to run
    something that cannot run.
    """
    request_body = {"workspaceId": workspace_id, "toolName": payload.tool_name}
    workspace = session.get(Workspace, workspace_id)
    if workspace is None or workspace.tenant_id != principal.tenant_id:
        raise InvError(RES_NODE_NOT_FOUND, "workspace not found")
    permission = project_service.require_project_access(
        session,
        tenant_id=principal.tenant_id,
        project_id=workspace.project_id,
        user_id=principal.user_id,
    )
    if not permission["canRequest"]:
        raise InvError(
            AUTH_PROJECT_SCOPE,
            "this project role may not configure a workspace tool",
            extra={"roleCode": permission["roleCode"]},
        )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/workspaces/{workspace_id}/tool",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            return replay
        body = project_service.set_workspace_tool(
            session,
            tenant_id=principal.tenant_id,
            workspace_id=workspace_id,
            tool_name=payload.tool_name,
            acting_user_id=principal.user_id,
        )
        record_event(
            session,
            now=now,
            actor_type="user",
            actor_id=principal.user_id,
            action="workspace.tool_set",
            outcome="allow",
            tenant_id=principal.tenant_id,
            trace_id=getattr(request.state, "trace_id", None),
            detail=request_body,
        )
        finish(body)
        return body
