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
* the source and the copy belong to two **different, approved failure domains**
  (:class:`FailureDomains`, an operator-approved map). The source domain is
  resolved from the source's ``location_ref``; the target domain from the
  requested ``location_ref``. Either one unresolved, or both the same, is a
  refusal. The read root must be one of the target domain's roots, and the copy
  must not lie inside a source-domain root or on the same device as one that
  this worker can see. A location string alone is not a failure domain: the
  bytes this process reads have to come from the target domain's storage.
  (Physical separation of the approved domains is operational evidence outside
  this module; the map's digest is recorded so a reviewer can see which map
  was trusted.)
* a trusted worker read the **copy's actual bytes** through that pinned
  :class:`~saintvision.storage.readroot.ReadRoot`, using
  :func:`saintvision.services.verification.hash_file` (two agreeing chunked
  reads). The size and digest it observed equal the source's.

**The copy row carries its source's binding.** It takes the source's ``kind``
and ``started_at`` (when the backup it holds was taken), so the binding is
readable from the row itself -- the application role can write audit events
but not read them back (0047). A retry is a replay only when the existing row
at that location has exactly that binding; a different source with the same
bytes is a conflict, so a replay can never answer with a source the stored
audit event does not name.

**Re-verification failures are committed.** :func:`reverify_off_site_copy`
returns a result instead of raising for a trusted failed observation (the
bytes differ, or the file is absent inside its authorised root). That outcome
demotes the copy to ``verified=false`` -- keeping its recorded digest and the
time it was last verified -- and appends an audit event, so readiness stops
counting it. A later matching re-read promotes it again. An observation that
says nothing about the copy (unsafe path, outside the root, unreadable, changed
during the read) raises and writes nothing.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Mapping

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ..db.models import BackupRecord
from ..ids import new_id
from ..storage.readroot import ReadRoot
from . import audit as audit_service
from . import verification
from .pilot import verify_backup
from .verification import ByteObservation, VerificationFailed

AUDIT_RECORDED: Final[str] = "backup.off_site_copy_recorded"
AUDIT_REVERIFIED: Final[str] = "backup.off_site_copy_reverified"
AUDIT_REVERIFY_FAILED: Final[str] = "backup.off_site_copy_reverify_failed"
#: Kept for callers of the first revision.
AUDIT_ACTION: Final[str] = AUDIT_RECORDED
DOMAINS_SCHEMA: Final[str] = "inv-off-site-failure-domains:1"
LOCK_NAMESPACE: Final[str] = "saintvision.backup.off_site_location.v1"
MAX_LOCATION_REF: Final[int] = 1024
MAX_TEXT: Final[int] = 512
MIN_RETENTION_DAYS: Final[int] = 1
MAX_RETENTION_DAYS: Final[int] = 3650
#: ``hash_file`` refusals that are a trusted observation *about the copy*: the
#: authorised root was opened and the file is not there. Everything else it can
#: refuse with (unsafe path, outside the root, unreadable, changed during the
#: read) says nothing reliable about the copy and must not demote it.
_ABSENT_COPY: Final[str] = "the file does not exist"


# ----------------------------------------------------------------- failure domains


