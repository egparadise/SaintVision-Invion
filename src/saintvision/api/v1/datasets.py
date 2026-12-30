"""Project-scoped dataset declarations. External locations are never fetched."""
import re
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ...db.models.lineage import Dataset
from ...db.session import make_session_factory, tenant_scope
from ...errors import InvError
from ...identity.principal import Principal
from ...ids import new_id
from ...services.audit import record_event
from ...services.lineage import register_dataset_version
from .. import schemas
from ..deps import get_principal, replay_or_reserve, serialise_idempotent_write, store_idempotent_response
from ..lock_wait import bounded_lock_wait
from ..problem import GRAPH_PRECONDITION, RES_NOT_FOUND, CanonicalProblem, translate
from .model_versions import TRANSLATION, _require_idempotency_key
from .storage_project import _authorised

BASE = "/projects/{project_id}/datasets"
VERSIONS = BASE + "/{dataset_id}/versions"


def _match(session, request, principal, project, data):
    # No userinfo, query strings, fragments, opaque schemes or escaped delimiters.
    if re.fullmatch(r"(?:https|s3)://[A-Za-z0-9][A-Za-z0-9.-]*(?:/[A-Za-z0-9_.~-]+)+", data.uri):
        return False
    match = re.fullmatch(r"inv://artifacts/(run_[0-9A-HJKMNP-TV-Z]{26})/(art_[0-9A-HJKMNP-TV-Z]{26})", data.uri)
    if match:
        run, artifact = match.groups()
        row = session.execute(text("""
          SELECT a.checksum_sha256,a.byte_size FROM public.artifacts a
          JOIN public.runs r USING (tenant_id,run_id)
          JOIN public.workspaces w ON (w.tenant_id,w.workspace_id)=(r.tenant_id,r.workspace_id)
          WHERE a.tenant_id=:tenant AND w.project_id=:project AND a.run_id=:run
          AND a.artifact_id=:artifact AND a.status='active' AND a.verified_at IS NOT NULL
          FOR SHARE OF a
        """), dict(tenant=principal.tenant_id, project=project, run=run, artifact=artifact)).first()
        if row and tuple(row) == (data.digest, data.size):
            return True
    if data.uri.startswith("inv://files/"):
        lookup = getattr(request.app.state, "dataset_file_matches", None)
        try:
            obj, version = map(UUID, data.uri[12:].split("/"))
        except ValueError:
            pass
        else:
            if lookup and data.uri == f"inv://files/{obj}/{version}" and lookup(
                principal, project, obj, version, data.digest, data.size
            ):
                return True
    raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Dataset location or stored metadata does not match.")


def _write(request, project, principal, data, key, dataset_id=None):
    endpoint = "POST /v1" + (BASE if dataset_id is None else VERSIONS)
    tenant = principal.tenant_id
    settings = request.app.state.settings
    access = dict(principal=principal, project_id=project)
    payload = data.model_dump(by_alias=True)
    with make_session_factory(request.app.state.engine).begin() as session, tenant_scope(
        session, tenant
    ), bounded_lock_wait(session, timeout_ms=settings.business_lock_timeout_ms):
        try:
            _authorised(session, **access)
            key = _require_idempotency_key(key)
            serialise_idempotent_write(session, endpoint=endpoint, tenant_id=tenant,
                                       project_id=project, idempotency_key=key)
            _authorised(session, **access)
            now = request.app.state.clock()
            ledger = dict(**access, endpoint=endpoint, idempotency_key=key, now=now,
                          payload={"datasetId": dataset_id, "data": payload},
                          ttl_seconds=settings.idempotency_ttl_seconds)
            prior = replay_or_reserve(session, **ledger)
            if prior is not None:
                return prior
            if dataset_id is None:
                kind = "dataset"
                identifier = new_id(kind)
                session.add(Dataset(dataset_id=identifier, tenant_id=tenant, project_id=project,
                                    created_at=now, **data.model_dump()))
                session.flush()
                body = dict(payload, datasetId=identifier, projectId=project)
            else:
                parent = session.get(Dataset, dataset_id, with_for_update={"read": True})
                if not parent or (parent.tenant_id, parent.project_id) != (tenant, project):
                    raise CanonicalProblem(RES_NOT_FOUND, 404, "Dataset not found.")
                matched = _match(session, request, principal, project, data)
                kind = "dataset_version"
                identifier = register_dataset_version(
                    session, tenant_id=tenant, dataset_id=dataset_id, version=data.version,
                    content_sha256=data.digest, uri=data.uri, now=now, byte_size=data.size,
                    record_count=data.records,
                ).dataset_version_id
                body = dict(payload, datasetId=dataset_id, projectId=project, datasetVersionId=identifier,
                            metadataSource="declared", storageMetadataMatched=matched)
        except InvError as exc:
            raise translate(exc, table=TRANSLATION) from None
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) != "23505":
                raise
            raise CanonicalProblem(GRAPH_PRECONDITION, 409, "Dataset name or version unavailable.") from None
        record_event(session, now=now, actor_type="user", actor_id=principal.user_id,
                     action=kind + ".create", outcome="allow", tenant_id=tenant,
                     trace_id=getattr(request.state, "trace_id", None), target_type=kind,
                     target_id=identifier, detail={"projectId": project})
        store_idempotent_response(session, **ledger, response_status=201, response_body=body)
        return body


def create_dataset(request: Request, project_id: str, data: schemas.DatasetCreateRequest,
                   principal: Principal = Depends(get_principal), key: str | None = Header(None, alias="Idempotency-Key")):
    return _write(request, project_id, principal, data, key)


def create_version(request: Request, project_id: str, dataset_id: str, data: schemas.DatasetRegisterRequest,
                   principal: Principal = Depends(get_principal), key: str | None = Header(None, alias="Idempotency-Key")):
    return _write(request, project_id, principal, data, key, dataset_id)


def register(router):
    router.add_api_route(BASE, create_dataset, methods=["POST"], status_code=201,
                         response_model=schemas.DatasetCreateResponse)
    router.add_api_route(VERSIONS, create_version, methods=["POST"], status_code=201,
                         response_model=schemas.DatasetRegisterResponse)
