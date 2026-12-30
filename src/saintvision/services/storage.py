"""Contributed folder registration and the data location catalogue (S02-ST).

The transfer path — presigned multipart upload, trusted-worker checksum
verification, quota reservation — needs an S3-compatible product, and S01-ST
owns that decision after MinIO was found archived on 2026-09-09. What does not
depend on the product is here: which folders are contributed, what lives in
them, how they are addressed, and what "ready" means.

``ready`` is never set by this module from client-supplied metadata. It is set
only by :func:`mark_verified`, which requires a checksum computed over actual
bytes (ADR-011), and the table constraint refuses the row otherwise.
"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select

from ..db.models import DataLocation, Node, StorageContribution
from ..errors import (
    RES_CONTRIBUTION_NOT_FOUND,
    RES_NODE_NOT_FOUND,
    VAL_PATH_UNSAFE,
    VAL_SCHEMA,
    InvError,
)
from ..ids import new_id
from ..storage.pathsafe import UnsafePath, build_uri, normalize_contribution_path, validate_relative_path
from .pagination import Page, build_page, clamp_limit, validate_cursor

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ContributionInput:
    node_id: str
    declared_path: str
    mode: str = "read_only"
    capacity_bytes: int | None = None
    available_bytes: int | None = None


def registration_binding(node_id, declared, normalized, mode):
    from hashlib import sha256
    return {"nodeId": node_id, "normalizedPath": normalized, "mode": mode,
            "declaredSha256": sha256(declared.encode("utf-8")).hexdigest()}


def require_manager(session, tenant_id, user_id):
    from .settings import require_global_administrator
    require_global_administrator(session, tenant_id=tenant_id, user_id=user_id, permission="resources.manage")


def _active_node(session, tenant_id, node_id):
    if session.info.get("integrated"):
        from .authenticated_nodes import active
        return active(session, tenant_id, node_id)
    node = session.scalar(select(Node).where(Node.tenant_id == tenant_id, Node.node_id == node_id,
                          Node.status == "active").with_for_update(read=True).execution_options(populate_existing=True))
    if node is None:
        raise InvError(RES_NODE_NOT_FOUND, "active node not found")
    return node


def register_contribution(
    session,
    *,
    tenant_id: uuid.UUID,
    registered_by_user_id: str,
    payload: ContributionInput,
    now: dt.datetime,
) -> StorageContribution:
    """Register a folder a node owner has offered.

    The path is normalised against the node's own OS, not the control plane's:
    the same string means different things on Windows and Linux, and getting
    that wrong is how a traversal check passes on the wrong platform.
    """
    if payload.mode not in ("read_only", "read_write"):
        raise InvError(VAL_SCHEMA, f"unknown mode: {payload.mode!r}")

    node = (_active_node(session, tenant_id, payload.node_id) if session.info.get("integrated")
            else session.get(Node, payload.node_id))
    if node is None or node.tenant_id != tenant_id:
        raise InvError(RES_NODE_NOT_FOUND, "node not found")

    try:
        normalized = normalize_contribution_path(payload.declared_path, node.os_type)
    except UnsafePath as exc:
        # The rule is public; the rejected path is not echoed back.
        raise InvError(
            VAL_PATH_UNSAFE, f"contributed path rejected: {exc.rule}"
        ) from None

    contribution = StorageContribution(
        contribution_id=new_id("storage_contribution"),
        tenant_id=tenant_id,
        node_id=payload.node_id,
        declared_path=payload.declared_path,
        normalized_path=normalized.normalized,
        mode=payload.mode,
        status="pending",
        capacity_bytes=payload.capacity_bytes,
        available_bytes=payload.available_bytes,
        registered_by_user_id=registered_by_user_id,
        registered_at=now,
    )
    session.add(contribution)
    session.flush()
    return contribution


def activate_contribution(
    session, *, tenant_id: uuid.UUID, contribution_id: str, owner_user_id: str
) -> StorageContribution:
    """Activate the catalogue entry without opening any remote folder.

    Only the user who registered the folder may do this. The authority is the
    row's ``registered_by_user_id`` and **not** a project grade: a contributed
    folder belongs to a node and to the person who offered it, so no project
    role -- however high -- stands in for its owner (card 250 §3-4-2).
    """
    contribution = _owned_for_update(
        session, tenant_id=tenant_id, contribution_id=contribution_id, owner_user_id=owner_user_id
    )
    if contribution.status == "revoked":
        raise InvError(VAL_SCHEMA, "a revoked contribution cannot be reactivated")
    if session.info.get("integrated"):
        # The database freezes both spellings, the source device, mode and owner at registration.
        node = _active_node(session, tenant_id, contribution.node_id)
        try:
            normalized = normalize_contribution_path(contribution.declared_path, node.os_type).normalized
        except UnsafePath as exc:
            raise InvError(VAL_PATH_UNSAFE, "invalid contribution path") from exc
        if normalized != contribution.normalized_path:
            raise InvError(VAL_PATH_UNSAFE, "registration binding differs")
    contribution.status = "active"
    session.flush()
    return contribution


def revoke_contribution(
    session, *, tenant_id: uuid.UUID, contribution_id: str, owner_user_id: str, now: dt.datetime
) -> StorageContribution:
    """A contributor or a current resource administrator may retire the record."""
    if session.info.get("integrated"):
        scope = (StorageContribution.tenant_id == tenant_id,
                 StorageContribution.contribution_id == contribution_id)
        registered_by = session.scalar(select(StorageContribution.registered_by_user_id).where(*scope))
        if registered_by is None:
            raise InvError(RES_CONTRIBUTION_NOT_FOUND, "storage contribution not found")
        if registered_by != owner_user_id:
            require_manager(session, tenant_id, owner_user_id)
        contribution = session.scalar(select(StorageContribution).where(
            *scope, StorageContribution.registered_by_user_id == registered_by).with_for_update())
        if contribution is None:
            raise InvError(RES_CONTRIBUTION_NOT_FOUND, "storage contribution not found")
    else:
        contribution = _owned_for_update(
            session, tenant_id=tenant_id, contribution_id=contribution_id, owner_user_id=owner_user_id
        )
    contribution.status = "revoked"
    contribution.revoked_at = now
    session.flush()
    return contribution


def catalogue_location(
    session,
    *,
    tenant_id: uuid.UUID,
    contribution_id: str,
    kind: str,
    relative_path: str,
    byte_size: int,
    name: str = "",
    version: str = "",
    run_id: str = "",
    artifact_id: str = "",
    workspace_id: str = "",
    project_id: str | None = None,
    now: dt.datetime,
) -> DataLocation:
    """Record an item inside a contribution, addressed by an ``inv://`` URI.

    Catalogued means known, not usable. ``ready`` stays false until a checksum
    over the real bytes is recorded.

    ``project_id`` (0062) is the project the row becomes visible to. The caller
    passes the value its own path carried and nothing else: this function does
    not read a project from the request, and ``None`` means the row stays
    invisible to every project-scoped read, which is what rows catalogued before
    0062 are. The caller is responsible for having checked membership first --
    the project-scoped route does that, and re-checks it after the row lock.
    """
    contribution = _load_contribution(session, tenant_id=tenant_id, contribution_id=contribution_id)
    if contribution.status != "active":
        raise InvError(VAL_SCHEMA, "contribution is not active")
    if byte_size < 0:
        raise InvError(VAL_SCHEMA, "byte_size must not be negative")

    node = (_active_node(session, tenant_id, contribution.node_id) if session.info.get("integrated")
            else session.get(Node, contribution.node_id))
    try:
        safe_relative = validate_relative_path(relative_path, node.os_type)
    except UnsafePath as exc:
        raise InvError(VAL_PATH_UNSAFE, f"path rejected: {exc.rule}") from None

    try:
        uri = build_uri(
            kind,
            name=name,
            version=version,
            relative_path=safe_relative,
            run_id=run_id,
            artifact_id=artifact_id,
            workspace_id=workspace_id,
        )
    except ValueError as exc:
        raise InvError(VAL_SCHEMA, str(exc)) from None

    location = DataLocation(
        location_id=new_id("data_location"),
        tenant_id=tenant_id,
        project_id=project_id,
        contribution_id=contribution_id,
        uri=uri,
        kind=kind,
        relative_path=safe_relative,
        byte_size=byte_size,
        ready=False,
        catalogued_at=now,
    )
    session.add(location)
    session.flush()
    return location


def mark_verified(
    session,
    *,
    tenant_id: uuid.UUID,
    location_id: str,
    checksum_sha256: str,
    byte_size: int,
    now: dt.datetime,
) -> DataLocation:
    """Record a checksum computed by a trusted worker and mark the item ready.

    The checksum is required to be a lowercase hex SHA-256. An ETag or any
    other server-supplied metadata is not accepted in its place (ADR-011).
    """
    if not _SHA256_RE.match(checksum_sha256 or ""):
        raise InvError(VAL_SCHEMA, "checksum must be a lowercase hex SHA-256")
    location = session.get(DataLocation, location_id)
    if location is None or location.tenant_id != tenant_id:
        raise InvError(RES_CONTRIBUTION_NOT_FOUND, "data location not found")
    if location.ready and location.checksum_sha256 != checksum_sha256:
        # A verified item whose bytes now hash differently is a corruption or a
        # substitution. Refuse and leave the record intact for investigation.
        raise InvError(
            VAL_SCHEMA,
            "checksum conflicts with the previously verified value",
            cause_ref=location.location_id,
        )
    location.checksum_sha256 = checksum_sha256
    location.byte_size = byte_size
    location.verified_at = now
    location.ready = True
    session.flush()
    return location


def pin_retention(
    session, *, tenant_id: uuid.UUID, location_id: str, until: dt.datetime
) -> DataLocation:
    """Hold an item past the ordinary artifact lifetime (ADR-012).

    A pin only ever extends. Shortening one would let a later, weaker claim
    release something Evidence still depends on.
    """
    location = session.get(DataLocation, location_id)
    if location is None or location.tenant_id != tenant_id:
        raise InvError(RES_CONTRIBUTION_NOT_FOUND, "data location not found")
    current = location.retention_pinned_until
    if current is None or until > current:
        location.retention_pinned_until = until
        session.flush()
    return location


def list_contributions(
    session,
    *,
    tenant_id: uuid.UUID,
    reader_user_id: str | None = None,
    node_id: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    default_limit: int = 50,
    max_limit: int = 200,
) -> Page:
    effective = clamp_limit(limit, default=default_limit, maximum=max_limit)
    after = validate_cursor(cursor)
    query = select(StorageContribution).where(StorageContribution.tenant_id == tenant_id)
    if reader_user_id is not None:
        query = query.where(StorageContribution.registered_by_user_id == reader_user_id)
    if node_id is not None:
        query = query.where(StorageContribution.node_id == node_id)
    if after is not None:
        query = query.where(StorageContribution.contribution_id > after)
    rows = session.scalars(
        query.order_by(StorageContribution.contribution_id).limit(effective + 1)
    ).all()
    return build_page(rows, limit=effective, id_attr="contribution_id")


def list_locations(
    session,
    *,
    tenant_id: uuid.UUID,
    reader_user_id: str | None = None,
    contribution_id: str | None = None,
    kind: str | None = None,
    ready_only: bool = False,
    limit: int | None = None,
    cursor: str | None = None,
    default_limit: int = 50,
    max_limit: int = 200,
) -> Page:
    effective = clamp_limit(limit, default=default_limit, maximum=max_limit)
    after = validate_cursor(cursor)
    query = select(DataLocation).where(DataLocation.tenant_id == tenant_id)
    if reader_user_id is not None:
        query = query.where(DataLocation.contribution_id.in_(
            select(StorageContribution.contribution_id).where(
                StorageContribution.tenant_id == tenant_id,
                StorageContribution.registered_by_user_id == reader_user_id,
                StorageContribution.status == "active",
            )
        ))
    if contribution_id is not None:
        query = query.where(DataLocation.contribution_id == contribution_id)
    if kind is not None:
        query = query.where(DataLocation.kind == kind)
    if ready_only:
        query = query.where(DataLocation.ready.is_(True))
    if after is not None:
        query = query.where(DataLocation.location_id > after)
    rows = session.scalars(
        query.order_by(DataLocation.location_id).limit(effective + 1)
    ).all()
    return build_page(rows, limit=effective, id_attr="location_id")


def _load_contribution(session, *, tenant_id: uuid.UUID, contribution_id: str) -> StorageContribution:
    contribution = session.get(StorageContribution, contribution_id)
    if contribution is None or contribution.tenant_id != tenant_id:
        raise InvError(RES_CONTRIBUTION_NOT_FOUND, "storage contribution not found")
    return contribution


def _owned_for_update(
    session, *, tenant_id: uuid.UUID, contribution_id: str, owner_user_id: str
) -> StorageContribution:
    """The row, locked, and only if this caller registered it.

    Absence and someone else's folder are **one refusal**: a distinct answer per
    cause would confirm that a contribution id exists, which is the oracle
    ``require_project_access`` already refuses to be for projects. The lock is
    taken because every caller of this either writes this row or writes a row
    whose validity depends on it.
    """
    contribution = session.execute(
        select(StorageContribution)
        .where(
            StorageContribution.tenant_id == tenant_id,
            StorageContribution.contribution_id == contribution_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if contribution is None or contribution.registered_by_user_id != owner_user_id:
        raise InvError(RES_CONTRIBUTION_NOT_FOUND, "storage contribution not found")
    return contribution


def locked_contribution(
    session, *, tenant_id: uuid.UUID, contribution_id: str, owner_user_id: str
) -> StorageContribution:
    """The contribution row, locked, and only if this caller owns it and it is active.

    Three reasons this takes ``FOR UPDATE`` rather than reading and then trusting
    what it read (card 250 §3-2-2):

    * the isolation level is READ COMMITTED, so a revoke committed between an
      unlocked read and the insert would leave a location inside a folder whose
      owner had just withdrawn it;
    * ``revoke_contribution`` updates this same row, so the lock makes the two
      orders the only two outcomes -- refuse, or insert and let the revoke land
      afterwards (which is what revocation already means: the catalogue rows
      stay);
    * owner and status are then read *from the locked row*, which is the only
      version of them that still holds when the insert happens.

    Ownership, absence and inactivity are **one refusal**. Telling them apart
    would confirm that someone else's contribution id exists, which is the same
    oracle ``require_project_access`` refuses to be for projects.
    """
    contribution = _owned_for_update(
        session, tenant_id=tenant_id, contribution_id=contribution_id, owner_user_id=owner_user_id
    )
    if contribution.status != "active":
        raise InvError(RES_CONTRIBUTION_NOT_FOUND, "storage contribution not found")
    return contribution


def list_project_locations(
    session,
    *,
    tenant_id: uuid.UUID,
    project_id: str,
    kind: str | None = None,
    ready_only: bool = False,
    limit: int | None,
    cursor: str | None,
    default_limit: int,
    max_limit: int,
) -> Page:
    """Catalogued locations bound to one project (0062).

    Rows whose ``project_id`` is NULL are **not** in any project's page: a
    binding that was never made is not a binding to everything. The caller's
    membership in ``project_id`` is the route's business, checked before this
    runs and again before any write.
    """
    effective = clamp_limit(limit, default=default_limit, maximum=max_limit)
    after = validate_cursor(cursor)
    query = select(DataLocation).where(
        DataLocation.tenant_id == tenant_id,
        DataLocation.project_id == project_id,
    )
    if kind is not None:
        query = query.where(DataLocation.kind == kind)
    if ready_only:
        query = query.where(DataLocation.ready.is_(True))
    if after is not None:
        query = query.where(DataLocation.location_id > after)
    rows = session.scalars(
        query.order_by(DataLocation.location_id).limit(effective + 1)
    ).all()
    return build_page(rows, limit=effective, id_attr="location_id")
