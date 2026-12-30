"""Only the authenticated kernel callback may record requests or votes."""
from typing import Literal

from fastapi import Depends, Header, Request
from pydantic import Field
from sqlalchemy.orm import Session

from ...identity.principal import Principal
from ..deps import get_principal, get_session
from ..problem import AUTH_PROJECT, GRAPH_PRECONDITION, CanonicalProblem
from ..schemas import Strict
from .lineage_query import _version_in_project
from .model_versions import _require_idempotency_key

PATH = "/projects/{project_id}/models/{model_id}/versions/{version}/deployment-approvals"


class Proposal(Strict):
    environment: Literal["lab", "staging", "pilot"]
    content_sha256: str = Field(alias="contentSha256", pattern="^[0-9a-f]{64}$")


class Vote(Strict):
    approval_digest: str = Field(alias="approvalDigest", pattern="^[0-9a-f]{64}$")


def _target(request: Request, project_id: str, model_id: str, version: str,
            principal: Principal = Depends(get_principal), session: Session = Depends(get_session, scope="function")):
    decide = getattr(request.app.state, "deployment_decision", None)
    if decide is None:
        raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Kernel deployment approval unavailable.")
    from inv.errors import DomainError
    from ...errors import InvError
    from ...services.projects import require_project_access

    try:
        require_project_access(session, tenant_id=principal.tenant_id, project_id=project_id,
                               user_id=principal.user_id)
    except InvError:
        raise CanonicalProblem(AUTH_PROJECT, 403, "Project access required.") from None
    row = _version_in_project(session, tenant_id=principal.tenant_id, project_id=project_id,
                              model_id=model_id, version=version)

    def submit(*, environment=None, content=None, **kwargs):
        if content is not None and content != row.content_sha256:
            raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Model digest differs.")
        try:
            return decide(tenant=principal.tenant_id, subject=principal.external_subject,
                          user=principal.user_id, project=project_id, model=model_id,
                          version=version, version_id=row.model_version_id, content=row.content_sha256,
                          environment=environment, **kwargs)
        except DomainError as exc:
            if exc.status == 403:
                raise CanonicalProblem(AUTH_PROJECT, 403, "Independent project permission required.") from None
            if exc.status == 503:
                raise CanonicalProblem("SYS-0001", 503, "Decision unavailable.", retryable=True) from None
            raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Decision unavailable or stale.") from None

    return submit


def propose_deployment(payload: Proposal, submit=Depends(_target),
                       key: str | None = Header(None, alias="Idempotency-Key")):
    return submit(environment=payload.environment, content=payload.content_sha256,
                  key=_require_idempotency_key(key))


def review_deployment(approval_id: str, submit=Depends(_target)):
    return submit(approval=approval_id)


def vote_deployment(approval_id: str, payload: Vote, submit=Depends(_target),
                    key: str | None = Header(None, alias="Idempotency-Key")):
    return submit(approval=approval_id, expected=payload.approval_digest, key=_require_idempotency_key(key))


def register(router):
    router.add_api_route(PATH, propose_deployment, methods=["POST"], status_code=201)
    router.add_api_route(PATH + "/{approval_id}", review_deployment, methods=["GET"])
    router.add_api_route(PATH + "/{approval_id}/votes", vote_deployment, methods=["POST"], status_code=201)
