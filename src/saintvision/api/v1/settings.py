"""Settings endpoints: who may do what, and what each machine offers.

The screens Gemini builds call these. Two conventions run through all of them,
and both exist because a settings screen that lies is worse than one that fails.

**Every write returns the effective result, not an acknowledgement.** Setting a
role returns what that user may now do — ``canRequest``, ``canApprove`` — rather
than echoing the role back. The role alone does not decide it: a suspended user
with the ``owner`` role may do nothing, and a screen that renders the role it
just sent shows a permission the platform will refuse. Returning the computed
answer means the screen cannot disagree with the kernel.

**Every quantity carries its unit.** A field named ``offeredQuantity`` beside a
field named ``unit`` is not decoration — the same machine can be described in
GiB by one screen and bytes by another, and the conversion happens once, at this
boundary, in ``saintvision.units``.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from ...config import Settings
from ...db.models import Workspace
from ...errors import RES_NODE_NOT_FOUND, InvError
from ...identity.principal import Principal
from ...services import settings as settings_service
from ...services.audit import record_event
from .. import schemas
from ..deps import (
    get_now,
    get_principal,
    get_session,
    get_settings,
    optional_idempotent_write,
)

router = APIRouter(prefix="/v1", tags=["settings"])


def _audit(session, request, principal, action, detail, now):
    record_event(
        session,
        now=now,
        actor_type="user",
        actor_id=principal.user_id,
        action=action,
        outcome="allow",
        tenant_id=principal.tenant_id,
        trace_id=getattr(request.state, "trace_id", None),
        detail=detail,
    )


# --------------------------------------------------------------------------
# Permission, read the same way the kernel reads it
# --------------------------------------------------------------------------


@router.get("/projects/{project_id}/permissions/me")
def read_my_permission(
    project_id: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    """What the caller may do here.

    A screen calls this to decide which controls to show. It is the same
    function every write is guarded by, so the controls shown and the controls
    that work cannot drift apart.
    """
    from ...services.projects import require_project_access

    return require_project_access(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
    )


@router.get("/projects/{project_id}/members")
def list_members(
    project_id: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    from ...services.projects import require_project_access

    require_project_access(
        session, tenant_id=principal.tenant_id, project_id=project_id, user_id=principal.user_id
    )
    members = settings_service.list_members(
        session, tenant_id=principal.tenant_id, project_id=project_id
    )
    return {
        "projectId": project_id,
        "members": members,
        # So a screen can render the choices without hardcoding them, and so a
        # new role cannot appear in a dropdown the platform does not accept.
        "roles": list(settings_service.PROJECT_ROLES),
    }


@router.put(
    "/projects/{project_id}/members/{user_id}",
    response_model=schemas.MemberRoleResultResponse,
)
def set_member_role(
    project_id: str,
    user_id: str,
    payload: schemas.MemberRoleRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Grant or change a membership, and return what it now permits."""
    request_body = {
        "projectId": project_id,
        "userId": user_id,
        "roleCode": payload.role_code,
    }
    settings_service.require_administrator(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/projects/{project_id}/members/{user_id}",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
        project_id=project_id,
    ) as (replay, finish):
        if replay is not None:
            return replay
        result = settings_service.set_member_role(
            session,
            tenant_id=principal.tenant_id,
            project_id=project_id,
            user_id=user_id,
            role_code=payload.role_code,
            acting_user_id=principal.user_id,
            now=now,
        )
        _audit(session, request, principal, "project.member.role_set", request_body, now)
        finish(result)
        return result


from contextlib import ExitStack, contextmanager
from time import monotonic, sleep
from ..problem import CanonicalProblem


def removal_stack():
    with ExitStack() as stack:
        yield stack


