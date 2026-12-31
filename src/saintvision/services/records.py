"""Sealing a RunRecord and pinning its artifacts (S09-DB, S09-ST).

A RunRecord is written once, when a Run reaches a terminal state, and is never
revised. That is why the application role has INSERT and SELECT on it and
nothing else: an amendable record of what happened is not a record.

Pinning matters as much as sealing. ADR-010 requires the *resolved* object
version and digest to be fixed into the record — storing only the ``inv://``
name would let a later overwrite quietly change what a finished run referred
to, and the run would still look reproducible.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Artifact, ContextBundle, Run, RunRecord, RunRecordArtifact, Workload
from ..errors import (
    RES_ARTIFACT_NOT_FOUND,
    RES_RUN_NOT_FOUND,
    VAL_SCHEMA,
    InvError,
)
from ..ids import new_id
from ..runs.state import is_terminal
from .pagination import Page, build_page

ARTIFACT_ROLES = ("diff", "test_report", "trace", "log", "model", "dataset", "other")


@dataclass(frozen=True, slots=True)
class ArtifactPin:
    artifact_id: str
    role: str


@dataclass(frozen=True, slots=True)
class KernelFile:
    version: str
    checksum: str
    size: int


@dataclass(frozen=True, slots=True)
class KernelOutcome:
    """Server-only projection of an immutable, verified completion."""

    tenant_id: uuid.UUID
    run_id: str
    attempt_count: int
    evidence_id: str
    state: str
    reason: str
    files: tuple[KernelFile, ...] = ()


def seal_run_record(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    run_id: str,
    now: dt.datetime,
    component_versions: dict[str, str] | None = None,
    artifacts: list[ArtifactPin] | None = None,
    bundle_id: str | None = None,
    outcome: KernelOutcome | None = None,
) -> RunRecord:
    """Write the immutable record of a finished Run.

    Refuses on a Run that has not ended: a record of an unfinished run would
    have to be updated later, which is the thing sealing prevents.

    Only verified artifacts can be pinned. An artifact without a checksum has
    not been proven to be what it claims (ADR-011), and pinning it would put an
    unverified digest into the permanent record.
    """
    run = session.get(Run, run_id)
    if run is None or run.tenant_id != tenant_id:
        raise InvError(RES_RUN_NOT_FOUND, "run not found")
    if outcome is not None and (
        run.state != "draft" or (outcome.tenant_id, outcome.run_id) != (tenant_id, run_id)
        or outcome.attempt_count < 0 or not outcome.evidence_id or not outcome.reason
        or outcome.state not in {"succeeded", "failed", "cancelled"}
        or (outcome.state == "succeeded" and (outcome.attempt_count == 0 or outcome.reason != "completed"))
    ):
        raise InvError(VAL_SCHEMA, "kernel completion does not match this run")
    if outcome is None and not is_terminal(run.state):
        raise InvError(
            VAL_SCHEMA,
            f"a run record can only be sealed for a finished run, not one in {run.state}",
            cause_ref=run_id,
        )

    existing = session.scalar(select(RunRecord).where(RunRecord.run_id == run_id))
    if existing is not None:
        # Not an error the caller must handle: sealing twice usually means a
        # retried request, and the record is identical either way.
        return existing

    workload = session.get(Workload, run.workload_id)

    resolved_bundle_hash: str | None = None
    if bundle_id is not None:
        bundle = session.get(ContextBundle, bundle_id)
        if bundle is None or bundle.tenant_id != tenant_id or bundle.run_id != run_id:
            raise InvError(VAL_SCHEMA, "bundle does not belong to this run")
        resolved_bundle_hash = bundle.bundle_hash

    record = RunRecord(
        record_id=new_id("run_record"),
        tenant_id=tenant_id,
        run_id=run_id,
        final_state=outcome.state if outcome else run.state,
        termination_reason=outcome.reason if outcome else run.termination_reason,
        evidence_id=outcome.evidence_id if outcome else run.evidence_id,
        bundle_id=bundle_id,
        bundle_hash=resolved_bundle_hash,
        workload_spec_sha256=workload.spec_sha256,
        component_versions=component_versions or {},
        attempt_count=outcome.attempt_count if outcome else run.attempt_count,
        sealed_at=now,
    )
    session.add(record)
    session.flush()

    for pin in artifacts or []:
        _pin_artifact(session, tenant_id=tenant_id, record=record, pin=pin)

    session.flush()
    return record


def _pin_artifact(
    session: Session, *, tenant_id: uuid.UUID, record: RunRecord, pin: ArtifactPin
) -> RunRecordArtifact:
    if pin.role not in ARTIFACT_ROLES:
        raise InvError(VAL_SCHEMA, f"unknown artifact role: {pin.role!r}")

    artifact = session.get(Artifact, pin.artifact_id)
    if artifact is None or artifact.tenant_id != tenant_id:
        raise InvError(RES_ARTIFACT_NOT_FOUND, "artifact not found")
    if artifact.run_id != record.run_id:
        raise InvError(VAL_SCHEMA, "artifact belongs to a different run")
    if artifact.checksum_sha256 is None or artifact.status != "active":
        raise InvError(
            VAL_SCHEMA,
            "only a verified, active artifact can be pinned into a run record",
            cause_ref=pin.artifact_id,
        )

    pinned = RunRecordArtifact(
        tenant_id=tenant_id,
        record_id=record.record_id,
        artifact_id=artifact.artifact_id,
        role=pin.role,
        uri=f"inv://artifacts/{record.run_id}/{artifact.artifact_id}",
        checksum_sha256=artifact.checksum_sha256,
        object_version=artifact.object_version,
        byte_size=artifact.byte_size,
    )
    session.add(pinned)
    return pinned


def get_record(session: Session, *, tenant_id: uuid.UUID, run_id: str) -> RunRecord:
    record = session.scalar(
        select(RunRecord).where(
            RunRecord.tenant_id == tenant_id, RunRecord.run_id == run_id
        )
    )
    if record is None:
        raise InvError(RES_RUN_NOT_FOUND, "no sealed record for this run")
    return record


def list_pinned_artifacts(
    session: Session, *, tenant_id: uuid.UUID, record_id: str, role: str | None = None
) -> list[RunRecordArtifact]:
    """The queryable form of "diff·테스트·trace Artifact 연결"."""
    query = select(RunRecordArtifact).where(
        RunRecordArtifact.tenant_id == tenant_id,
        RunRecordArtifact.record_id == record_id,
    )
    if role is not None:
        if role not in ARTIFACT_ROLES:
            raise InvError(VAL_SCHEMA, f"unknown artifact role: {role!r}")
        query = query.where(RunRecordArtifact.role == role)
    return list(session.scalars(query.order_by(RunRecordArtifact.artifact_id)).all())


def page_pinned_artifacts(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    record_id: str,
    role: str | None = None,
    limit: int,
    cursor: str | None = None,
) -> Page:
    """A bounded page of the pins, in stable ``artifact_id`` order.

    The record's artifact set is the run's whole active+checksum set (W1), so
    it has no bound of its own; the page is where the bound lives. ``cursor``
    is the last ``artifact_id`` of the previous page, so a pin is neither
    skipped nor repeated across pages, and the role filter is applied before
    the cursor and the limit so it holds across page boundaries.
    """
    if role is not None and role not in ARTIFACT_ROLES:
        raise InvError(VAL_SCHEMA, f"unknown artifact role: {role!r}")
    query = select(RunRecordArtifact).where(
        RunRecordArtifact.tenant_id == tenant_id,
        RunRecordArtifact.record_id == record_id,
    )
    if role is not None:
        query = query.where(RunRecordArtifact.role == role)
    if cursor is not None:
        query = query.where(RunRecordArtifact.artifact_id > cursor)
    rows = list(session.scalars(query.order_by(RunRecordArtifact.artifact_id).limit(limit + 1)).all())
    return build_page(rows, limit=limit, id_attr="artifact_id")


def verify_pin(
    session: Session, *, tenant_id: uuid.UUID, record_id: str, artifact_id: str, content: bytes | None = None
) -> bool:
    """Whether the artifact still matches the digest the record pinned.

    Missing bytes or a changed object cannot establish a match. Never
    rewrite the original record to reflect the current storage state.
    """
    pinned = session.get(RunRecordArtifact, (tenant_id, record_id, artifact_id))
    if pinned is None:
        raise InvError(RES_ARTIFACT_NOT_FOUND, "artifact is not pinned to this record")
    artifact = session.get(Artifact, artifact_id)
    record = session.get(RunRecord, record_id)
    return (
        isinstance(content, bytes)
        and record is not None and record.tenant_id == tenant_id
        and artifact is not None and artifact.tenant_id == tenant_id
        and artifact.run_id == record.run_id and artifact.status == "active"
        and artifact.object_version == pinned.object_version
        and len(content) == artifact.byte_size == pinned.byte_size
        and hashlib.sha256(content).hexdigest() == artifact.checksum_sha256 == pinned.checksum_sha256
    )