@dataclass(frozen=True, slots=True)
class FailureDomain:
    domain_id: str
    location_prefixes: tuple[str, ...]
    read_roots: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class FailureDomains:
    """An operator-approved map of failure domains. Parsed strictly; refuses ambiguity."""

    domains: tuple[FailureDomain, ...]
    sha256: str

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "FailureDomains":
        if not isinstance(document, Mapping) or document.get("schemaVersion") != DOMAINS_SCHEMA:
            raise VerificationFailed(f"failure domains must declare schemaVersion {DOMAINS_SCHEMA}")
        raw = document.get("domains")
        if not isinstance(raw, list) or len(raw) < 2:
            raise VerificationFailed("failure domains must list at least two domains")
        domains: list[FailureDomain] = []
        seen_ids: set[str] = set()
        all_prefixes: list[tuple[str, str]] = []
        for entry in raw:
            if not isinstance(entry, Mapping) or set(entry) - {"id", "locationPrefixes", "readRoots"}:
                raise VerificationFailed("a failure domain has unknown or missing fields")
            domain_id = _clean_text(entry.get("id"), name="failure domain id", limit=128)
            if domain_id in seen_ids:
                raise VerificationFailed(f"failure domain {domain_id!r} is listed twice")
            seen_ids.add(domain_id)
            prefixes = entry.get("locationPrefixes")
            roots = entry.get("readRoots", [])
            if not isinstance(prefixes, list) or not prefixes:
                raise VerificationFailed(f"failure domain {domain_id!r} has no location prefixes")
            if not isinstance(roots, list):
                raise VerificationFailed(f"failure domain {domain_id!r} readRoots must be a list")
            clean_prefixes = tuple(
                _clean_text(p, name="location prefix", limit=MAX_LOCATION_REF) for p in prefixes
            )
            clean_roots: list[Path] = []
            for root in roots:
                path = Path(_clean_text(root, name="read root", limit=MAX_LOCATION_REF))
                if not path.is_absolute():
                    raise VerificationFailed(f"failure domain {domain_id!r} read root is not absolute")
                clean_roots.append(path)
            all_prefixes.extend((p, domain_id) for p in clean_prefixes)
            domains.append(FailureDomain(domain_id, clean_prefixes, tuple(clean_roots)))
        for prefix, owner in all_prefixes:
            for other, other_owner in all_prefixes:
                if owner != other_owner and (prefix.startswith(other) or other.startswith(prefix)):
                    raise VerificationFailed(
                        f"location prefixes of {owner!r} and {other_owner!r} overlap"
                    )
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
        return cls(tuple(domains), hashlib.sha256(canonical.encode("utf-8")).hexdigest())

    def for_location(self, location_ref: str) -> FailureDomain | None:
        matches = [
            d for d in self.domains if any(location_ref.startswith(p) for p in d.location_prefixes)
        ]
        return matches[0] if len(matches) == 1 else None

    def get(self, domain_id: str) -> FailureDomain | None:
        return next((d for d in self.domains if d.domain_id == domain_id), None)


def _resolved(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _within(path: Path, root: Path) -> bool:
    try:
        _resolved(path).relative_to(_resolved(root))
    except ValueError:
        return False
    return True


def _device_of(path: Path) -> int | None:
    """The device a path lives on, or ``None`` when this worker cannot see it.

    A module-level seam so isolated tests can model two devices on one disk.
    """
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def _separate_domains(
    domains: FailureDomains,
    *,
    source_location: str,
    target_location: str,
    allowed_root: ReadRoot,
    copy_path: Path,
) -> tuple[FailureDomain, FailureDomain, dict[str, Any]]:
    source_domain = domains.for_location(source_location)
    if source_domain is None:
        raise VerificationFailed("the source's failure domain is not an approved domain")
    target_domain = domains.for_location(target_location)
    if target_domain is None:
        raise VerificationFailed("the copy's failure domain is not an approved domain")
    if source_domain.domain_id == target_domain.domain_id:
        raise VerificationFailed("the copy is in the same failure domain as its source")
    if not any(_resolved(Path(allowed_root.path)) == _resolved(r) for r in target_domain.read_roots):
        raise VerificationFailed("the read root is not one of the target domain's roots")
    for root in source_domain.read_roots:
        if _within(copy_path, root) or _within(Path(allowed_root.path), root):
            raise VerificationFailed("the copy is read from the source's failure domain")
    copy_device = _device_of(copy_path)
    compared: list[str] = []
    for root in source_domain.read_roots:
        source_device = _device_of(root)
        if source_device is None:
            continue
        compared.append(str(root))
        if copy_device is not None and copy_device == source_device:
            raise VerificationFailed("the copy is on the same device as its source's domain")
    facts = {
        "sourceDomainId": source_domain.domain_id,
        "targetDomainId": target_domain.domain_id,
        "failureDomainsSha256": domains.sha256,
        "sourceRootsDeviceCompared": compared,
        "scope": "approved-domain-map; physical separation is operational evidence elsewhere",
    }
    return source_domain, target_domain, facts


# ------------------------------------------------------------------------ results


@dataclass(frozen=True, slots=True)
class OffSiteCopyResult:
    """What was recorded, and the observation that justified it."""

    backup_id: str
    source_backup_id: str
    replayed: bool
    observation: ByteObservation
    source_domain_id: str
    target_domain_id: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "backupId": self.backup_id,
            "sourceBackupId": self.source_backup_id,
            "replayed": self.replayed,
            "sourceDomainId": self.source_domain_id,
            "targetDomainId": self.target_domain_id,
            "observedSha256": self.observation.sha256,
            "observedBytes": self.observation.byte_size,
            "readSeconds": round(self.observation.duration_seconds, 6),
        }


