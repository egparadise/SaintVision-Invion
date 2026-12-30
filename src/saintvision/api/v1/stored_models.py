"""Server file measurements never authorize a node replica."""
from uuid import UUID

from fastapi import Depends, Header, Request
from pydantic import Field
from sqlalchemy import text

from ...db.session import make_session_factory, tenant_scope
from ...identity.principal import Principal
from .. import schemas
from ..deps import get_principal
from ..problem import AUTH_PROJECT, GRAPH_PRECONDITION, CanonicalProblem
from ..schemas import Strict
from .lineage_query import _version_in_project
from .model_versions import _require_approval, _require_idempotency_key

KIND = "stored-object-v1"
PATH = "/projects/{project_id}/models/{model_id}/versions/{version}/storage-measurement"


class File(Strict):
    uri: str = Field(alias="fileUri", pattern=r"^inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}$")


def _refuse():
    raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Verified stored model file required.")


def inspect_file(request, principal, project_id, model_id, version, file_uri=None, key=None):
    with make_session_factory(request.app.state.engine)() as session, session.begin(), tenant_scope(
        session, principal.tenant_id
    ):
        _require_approval(session, principal=principal, project_id=project_id)
        row = _version_in_project(session, tenant_id=principal.tenant_id, project_id=project_id,
                                  model_id=model_id, version=version)
        if file_uri is None:
            if row.stored_measurement_id is None:
                return None
            bound = session.execute(text("""
                SELECT object_id,version_id FROM public.stored_model_measurements WHERE
                tenant_id=:t AND project_id=:p AND model_version_id=:v AND measurement_id=:m
            """), dict(t=principal.tenant_id, p=project_id, v=row.model_version_id,
                       m=row.stored_measurement_id)).one_or_none()
            if not bound:
                _refuse()
            obj, ver = bound
        else:
            try:
                obj, ver = map(UUID, file_uri.removeprefix("inv://files/").split("/"))
            except ValueError:
                _refuse()
            if file_uri != f"inv://files/{obj}/{ver}":
                _refuse()
        mid, version_id, digest, size = (row.stored_measurement_id, row.model_version_id,
                                         row.content_sha256, row.byte_size)
    worker = getattr(request.app.state, "measure_stored_model", None)
    if worker is None:
        _refuse()
    from inv.errors import DomainError
    try:
        result = worker(tenant=principal.tenant_id, subject=principal.external_subject,
                        user=principal.user_id, project=project_id, model_version=version_id,
                        obj=obj, version=ver, expected_hash=digest, expected_size=size,
                        bind=file_uri is not None, key=key)
    except DomainError as exc:
        if exc.status == 403:
            raise CanonicalProblem(AUTH_PROJECT, 403, "Current project approval permission required.") from None
        _refuse()
    except (OSError, LookupError, ValueError):
        _refuse()
    with make_session_factory(request.app.state.engine)() as session, session.begin(), tenant_scope(
        session, principal.tenant_id
    ):
        measured_at = session.scalar(text("""
            SELECT measured_at FROM public.stored_model_measurements
            WHERE tenant_id=:t AND project_id=:p AND model_version_id=:v AND measurement_id=:m
        """), dict(t=principal.tenant_id, p=project_id, v=version_id, m=result or mid))
        if measured_at is None:
            _refuse()
    return {"measurementId": result or mid, "evidenceKind": KIND,
            "measuredAt": measured_at, "evidenceScope": "stored-bytes-at-measurement",
            "modelVersionId": version_id, "fileUri": f"inv://files/{obj}/{ver}",
            "contentSha256": digest, "byteSize": size, "provesNodeReadiness": False}


def measure_stored_model(request: Request, project_id: str, model_id: str, version: str,
                         payload: File, principal: Principal = Depends(get_principal),
                         key: str | None = Header(None, alias="Idempotency-Key")):
    return inspect_file(request, principal, project_id, model_id, version, payload.uri,
                        _require_idempotency_key(key))


def commit_stored_model(request: Request, project_id: str, model_id: str, version: str,
                        payload: schemas.StoredCommitmentRequest, principal: Principal = Depends(get_principal),
                        key: str | None = Header(None, alias="Idempotency-Key")):
    key = _require_idempotency_key(key)
    store = getattr(request.app.state, "stored_commitments", None)
    if store is None:
        _refuse()
    with make_session_factory(request.app.state.engine).begin() as session, tenant_scope(session, principal.tenant_id):
        _require_approval(session, principal=principal, project_id=project_id)
        row = _version_in_project(session, tenant_id=principal.tenant_id, project_id=project_id,
                                  model_id=model_id, version=version)
        item = session.execute(text("""
            SELECT object_id,version_id,content_sha256,byte_size FROM public.stored_model_measurements
            WHERE tenant_id=:t AND project_id=:p AND model_version_id=:v AND measurement_id=:m
            AND public.model_execution_confirmed(:v)
        """), dict(t=principal.tenant_id, p=project_id, v=row.model_version_id,
                   m=row.stored_measurement_id)).one_or_none()
        if not item or (item.content_sha256, item.byte_size) != (row.content_sha256, row.byte_size):
            _refuse()
        evidence = dict(modelVersionId=row.model_version_id, measurementId=row.stored_measurement_id,
                        evidenceKind=KIND, provesNodeReadiness=False, contentSha256=item.content_sha256,
                        byteSize=item.byte_size, fileUri=f"inv://files/{item.object_id}/{item.version_id}")
        run = row.produced_by_run_id
    from inv.errors import DomainError
    try:
        return store.commit(principal, project_id, run, (model_id, version, payload.model_dump(by_alias=True)),
                            evidence, key=key)
    except (DomainError, OSError, LookupError, ValueError):
        _refuse()


def register(router):
    router.add_api_route(PATH.replace("storage-measurement", "storage-commitment"), commit_stored_model,
                         methods=["POST"], status_code=201, response_model=schemas.StoredCommitmentResponse)
    router.add_api_route(PATH, measure_stored_model, methods=["POST"], status_code=201)
