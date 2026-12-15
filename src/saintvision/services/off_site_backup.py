"""Record an off-site backup copy only from the copy's own bytes (ADR-018, G-21).

``pilot_readiness`` counts a backup as off-site when a row is ``verified`` and
``off_site``. Until this module the only caller of ``record_backup`` passed
``off_site=False`` (``tools/recovery_drill.py``), so the AC-12 item
``verified-off-site-backup`` could not pass on any database. Writing such a row
by hand would turn an operator's declaration into the evidence. This module
never does that.

A copy is recorded only after all of these hold:

* the **source** is an existing backup in this tenant that is already
  ``verified``, with a stored SHA-256 and a non-zero recorded size, still inside
  its retention window. Its identity and integrity evidence is the anchor; an
  unverified or unsized source is "evidence absent" and is refused.
* a trusted worker read the **copy's actual bytes** through a pinned
  :class:`~saintvision.storage.readroot.ReadRoot`, using
  :func:`saintvision.services.verification.hash_file` (two agreeing chunked
  reads). The size and digest it observed equal the source's recorded size and
  digest. A mismatch is a refusal and writes nothing.
* the copy names a ``location_ref`` that differs from the source's and a
  non-empty failure-domain declaration. The declaration is stored as a
  declaration, in the audit event, and it is never sufficient on its own.

Retries are idempotent: the same source and location re-read the bytes and
return the existing record (``replayed``) without a second row or audit event.
A location that already holds a different digest is refused, not overwritten.
Two writers of one location serialise on a transaction advisory lock, then the
source row lock, in that order.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import uuid
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..db.models import BackupRecord
from ..ids import new_id
from ..storage.readroot import ReadRoot
from . import audit as audit_service
from . import verification
from .verification import ByteObservation, VerificationFailed

AUDIT_ACTION: Final[str] = "backup.off_site_copy_recorded"
LOCK_NAMESPACE: Final[str] = "saintvision.backup.off_site_location.v1"
MAX_LOCATION_REF: Final[int] = 1024
MAX_DECLARATION: Final[int] = 512
MIN_RETENTION_DAYS: Final[int] = 1
MAX_RETENTION_DAYS: Final[int] = 3650


@dataclass(frozen=True, slots=True)
class OffSiteCopyResult:
    """What was recorded, and the observation that justified it."""

    backup_id: str
    source_backup_id: str
    replayed: bool
    observation: ByteObservation

    def as_dict(self) -> dict[str, Any]:
        return {
            "backupId": self.backup_id,
            "sourceBackupId": self.source_backup_id,
            "replayed": self.replayed,
            "observedSha256": self.observation.sha256,
            "observedBytes": self.observation.byte_size,
            "readSeconds": round(self.observation.duration_seconds, 6),
        }


def _clean_text(value: Any, *, name: str, limit: int) -> str:
    if not isinstance(value, str):
        raise VerificationFailed(f"{name} is required")
    cleaned = value.strip()
    if not cleaned:
        raise VerificationFailed(f"{name} is required")
    if len(cleaned) > limit:
        raise VerificationFailed(f"{name} is longer than {limit} characters")
    if any(ord(ch) < 32 for ch in cleaned):
        raise VerificationFailed(f"{name} contains control characters")
    return cleaned


def _location_ref(value: Any) -> str:
    """An opaque reference, never a credential or a signed URL (model docstring)."""
    ref = _clean_text(value, name="location_ref", limit=MAX_LOCATION_REF)
    if "?" in ref or "#" in ref:
        raise VerificationFailed("location_ref must not carry a query or fragment")
    scheme, sep, rest = ref.partition("://")
    if sep and "@" in rest.split("/", 1)[0]:
        raise VerificationFailed("location_ref must not carry credentials")
    return ref


def _lock_location(session: Session, *, tenant_id: uuid.UUID, location_ref: str) -> None:
    material = "\x1f".join([LOCK_NAMESPACE, str(tenant_id), location_ref])
    key = int.from_bytes(hashlib.sha256(material.encode("utf-8")).digest()[:8], "big", signed=True)
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _locked_source(
    session: Session, *, tenant_id: uuid.UUID, source_backup_id: str, now: dt.datetime
) -> BackupRecord:
    source = session.scalars(
        select(BackupRecord)
        .where(BackupRecord.tenant_id == tenant_id, BackupRecord.backup_id == source_backup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if source is None:
        raise VerificationFailed("source backup is unavailable in this tenant")
    if not source.verified or source.checksum_sha256 is None:
        raise VerificationFailed(
            "source backup has no verified digest; verify its bytes first",
            cause_ref=source_backup_id,
        )
    if not source.byte_size:
        raise VerificationFailed(
            "source backup has no recorded size to compare", cause_ref=source_backup_id
        )
    if source.retention_until is not None and source.retention_until <= now:
        raise VerificationFailed(
            "source backup is outside its retention window", cause_ref=source_backup_id
        )
    return source


def record_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    source_backup_id: str,
    copy_path: str | os.PathLike[str],
    allowed_root: ReadRoot,
    location_ref: str,
    failure_domain: str,
    actor_id: str,
    now: dt.datetime,
    retention_days: int = 35,
    os_type: str = "linux",
) -> OffSiteCopyResult:
    """Record a verified off-site copy of ``source_backup_id``, or refuse.

    Runs inside the caller's transaction and tenant scope. Every refusal raises
    :class:`VerificationFailed` before any row is written, so a caller that
    rolls back on error leaves the catalogue exactly as it was.
    """
    if not isinstance(allowed_root, ReadRoot):
        raise VerificationFailed("an authorized read root is required")
    if type(retention_days) is not int or not (
        MIN_RETENTION_DAYS <= retention_days <= MAX_RETENTION_DAYS
    ):
        raise VerificationFailed(
            f"retention_days must be between {MIN_RETENTION_DAYS} and {MAX_RETENTION_DAYS}"
        )
    ref = _location_ref(location_ref)
    domain = _clean_text(failure_domain, name="failure_domain", limit=MAX_DECLARATION)
    actor = _clean_text(actor_id, name="actor_id", limit=MAX_DECLARATION)

    _lock_location(session, tenant_id=tenant_id, location_ref=ref)
    source = _locked_source(
        session, tenant_id=tenant_id, source_backup_id=source_backup_id, now=now
    )
    if source.location_ref == ref:
        raise VerificationFailed(
            "the copy must live somewhere other than its source", cause_ref=source_backup_id
        )

    existing = session.scalars(
        select(BackupRecord)
        .where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.off_site.is_(True),
            BackupRecord.location_ref == ref,
        )
        .order_by(BackupRecord.started_at)
        .with_for_update()
    ).all()
    for row in existing:
        if row.checksum_sha256 != source.checksum_sha256:
            raise VerificationFailed(
                "that off-site location already records different bytes",
                cause_ref=row.backup_id,
            )

    # The bytes, read by this process. Nothing above is evidence of the copy.
    observation = verification.hash_file(copy_path, allowed_root=allowed_root, os_type=os_type)
    if observation.byte_size != source.byte_size:
        raise VerificationFailed(
            "the off-site copy is a different size than its source",
            cause_ref=source_backup_id,
            recordedBytes=source.byte_size,
            observedBytes=observation.byte_size,
        )
    if observation.sha256 != source.checksum_sha256:
        raise VerificationFailed(
            "the off-site copy does not hash to its source's verified digest",
            cause_ref=source_backup_id,
            observedSha256=observation.sha256,
        )

    for row in existing:
        if row.verified and row.retention_until is not None and row.retention_until > now:
            return OffSiteCopyResult(
                backup_id=row.backup_id,
                source_backup_id=source_backup_id,
                replayed=True,
                observation=observation,
            )

    row = BackupRecord(
        backup_id=new_id("backup"),
        tenant_id=tenant_id,
        kind=source.kind,
        location_ref=ref,
        off_site=True,
        byte_size=observation.byte_size,
        checksum_sha256=observation.sha256,
        verified=True,
        verified_at=now,
        started_at=now,
        completed_at=now,
        retention_until=now + dt.timedelta(days=retention_days),
    )
    session.add(row)
    session.flush()
    audit_service.record_event(
        session,
        now=now,
        actor_type="user",
        actor_id=actor,
        action=AUDIT_ACTION,
        outcome="allow",
        tenant_id=tenant_id,
        target_type="backup_record",
        target_id=row.backup_id,
        detail={
            "sourceBackupId": source_backup_id,
            "sourceLocationRef": source.location_ref,
            "locationRef": ref,
            "failureDomainDeclaration": domain,
            "observedSha256": observation.sha256,
            "observedBytes": observation.byte_size,
            "scope": "bytes-read-by-this-worker; failure domain is the operator's declaration",
        },
    )
    return OffSiteCopyResult(
        backup_id=row.backup_id,
        source_backup_id=source_backup_id,
        replayed=False,
        observation=observation,
    )


def reverify_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    backup_id: str,
    copy_path: str | os.PathLike[str],
    allowed_root: ReadRoot,
    now: dt.datetime,
    os_type: str = "linux",
) -> ByteObservation:
    """Re-read an already recorded off-site copy against its stored digest.

    Delegates to :func:`verification.verify_backup_bytes`, whose stored-baseline
    rule already refuses a changed or truncated file. Refuses a row that is not
    an off-site record, so this command cannot promote a local backup.
    """
    row = session.scalars(
        select(BackupRecord).where(
            BackupRecord.tenant_id == tenant_id, BackupRecord.backup_id == backup_id
        )
    ).first()
    if row is None:
        raise VerificationFailed("backup is unavailable in this tenant")
    if not row.off_site:
        raise VerificationFailed("that backup is not an off-site record", cause_ref=backup_id)
    if row.checksum_sha256 is None:
        raise VerificationFailed("off-site record has no stored digest", cause_ref=backup_id)
    return verification.verify_backup_bytes(
        session,
        tenant_id=tenant_id,
        backup_id=backup_id,
        path=copy_path,
        now=now,
        allowed_root=allowed_root,
        os_type=os_type,
    )