@dataclass(frozen=True, slots=True)
class ReverifyResult:
    """A committed re-verification outcome. ``passed`` false demoted the copy."""

    backup_id: str
    passed: bool
    reason: str | None
    observed_sha256: str | None
    observed_bytes: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "backupId": self.backup_id,
            "passed": self.passed,
            "reason": self.reason,
            "observedSha256": self.observed_sha256,
            "observedBytes": self.observed_bytes,
        }


# ------------------------------------------------------------------------ helpers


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
    _scheme, sep, rest = ref.partition("://")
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


def _bound_to(row: BackupRecord, source: BackupRecord) -> bool:
    """Whether an off-site row is a copy of exactly this source backup."""
    return (
        row.checksum_sha256 == source.checksum_sha256
        and row.byte_size == source.byte_size
        and row.kind == source.kind
        and row.started_at == source.started_at
    )


# ------------------------------------------------------------------------- record


def record_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    source_backup_id: str,
    copy_path: str | os.PathLike[str],
    allowed_root: ReadRoot,
    location_ref: str,
    domains: FailureDomains,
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
    if not isinstance(domains, FailureDomains):
        raise VerificationFailed("an approved failure-domain map is required")
    if type(retention_days) is not int or not (
        MIN_RETENTION_DAYS <= retention_days <= MAX_RETENTION_DAYS
    ):
        raise VerificationFailed(
            f"retention_days must be between {MIN_RETENTION_DAYS} and {MAX_RETENTION_DAYS}"
        )
    ref = _location_ref(location_ref)
    actor = _clean_text(actor_id, name="actor_id", limit=MAX_TEXT)
    copy = Path(copy_path)

    _lock_location(session, tenant_id=tenant_id, location_ref=ref)
    source = _locked_source(
        session, tenant_id=tenant_id, source_backup_id=source_backup_id, now=now
    )
    if source.location_ref == ref:
        raise VerificationFailed(
            "the copy must live somewhere other than its source", cause_ref=source_backup_id
        )
    if source.off_site:
        raise VerificationFailed(
            "the source must be the backup itself, not another off-site copy",
            cause_ref=source_backup_id,
        )
    source_domain, target_domain, domain_facts = _separate_domains(
        domains,
        source_location=source.location_ref,
        target_location=ref,
        allowed_root=allowed_root,
        copy_path=copy,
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
        if not _bound_to(row, source):
            # Same bytes, another backup. Replaying would answer with this
            # request's source while the stored record names the other one.
            raise VerificationFailed(
                "that off-site location is already recorded as a copy of another backup",
                cause_ref=row.backup_id,
            )

    # The bytes, read by this process. Nothing above is evidence of the copy.
    observation = verification.hash_file(copy, allowed_root=allowed_root, os_type=os_type)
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
        if row.retention_until is not None and row.retention_until <= now:
            continue
        if not row.verified:
            raise VerificationFailed(
                "that copy's last re-verification failed; re-verify the existing record",
                cause_ref=row.backup_id,
            )
        return OffSiteCopyResult(
            backup_id=row.backup_id,
            source_backup_id=source_backup_id,
            replayed=True,
            observation=observation,
            source_domain_id=source_domain.domain_id,
            target_domain_id=target_domain.domain_id,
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
        # When the backup this copy holds was taken: the binding to its source.
        started_at=source.started_at,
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
        action=AUDIT_RECORDED,
        outcome="allow",
        tenant_id=tenant_id,
        target_type="backup_record",
        target_id=row.backup_id,
        detail={
            "sourceBackupId": source_backup_id,
            "sourceLocationRef": source.location_ref,
            "locationRef": ref,
            "observedSha256": observation.sha256,
            "observedBytes": observation.byte_size,
            **domain_facts,
        },
    )
    return OffSiteCopyResult(
        backup_id=row.backup_id,
        source_backup_id=source_backup_id,
        replayed=False,
        observation=observation,
        source_domain_id=source_domain.domain_id,
        target_domain_id=target_domain.domain_id,
    )


# ----------------------------------------------------------------------- reverify


def reverify_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    backup_id: str,
    copy_path: str | os.PathLike[str],
    allowed_root: ReadRoot,
    actor_id: str,
    now: dt.datetime,
    domains: FailureDomains | None = None,
    os_type: str = "linux",
) -> ReverifyResult:
    """Re-read a recorded off-site copy against its stored digest and size.

    A trusted failed observation is *returned* and written in this transaction:
    the copy is demoted (``verified=false``, digest and last ``verified_at``
    kept) and an audit event records what was seen. The caller must commit it.
    A matching read promotes the copy again. Anything that is not an
    observation of the copy raises and writes nothing.
    """
    if not isinstance(allowed_root, ReadRoot):
        raise VerificationFailed("an authorized read root is required")
    actor = _clean_text(actor_id, name="actor_id", limit=MAX_TEXT)
    row = session.scalars(
        select(BackupRecord)
        .where(BackupRecord.tenant_id == tenant_id, BackupRecord.backup_id == backup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise VerificationFailed("backup is unavailable in this tenant")
    if not row.off_site:
        raise VerificationFailed("that backup is not an off-site record", cause_ref=backup_id)
    if row.checksum_sha256 is None or not row.byte_size:
        raise VerificationFailed("off-site record has no stored digest", cause_ref=backup_id)
    if domains is not None:
        target = domains.for_location(row.location_ref)
        if target is None or not any(
            _resolved(Path(allowed_root.path)) == _resolved(r) for r in target.read_roots
        ):
            raise VerificationFailed("the read root is not one of the copy's domain roots")

    observed_sha: str | None = None
    observed_bytes: int | None = None
    reason: str | None = None
    try:
        observation = verification.hash_file(copy_path, allowed_root=allowed_root, os_type=os_type)
    except VerificationFailed as refusal:
        if refusal.message != _ABSENT_COPY:
            raise
        reason = "the off-site copy is absent"
    else:
        observed_sha, observed_bytes = observation.sha256, observation.byte_size
        if observation.byte_size != row.byte_size:
            reason = "the off-site copy is a different size than its record"
        elif observation.sha256 != row.checksum_sha256:
            reason = "the off-site copy no longer hashes to its recorded digest"

    detail = {
        "locationRef": row.location_ref,
        "recordedSha256": row.checksum_sha256,
        "recordedBytes": row.byte_size,
        "observedSha256": observed_sha,
        "observedBytes": observed_bytes,
        "lastVerifiedAt": row.verified_at.isoformat() if row.verified_at else None,
    }
    if reason is None:
        verify_backup(
            session,
            tenant_id=tenant_id,
            backup_id=backup_id,
            checksum_sha256=row.checksum_sha256,
            now=now,
        )
        action, outcome = AUDIT_REVERIFIED, "allow"
    else:
        # Demote, keep the history: the digest and the last successful
        # verified_at stay; readiness counts only verified rows.
        row.verified = False
        session.flush()
        action, outcome = AUDIT_REVERIFY_FAILED, "error"
        detail["reason"] = reason
    audit_service.record_event(
        session,
        now=now,
        actor_type="user",
        actor_id=actor,
        action=action,
        outcome=outcome,
        tenant_id=tenant_id,
        target_type="backup_record",
        target_id=backup_id,
        detail=detail,
    )
    return ReverifyResult(
        backup_id=backup_id,
        passed=reason is None,
        reason=reason,
        observed_sha256=observed_sha,
        observed_bytes=observed_bytes,
    )