@router.delete(
    "/projects/{project_id}/members/{user_id}",
    status_code=200,
    response_model=schemas.ProjectMemberRemovalResponse,
)
def remove_member(
    project_id: str,
    user_id: str,
    request: Request,
    principal: Principal = Depends(get_principal),
    stack: ExitStack = Depends(removal_stack, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    end = monotonic() + settings.business_lock_timeout_ms / 1000
    attempts = 0
    while True:
        budget = int((end - monotonic()) * 1000)
        if budget < 1:
            raise CanonicalProblem("SYS-0001", 503, "Retry.", retryable=True)
        attempts += 1
        try:
            with ExitStack() as current:
                session = current.enter_context(contextmanager(get_session)(request, principal))
                from ..lock_wait import bound_lock_wait
                bound_lock_wait(session, timeout_ms=budget)
                result = _remove(session, request, principal, settings, now, idempotency_key, project_id, user_id, budget)
                stack.enter_context(current.pop_all())
                print("REMOVAL attempts", attempts, flush=True)
                return result
        except CanonicalProblem as problem:
            if problem.code != "SYS-0001" or not problem.retryable or end - monotonic() < .02:
                print("REMOVAL refused", attempts, flush=True)
                raise
            sleep(.01)


def _remove(session, request, principal, settings, now, idempotency_key, project_id, user_id, budget):
    request_body = {"projectId": project_id, "userId": user_id}
    settings_service.require_administrator(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="DELETE /v1/projects/{project_id}/members/{user_id}",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=budget,
        project_id=project_id,
    ) as (replay, finish):
        if replay is not None:
            return replay
        settings_service.remove_member(
            session,
            tenant_id=principal.tenant_id,
            project_id=project_id,
            user_id=user_id,
            acting_user_id=principal.user_id,
        )
        _audit(session, request, principal, "project.member.removed", request_body, now)
        body = {"projectId": project_id, "userId": user_id, "removed": True}
        finish(body)
        return body


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------


@router.put("/users/{user_id}/status", response_model=schemas.UserStatusResponse)
def set_user_status(
    user_id: str,
    payload: schemas.UserStatusRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Suspend or restore a user.

    Effective immediately everywhere, including inside the execution kernel,
    because the kernel reads this row rather than a copy of it.
    """
    request_body = {"userId": user_id, "status": payload.status}
    settings_service.require_global_administrator(
        session,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        permission="users.manage",
        target_user_id=user_id,
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/users/{user_id}/status",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            return replay
        user = settings_service.set_user_status(
            session,
            tenant_id=principal.tenant_id,
            user_id=user_id,
            status=payload.status,
            now=now,
        )
        _audit(session, request, principal, "user.status_set", request_body, now)
        body = {"userId": user.user_id, "status": user.status}
        finish(body)
        return body


@router.put("/projects/{project_id}/status", response_model=schemas.ProjectStatusResponse)
def set_project_status(
    project_id: str,
    payload: schemas.ProjectStatusRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Archive or reactivate a project. Archiving stops execution in it."""
    request_body = {"projectId": project_id, "status": payload.status}
    settings_service.require_administrator(
        session,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        user_id=principal.user_id,
        allow_archived=True,
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/projects/{project_id}/status",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
        project_id=project_id,
    ) as (replay, finish):
        if replay is not None:
            return replay
        project = settings_service.set_project_status(
            session,
            tenant_id=principal.tenant_id,
            project_id=project_id,
            status=payload.status,
            acting_user_id=principal.user_id,
        )
        _audit(session, request, principal, "project.status_set", request_body, now)
        body = {"projectId": project.project_id, "status": project.status}
        finish(body)
        return body


@router.put(
    "/workspaces/{workspace_id}/status",
    response_model=schemas.WorkspaceStatusResponse,
)
def set_workspace_status(
    workspace_id: str,
    payload: schemas.WorkspaceStatusRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    request_body = {"workspaceId": workspace_id, "status": payload.status}
    workspace_for_access = session.get(Workspace, workspace_id)
    if workspace_for_access is None or workspace_for_access.tenant_id != principal.tenant_id:
        raise InvError(RES_NODE_NOT_FOUND, "workspace not found")
    settings_service.require_administrator(
        session,
        tenant_id=principal.tenant_id,
        project_id=workspace_for_access.project_id,
        user_id=principal.user_id,
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/workspaces/{workspace_id}/status",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            settings_service.lock_project(session, principal.tenant_id, workspace_for_access.project_id)
            settings_service.require_administrator(
                session, tenant_id=principal.tenant_id, project_id=workspace_for_access.project_id,
                user_id=principal.user_id,
            )
            return replay
        workspace = settings_service.set_workspace_status(
            session,
            tenant_id=principal.tenant_id,
            workspace_id=workspace_id,
            status=payload.status,
            acting_user_id=principal.user_id,
            now=now,
        )
        if getattr(request.app.state, "integrated", False) and payload.status == "ready":
            from ..workspace_prepare import prepare
            prepare(getattr(request.app.state, "working", None), workspace_id)
        _audit(session, request, principal, "workspace.status_set", request_body, now)
        body = {
            "workspaceId": workspace.workspace_id,
            "status": workspace.status,
            "allowedNext": sorted(
                settings_service.WORKSPACE_TRANSITIONS.get(workspace.status, ())
            ),
        }
        finish(body)
        return body


# --------------------------------------------------------------------------
# What a machine offers
# --------------------------------------------------------------------------


@router.get("/nodes/{node_id}/offers")
def read_node_offers(
    node_id: str,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    now: dt.datetime = Depends(get_now),
) -> dict:
    """Everything this machine offers, beside everything it has."""
    return {
        "nodeId": node_id,
        "capabilities": settings_service.node_offers(
            session, tenant_id=principal.tenant_id, node_id=node_id, now=now
        ),
    }


@router.put(
    "/capabilities/{capability_id}/offer",
    response_model=schemas.ResourceOfferResultResponse,
    response_model_exclude_unset=True,
)
def set_resource_offer(
    capability_id: str,
    payload: schemas.ResourceOfferRequest,
    request: Request,
    principal: Principal = Depends(get_principal),
    session: Session = Depends(get_session, scope="function"),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict:
    """Change how much of one capability the platform may use.

    The caller sends whatever unit its screen uses; the conversion happens here
    and the response states the canonical unit the platform stored. A screen
    that sends GiB and a screen that sends bytes describe the same machine.
    """
    request_body = {
        "capabilityId": capability_id,
        "offeredQuantity": payload.offered_quantity,
        "unit": payload.unit,
    }
    settings_service.require_global_administrator(
        session,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        permission="resources.manage",
    )
    with optional_idempotent_write(
        session,
        principal=principal,
        endpoint="PUT /v1/capabilities/{capability_id}/offer",
        idempotency_key=idempotency_key,
        payload=request_body,
        now=now,
        ttl_seconds=settings.idempotency_ttl_seconds,
        lock_timeout_ms=settings.business_lock_timeout_ms,
    ) as (replay, finish):
        if replay is not None:
            return replay
        result = settings_service.set_resource_offer(
            session,
            tenant_id=principal.tenant_id,
            capability_id=capability_id,
            acting_user_id=principal.user_id,
            offered_quantity=payload.offered_quantity,
            unit=payload.unit,
            now=now,
        )
        _audit(
            session,
            request,
            principal,
            "node.offer_set",
            {
                "capabilityId": capability_id,
                "offeredQuantity": result["offeredQuantity"],
                "unit": result["unit"],
            },
            now,
        )
        finish(result)
        return result
