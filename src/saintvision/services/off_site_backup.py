"""Record an off-site backup copy only from the copy's own bytes (ADR-018, G-21).

``pilot_readiness`` counts a backup as off-site when a row is ``verified`` and
``off_site``. Until this module the only caller of ``record_backup`` passed
``off_site=False`` (``tools/recovery_drill.py``), so the AC-12 item
``verified-off-site-backup`` could not pass on any database. Writing such a row
by hand would turn an operator's declaration into the evidence. This module
never does that.

**Where the bytes are read is not an input.** An operator-approved
:class:`FailureDomains` map lists, per failure domain, *mounts*: a
``locationPrefix`` and the directory (``readRoot``) where objects under that
prefix are readable on this worker. A copy's ``location_ref`` resolves through
that map to exactly one object path, both when it is recorded and every time it
is re-verified, so a re-read is always of the object the record names -- never
of some other file in the same root.

A copy is recorded only after all of these hold:

* the **source** is an existing backup in this tenant that is already
  ``verified``, with a stored SHA-256 and a non-zero recorded size, inside its
  retention window, and not itself an off-site copy;
* the source's and the copy's locations resolve to two **different approved
  domains**; the copy's object is not inside a source-domain root, and not on
  the same device as a source-domain root this worker can see (physical
  separation of approved domains is operational evidence outside this module;
  the map's digest is recorded);
* this process read the **copy object's bytes** (two agreeing chunked reads
  through a pinned :class:`~saintvision.storage.readroot.ReadRoot`) and they
  equal the source's recorded size and digest.

**The copy is bound to its exact source by its identity.** Its ``backup_id`` is
derived from ``(tenant, source backup_id, location_ref, target domain, resolved
object path, explicitly linked pre-binding record)`` -- the source ULID's
timestamp, 48 bits of a SHA-256 over those, and a 32-bit tag over (tenant,
location, those 48 bits) -- so the binding is
persistent, enforced by the primary key, checkable by anyone holding a
candidate source ID, pinned to the object the location resolved to, and a
derived identity is recognisable as one without knowing its source. A retry is
a replay only when the record at that location *is* the ID derived from the
request's source under the same mapping. Another source with identical
bytes, started_at and location derives another ID and is refused, so a
response can never name a source that the stored record and its audit event do
not. (The application role cannot read audit events back -- 0047 -- which is
why the binding lives in the row's identity.)

**Rows written before this binding existed** carry a random ``backup_id``, and
the catalogue cannot say which backup they copied: the source is named only in
an audit event this role cannot read, and a unique matching backup today does
not prove which one it was then. So such a row is never linked automatically.
A record request links it only when the operator names it
(``link_legacy_backup_id``) -- an explicit, audited assertion -- and the row
carries no derived identity, the requested source is the only verified
non-off-site backup in the tenant with that content, and the object's bytes
are re-read and match. The link writes the derived row and demotes the old one
(history kept). Such a row is never promoted by re-verification.

**Re-verification applies the recording rules again, under the map in force
now.** The record's identity must still reproduce from an existing source and
the location's current domain and read root, the domains must still be
separate, and the object must hash to its stored digest. Any failure is
committed -- the copy is demoted (digest and the last ``verified_at`` kept) with
an audit event, and a failed read of the object demotes every current record
of it at that location -- so readiness stops counting it; re-recording binds it
again. An observation that says nothing about the object (unsafe path,
unreadable, changed during the read) raises and writes nothing.

**One location holds at most one current record.** Record never writes a
row beside another current one at the same tenant and location. A
successful verify makes its record the current one and demotes any other in
the same transaction, under the location's advisory lock, so a map changed
and changed back cannot leave two current records. A location that has
left the approved map stops counting entirely: a verify there demotes
everything at it, and :func:`withdraw_unmapped_off_site_copies` (CLI
``reconcile``) does that for a whole tenant, since readiness cannot read the
map itself.

**Per tenant, the calls are serialisable, and each is judged under its own
map.** Lock order is tenant lock, then location lock, then rows. record and
verify take the tenant lock shared; reconcile takes it exclusive before it
enumerates, so it withdraws exactly what is current after every call ordered
before it, and a call ordered after it runs entirely after it. The map is an
input of each call, not shared state: distribute a new map before
reconciling, because a worker still holding an older one can make a withdrawn
location count again (a later reconcile withdraws it again).

**Transactions must be READ COMMITTED.** That ordering depends on each
statement taking a fresh snapshot after the lock it waited on. Every entry
point checks the caller's level first and refuses REPEATABLE READ or
SERIALIZABLE (:class:`UnsupportedIsolation`) before any lock or write; it
never sets the level itself.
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
from ..ids import derived_id, ulid_entropy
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
DOMAINS_SCHEMA: Final[str] = "inv-off-site-failure-domains:2"
LOCK_NAMESPACE: Final[str] = "saintvision.backup.off_site_location.v1"
TENANT_LOCK_NAMESPACE: Final[str] = "saintvision.backup.off_site_tenant.v1"
COPY_ID_NAMESPACE: Final[str] = "saintvision.backup.off_site_copy_id.v1"
COPY_ID_TAG_NAMESPACE: Final[str] = "saintvision.backup.off_site_copy_id_tag.v1"
MAX_LOCATION_REF: Final[int] = 1024
MAX_TEXT: Final[int] = 512
MIN_RETENTION_DAYS: Final[int] = 1
MAX_RETENTION_DAYS: Final[int] = 3650
#: The one ``hash_file`` refusal that is a trusted observation *about the
#: object*: its root was opened and the object is not there.
_ABSENT_COPY: Final[str] = "the file does not exist"
_FORBIDDEN_SEGMENT_CHARS: Final[str] = "\\:\x00"


# ------------------------------------------------------------------- identity


def copy_backup_id(
    tenant_id: uuid.UUID,
    source_backup_id: str,
    location_ref: str,
    *,
    target: "ResolvedObject",
    linked_legacy_backup_id: str | None = None,
) -> str:
    """The backup_id an off-site copy of ``source_backup_id`` at ``location_ref`` has.

    ``target`` is what the location resolved to when the copy was read: its
    domain and the resolved object path (which, for a fixed location, already
    reflects the mount prefix and read root). The identity therefore pins
    *which object* the record is about. Under any change that resolves the
    location to another object it no longer reproduces, and the record has to
    be bound again explicitly; two mounts that resolve to the same file name
    the same object and keep the identity. ``linked_legacy_backup_id`` is the
    pre-binding record an operator explicitly linked, so the link is part of the
    identity too and a later request naming another record cannot reproduce it.
    """
    material = "\x1f".join(
        [
            COPY_ID_NAMESPACE,
            str(tenant_id),
            source_backup_id,
            location_ref,
            target.domain.domain_id,
            str(_resolved(target.path)),
            linked_legacy_backup_id or "",
        ]
    )
    binding = hashlib.sha256(material.encode("utf-8")).digest()[:6]
    return derived_id(
        "backup",
        time_of=source_backup_id,
        entropy=binding + _copy_id_tag(tenant_id, location_ref, binding),
    )


def _copy_id_tag(tenant_id: uuid.UUID, location_ref: str, binding: bytes) -> bytes:
    material = "\x1f".join([COPY_ID_TAG_NAMESPACE, str(tenant_id), location_ref]).encode("utf-8")
    return hashlib.sha256(material + b"\x1f" + binding).digest()[:4]


def is_copy_backup_id(tenant_id: uuid.UUID, location_ref: str, backup_id: str) -> bool:
    """Whether ``backup_id`` is *some* source's derived copy identity at this location.

    Checkable without knowing which source: the last 32 bits of the ID's entropy
    are a tag over (tenant, location, the first 48 bits). A random ID matches
    by accident with probability 2^-32. This is what keeps a derived row whose
    source has since disappeared from ever being taken for a pre-binding row.
    """
    try:
        entropy = ulid_entropy(backup_id)
    except ValueError:
        return False
    return entropy[6:] == _copy_id_tag(tenant_id, location_ref, entropy[:6])


# ----------------------------------------------------------------- failure domains


@dataclass(frozen=True, slots=True)
class Mount:
    location_prefix: str
    read_root: Path | None


@dataclass(frozen=True, slots=True)
class FailureDomain:
    domain_id: str
    mounts: tuple[Mount, ...]

    @property
    def read_roots(self) -> tuple[Path, ...]:
        return tuple(m.read_root for m in self.mounts if m.read_root is not None)


@dataclass(frozen=True, slots=True)
class ResolvedObject:
    domain: FailureDomain
    mount_prefix: str
    read_root: Path
    path: Path


@dataclass(frozen=True, slots=True)
class FailureDomains:
    """An operator-approved map of failure domains and their mounts. Parsed strictly."""

    domains: tuple[FailureDomain, ...]
    sha256: str

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "FailureDomains":
        if not isinstance(document, Mapping) or document.get("schemaVersion") != DOMAINS_SCHEMA:
            raise VerificationFailed(f"failure domains must declare schemaVersion {DOMAINS_SCHEMA}")
        if set(document) - {"schemaVersion", "domains"}:
            raise VerificationFailed("failure domains carry unknown fields")
        raw = document.get("domains")
        if not isinstance(raw, list) or len(raw) < 2:
            raise VerificationFailed("failure domains must list at least two domains")
        domains: list[FailureDomain] = []
        seen: set[str] = set()
        prefixes: list[tuple[str, str]] = []
        for entry in raw:
            if not isinstance(entry, Mapping) or set(entry) != {"id", "mounts"}:
                raise VerificationFailed("a failure domain has unknown or missing fields")
            domain_id = _clean_text(entry["id"], name="failure domain id", limit=128)
            if domain_id in seen:
                raise VerificationFailed(f"failure domain {domain_id!r} is listed twice")
            seen.add(domain_id)
            raw_mounts = entry["mounts"]
            if not isinstance(raw_mounts, list) or not raw_mounts:
                raise VerificationFailed(f"failure domain {domain_id!r} has no mounts")
            mounts: list[Mount] = []
            for mount in raw_mounts:
                if not isinstance(mount, Mapping) or not {"locationPrefix"} <= set(mount) <= {
                    "locationPrefix",
                    "readRoot",
                }:
                    raise VerificationFailed(f"a mount of {domain_id!r} has unknown or missing fields")
                prefix = _clean_text(mount["locationPrefix"], name="location prefix", limit=MAX_LOCATION_REF)
                if not prefix.endswith("/"):
                    raise VerificationFailed(f"location prefix {prefix!r} must end with '/'")
                root = None
                if mount.get("readRoot") is not None:
                    root = Path(_clean_text(mount["readRoot"], name="read root", limit=MAX_LOCATION_REF))
                    if not root.is_absolute():
                        raise VerificationFailed(f"read root of {domain_id!r} is not absolute")
                prefixes.append((prefix, domain_id))
                mounts.append(Mount(prefix, root))
            domains.append(FailureDomain(domain_id, tuple(mounts)))
        for index, (prefix, owner) in enumerate(prefixes):
            for other, _other_owner in prefixes[index + 1 :]:
                if prefix.startswith(other) or other.startswith(prefix):
                    raise VerificationFailed(f"location prefixes {prefix!r} and {other!r} overlap")
        canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
        return cls(tuple(domains), hashlib.sha256(canonical.encode("utf-8")).hexdigest())

    def domain_of(self, location_ref: str) -> FailureDomain | None:
        matches = [
            d for d in self.domains for m in d.mounts if location_ref.startswith(m.location_prefix)
        ]
        return matches[0] if len(matches) == 1 else None

    def resolve(self, location_ref: str) -> ResolvedObject:
        """The one object path a location names on this worker, or a refusal."""
        for domain in self.domains:
            for mount in domain.mounts:
                if not location_ref.startswith(mount.location_prefix):
                    continue
                if mount.read_root is None:
                    raise VerificationFailed("that location's mount is not readable on this worker")
                rest = location_ref[len(mount.location_prefix) :]
                parts = rest.split("/")
                if not rest or any(
                    p in ("", ".", "..") or any(c in p for c in _FORBIDDEN_SEGMENT_CHARS)
                    for p in parts
                ):
                    raise VerificationFailed("location_ref does not name an object under its mount")
                return ResolvedObject(
                    domain, mount.location_prefix, mount.read_root, mount.read_root.joinpath(*parts)
                )
        raise VerificationFailed("the copy's failure domain is not an approved domain")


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
    domains: FailureDomains, *, source_location: str, target_location: str
) -> tuple[ResolvedObject, dict[str, Any]]:
    source_domain = domains.domain_of(source_location)
    if source_domain is None:
        raise VerificationFailed("the source's failure domain is not an approved domain")
    if domains.domain_of(target_location) is None:
        raise VerificationFailed("the copy's failure domain is not an approved domain")
    target = domains.resolve(target_location)
    if source_domain.domain_id == target.domain.domain_id:
        raise VerificationFailed("the copy is in the same failure domain as its source")
    for root in source_domain.read_roots:
        if _within(target.path, root) or _within(target.read_root, root):
            raise VerificationFailed("the copy is read from the source's failure domain")
    object_device = _device_of(target.path)
    compared: list[str] = []
    for root in source_domain.read_roots:
        source_device = _device_of(root)
        if source_device is None:
            continue
        compared.append(str(root))
        if object_device is not None and object_device == source_device:
            raise VerificationFailed("the copy is on the same device as its source's domain")
    facts = {
        "sourceDomainId": source_domain.domain_id,
        "targetDomainId": target.domain.domain_id,
        "failureDomainsSha256": domains.sha256,
        "sourceRootsDeviceCompared": compared,
        "scope": "approved-domain-map; physical separation is operational evidence elsewhere",
    }
    return target, facts


def _read_object(target: ResolvedObject, *, os_type: str) -> ByteObservation:
    try:
        root = ReadRoot(target.read_root)
    except OSError:
        raise VerificationFailed("the copy's read root is not available on this worker") from None
    return verification.hash_file(target.path, allowed_root=root, os_type=os_type)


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
    linked_legacy_backup_id: str | None = None
    renewed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "backupId": self.backup_id,
            "sourceBackupId": self.source_backup_id,
            "replayed": self.replayed,
            "renewed": self.renewed,
            "linkedLegacyBackupId": self.linked_legacy_backup_id,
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


SUPPORTED_ISOLATION: Final[str] = "read committed"


class UnsupportedIsolation(VerificationFailed):
    """The caller's transaction is not READ COMMITTED; nothing was locked or written."""


def _require_read_committed(session: Session) -> None:
    """Refuse, before any lock or write, a transaction this module cannot order.

    The lock order (tenant, location, rows) only makes a call see what was
    committed before it if each statement takes a fresh snapshot after the
    lock it waited on -- READ COMMITTED, the level the repository's write paths
    are written for (``storage.locked_contribution``, ``run_seal``). Under
    REPEATABLE READ or SERIALIZABLE the snapshot is taken by the first
    statement, which for reconcile is the lock it then waits on, so it would
    enumerate as of *before* the writers it waited for, and report success.
    This reads the level only (``SHOW`` changes nothing); it never sets it, so
    neither the caller's transaction nor the server's defaults are altered.
    """
    level = str(session.execute(text("SHOW transaction_isolation")).scalar_one())
    if level.lower() != SUPPORTED_ISOLATION:
        raise UnsupportedIsolation(
            f"off-site backup records need a READ COMMITTED transaction; this one is "
            f"{level.upper()}. Nothing was locked or written."
        )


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


def _advisory_key(*parts: str) -> int:
    material = "\x1f".join(parts)
    return int.from_bytes(hashlib.sha256(material.encode("utf-8")).digest()[:8], "big", signed=True)


def location_lock_key(tenant_id: uuid.UUID, location_ref: str) -> int:
    return _advisory_key(LOCK_NAMESPACE, str(tenant_id), location_ref)


def tenant_lock_key(tenant_id: uuid.UUID) -> int:
    return _advisory_key(TENANT_LOCK_NAMESPACE, str(tenant_id))


def _lock_tenant(session: Session, *, tenant_id: uuid.UUID, exclusive: bool) -> None:
    """The tenant-wide order between reconcile and record/verify.

    Lock order everywhere in this module: this tenant lock, then a location
    lock, then rows. record and verify take it *shared* -- they never wait for
    one another here; locations order them -- and reconcile takes it
    *exclusive*, before it enumerates anything. So, per tenant, every call is
    serialisable: a reconcile sees exactly the record/verify calls ordered
    before it, and one ordered after it runs entirely after it. Which map is in
    force is not shared state: every call is judged under the map it was given.
    A worker still holding an older map after a reconcile can therefore make
    a withdrawn location count again; distribute the new map first, and a later
    reconcile withdraws it again.
    """
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    session.execute(text(f"SELECT {function}(:key)"), {"key": tenant_lock_key(tenant_id)})


def _lock_location(session: Session, *, tenant_id: uuid.UUID, location_ref: str) -> None:
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": location_lock_key(tenant_id, location_ref)},
    )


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
    if source.off_site:
        raise VerificationFailed(
            "the source must be the backup itself, not another off-site copy",
            cause_ref=source_backup_id,
        )
    return source


def _legacy_link_allowed(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    row: BackupRecord,
    source: BackupRecord,
    link_legacy_backup_id: str | None,
) -> bool:
    """Whether a pre-binding row may be linked to ``source`` -- only when asked by name.

    The catalogue cannot say which backup a pre-binding row was a copy of: its
    source is named only in an audit event this role cannot read (0047), and a
    unique matching backup *today* does not prove which one it was *then* (the
    original may have been deleted). So a link is never automatic. It needs the
    operator to name the row (``link_legacy_backup_id``) -- an explicit,
    audited assertion -- and then still its content equals the source's and the
    source is the only verified non-off-site backup in the tenant with that
    content. The caller has already refused rows carrying a derived identity
    (they name a source already) and re-reads the object's bytes.
    """
    if link_legacy_backup_id is None or row.backup_id != link_legacy_backup_id:
        return False
    if (row.checksum_sha256, row.byte_size, row.kind) != (
        source.checksum_sha256,
        source.byte_size,
        source.kind,
    ):
        return False
    candidates = session.scalars(
        select(BackupRecord).where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.off_site.is_(False),
            BackupRecord.verified.is_(True),
            BackupRecord.checksum_sha256 == source.checksum_sha256,
            BackupRecord.byte_size == source.byte_size,
            BackupRecord.kind == source.kind,
        )
    ).all()
    return [c.backup_id for c in candidates] == [source.backup_id]


# ------------------------------------------------------------------------- record


def record_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    source_backup_id: str,
    location_ref: str,
    domains: FailureDomains,
    actor_id: str,
    now: dt.datetime,
    retention_days: int = 35,
    os_type: str = "linux",
    link_legacy_backup_id: str | None = None,
) -> OffSiteCopyResult:
    """Record a verified off-site copy of ``source_backup_id``, or refuse.

    Runs inside the caller's transaction and tenant scope. Every refusal raises
    :class:`VerificationFailed` before any row is written, so a caller that
    rolls back on error leaves the catalogue exactly as it was.
    """
    _require_read_committed(session)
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

    _lock_tenant(session, tenant_id=tenant_id, exclusive=False)
    _lock_location(session, tenant_id=tenant_id, location_ref=ref)
    source = _locked_source(
        session, tenant_id=tenant_id, source_backup_id=source_backup_id, now=now
    )
    if source.location_ref == ref:
        raise VerificationFailed(
            "the copy must live somewhere other than its source", cause_ref=source_backup_id
        )
    target, domain_facts = _separate_domains(
        domains, source_location=source.location_ref, target_location=ref
    )
    def identity(linked: str | None) -> str:
        return copy_backup_id(
            tenant_id, source_backup_id, ref, target=target, linked_legacy_backup_id=linked
        )

    existing = session.scalars(
        select(BackupRecord)
        .where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.off_site.is_(True),
            BackupRecord.location_ref == ref,
        )
        .order_by(BackupRecord.backup_id)
        .with_for_update()
    ).all()
    for row in existing:
        if row.checksum_sha256 != source.checksum_sha256:
            raise VerificationFailed(
                "that off-site location already records different bytes",
                cause_ref=row.backup_id,
            )
    # Identities this source and object can have here: unlinked, or linked to one
    # of the pre-binding records at this location. Only the one the request asks
    # for is a replay; another of them is this copy recorded under a different
    # link, which the request contradicts.
    pre_binding = [r for r in existing if not is_copy_backup_id(tenant_id, ref, r.backup_id)]
    ours = {identity(None): None} | {identity(r.backup_id): r.backup_id for r in pre_binding}
    if link_legacy_backup_id is None:
        acceptable = set(ours)
    else:
        acceptable = {identity(link_legacy_backup_id)}
    bound: BackupRecord | None = None
    legacy: BackupRecord | None = None
    for row in existing:
        if row.backup_id in acceptable:
            bound = row
        elif row.backup_id in ours:
            linked = ours[row.backup_id]
            raise VerificationFailed(
                "this copy is already recorded "
                + (f"as a link of {linked}" if linked else "without a link")
                + "; the named pre-binding record is not the one it was bound to",
                cause_ref=row.backup_id,
            )
        elif not row.verified:
            continue  # demoted or superseded: no current claim to contradict
        elif is_copy_backup_id(tenant_id, ref, row.backup_id):
            raise VerificationFailed(
                "that off-site location is already recorded as a copy of another backup, "
                "or under a different approved mapping (re-verify that record: a mapping "
                "it no longer reproduces under demotes it, and then record again)",
                cause_ref=row.backup_id,
            )
        elif legacy is None and _legacy_link_allowed(
            session,
            tenant_id=tenant_id,
            row=row,
            source=source,
            link_legacy_backup_id=link_legacy_backup_id,
        ):
            legacy = row
        else:
            raise VerificationFailed(
                "that off-site location holds a record made before copies were bound to "
                "their source; its source cannot be told from the catalogue, so it is "
                "linked only when named explicitly (link_legacy_backup_id) and its "
                "source is the only backup with that content",
                cause_ref=row.backup_id,
            )
    if link_legacy_backup_id is not None and legacy is None and bound is None:
        raise VerificationFailed(
            "the named pre-binding record is not a current record at this location",
            cause_ref=link_legacy_backup_id,
        )

    # The bytes, read by this process from the object the location names.
    observation = _read_object(target, os_type=os_type)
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

    result = dict(
        source_backup_id=source_backup_id,
        observation=observation,
        source_domain_id=domain_facts["sourceDomainId"],
        target_domain_id=domain_facts["targetDomainId"],
    )
    detail: dict[str, Any] = {
        "sourceBackupId": source_backup_id,
        "sourceLocationRef": source.location_ref,
        "locationRef": ref,
        "objectPath": str(target.path),
        "observedSha256": observation.sha256,
        "observedBytes": observation.byte_size,
        "readRoot": str(_resolved(target.read_root)),
        "mountPrefix": target.mount_prefix,
        "identity": (
            "copy_backup_id(tenant, sourceBackupId, locationRef, targetDomainId, objectPath, "
            "linkedLegacyBackupId)"
        ),
        **domain_facts,
    }
    if bound is not None:
        if not bound.verified:
            raise VerificationFailed(
                "that copy's last re-verification failed; re-verify the existing record",
                cause_ref=bound.backup_id,
            )
        if bound.retention_until is None or bound.retention_until > now:
            if legacy is not None:
                # Already linked once; an undemoted pre-binding twin is a contradiction.
                raise VerificationFailed(
                    "the location holds two current records", cause_ref=legacy.backup_id
                )
            return OffSiteCopyResult(
                backup_id=bound.backup_id,
                replayed=True,
                linked_legacy_backup_id=ours.get(bound.backup_id),
                **result,
            )
        # Expired: the same copy, re-read now, starts a new retention window.
        bound.retention_until = now + dt.timedelta(days=retention_days)
        verify_backup(
            session,
            tenant_id=tenant_id,
            backup_id=bound.backup_id,
            checksum_sha256=observation.sha256,
            now=now,
        )
        _audit(session, actor=actor, action=AUDIT_RECORDED, outcome="allow", tenant_id=tenant_id,
               backup_id=bound.backup_id, now=now, detail={**detail, "renewed": True})
        return OffSiteCopyResult(backup_id=bound.backup_id, replayed=False, renewed=True, **result)

    row = BackupRecord(
        backup_id=identity(legacy.backup_id if legacy is not None else None),
        tenant_id=tenant_id,
        kind=source.kind,
        location_ref=ref,
        off_site=True,
        byte_size=observation.byte_size,
        checksum_sha256=observation.sha256,
        verified=True,
        verified_at=now,
        started_at=source.started_at,
        completed_at=now,
        retention_until=now + dt.timedelta(days=retention_days),
    )
    session.add(row)
    if legacy is not None:
        # Superseded, not deleted: its history stays; only the bound row counts.
        legacy.verified = False
        detail["linkedLegacyBackupId"] = legacy.backup_id
        detail["linkEvidence"] = (
            "operator named the pre-binding record; it carries no derived identity; the "
            "source is the only verified non-off-site backup in the tenant with this "
            "digest, size and kind; object bytes re-read"
        )
    session.flush()
    _audit(session, actor=actor, action=AUDIT_RECORDED, outcome="allow", tenant_id=tenant_id,
           backup_id=row.backup_id, now=now, detail=detail)
    return OffSiteCopyResult(
        backup_id=row.backup_id,
        replayed=False,
        linked_legacy_backup_id=legacy.backup_id if legacy is not None else None,
        **result,
    )


def _audit(session, *, actor, action, outcome, tenant_id, backup_id, now, detail) -> None:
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


# ----------------------------------------------------------------------- reverify


def _demote_others_at_location(
    session: Session, *, tenant_id: uuid.UUID, location_ref: str, keep: str
) -> list[str]:
    """Demote every *other* current off-site record at this tenant's location.

    One location holds at most one current record. Called under the
    location's advisory lock, inside the transaction that decides which
    record (if any) is current, so the change is atomic with that decision.
    Only this tenant and this exact location are touched.
    """
    demoted: list[str] = []
    for other in session.scalars(
        select(BackupRecord)
        .where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.off_site.is_(True),
            BackupRecord.location_ref == location_ref,
            BackupRecord.backup_id != keep,
            BackupRecord.verified.is_(True),
        )
        .order_by(BackupRecord.backup_id)
        .with_for_update()
    ):
        other.verified = False
        demoted.append(other.backup_id)
    return demoted


def _bound_source(
    session: Session, *, tenant_id: uuid.UUID, row: BackupRecord, target: ResolvedObject
) -> tuple[BackupRecord, str | None] | None:
    """The exact source (and explicit link, if any) a derived copy row names, if any.

    The identity is recomputed for every verified non-off-site backup with the
    row's content, unlinked and linked to each pre-binding record at the
    location; only what it was derived from reproduces it, and only while the
    location still resolves to the same object.
    """
    pre_binding = [
        r.backup_id
        for r in session.scalars(
            select(BackupRecord).where(
                BackupRecord.tenant_id == tenant_id,
                BackupRecord.off_site.is_(True),
                BackupRecord.location_ref == row.location_ref,
            )
        )
        if not is_copy_backup_id(tenant_id, row.location_ref, r.backup_id)
    ]
    candidates = session.scalars(
        select(BackupRecord).where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.off_site.is_(False),
            BackupRecord.verified.is_(True),
            BackupRecord.checksum_sha256 == row.checksum_sha256,
            BackupRecord.byte_size == row.byte_size,
            BackupRecord.kind == row.kind,
        )
    ).all()
    for candidate in candidates:
        for linked in [None, *pre_binding]:
            derived = copy_backup_id(
                tenant_id,
                candidate.backup_id,
                row.location_ref,
                target=target,
                linked_legacy_backup_id=linked,
            )
            if derived == row.backup_id:
                return candidate, linked
    return None


def reverify_off_site_copy(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    backup_id: str,
    domains: FailureDomains,
    actor_id: str,
    now: dt.datetime,
    os_type: str = "linux",
) -> ReverifyResult:
    """Re-check a recorded off-site copy: its binding, its separation, its bytes.

    The same rules as recording, under the map in force now:

    * the record's identity must still reproduce from an existing source and
      the location's current domain and read root -- a changed mapping, or a
      source that is gone, is not silently carried forward;
    * the source and the copy must still be separate failure domains;
    * the object the location names must still hash to the stored digest.

    Any of those failing is a committed outcome: the copy is demoted (digest
    and the last ``verified_at`` kept) with an audit event, so readiness stops
    counting it; re-recording is the explicit rebind. A failed read of the
    object demotes *every* current record of it at that location, so no other
    row keeps an object counted that was just seen to be wrong. Only a record
    whose identity reproduces is ever promoted -- a pre-binding record is not
    (record it with ``link_legacy_backup_id``). An observation that says
    nothing about the object (unsafe path, unreadable, changed during the
    read) raises and writes nothing.
    """
    _require_read_committed(session)
    if not isinstance(domains, FailureDomains):
        raise VerificationFailed("an approved failure-domain map is required")
    actor = _clean_text(actor_id, name="actor_id", limit=MAX_TEXT)

    def load(*, lock: bool) -> BackupRecord | None:
        query = select(BackupRecord).where(
            BackupRecord.tenant_id == tenant_id, BackupRecord.backup_id == backup_id
        )
        if lock:
            query = query.with_for_update()
        return session.scalars(query.execution_options(populate_existing=True)).first()

    # Same lock order as recording: the tenant lock (shared), the location's
    # advisory lock, then rows.
    unlocked = load(lock=False)
    if unlocked is None:
        raise VerificationFailed("backup is unavailable in this tenant")
    _lock_tenant(session, tenant_id=tenant_id, exclusive=False)
    _lock_location(session, tenant_id=tenant_id, location_ref=unlocked.location_ref)
    row = load(lock=True)
    if row is None:
        raise VerificationFailed("backup is unavailable in this tenant")
    if not row.off_site:
        raise VerificationFailed("that backup is not an off-site record", cause_ref=backup_id)
    if row.checksum_sha256 is None or not row.byte_size:
        raise VerificationFailed("off-site record has no stored digest", cause_ref=backup_id)

    detail: dict[str, Any] = {
        "locationRef": row.location_ref,
        "recordedSha256": row.checksum_sha256,
        "recordedBytes": row.byte_size,
        "lastVerifiedAt": row.verified_at.isoformat() if row.verified_at else None,
        "failureDomainsSha256": domains.sha256,
    }
    derived = is_copy_backup_id(tenant_id, row.location_ref, row.backup_id)
    reason: str | None = None
    object_failed = False
    observed_sha: str | None = None
    observed_bytes: int | None = None

    location_withdrawn = domains.domain_of(row.location_ref) is None
    if location_withdrawn:
        reason = "the location is not in the current approved failure-domain map"
    else:
        target = domains.resolve(row.location_ref)
        detail["objectPath"] = str(target.path)
        detail["readRoot"] = str(_resolved(target.read_root))
        if derived:
            binding = _bound_source(session, tenant_id=tenant_id, row=row, target=target)
            if binding is None:
                reason = (
                    "the record's identity no longer reproduces: its approved mapping "
                    "changed or its source is gone; record the copy again to rebind it"
                )
            else:
                source, linked = binding
                detail["sourceBackupId"] = source.backup_id
                detail["linkedLegacyBackupId"] = linked
                try:
                    _target, facts = _separate_domains(
                        domains,
                        source_location=source.location_ref,
                        target_location=row.location_ref,
                    )
                except VerificationFailed as refusal:
                    reason = f"no longer separate from its source: {refusal.message}"
                else:
                    detail.update(facts)
        if reason is None:
            try:
                observation = _read_object(target, os_type=os_type)
            except VerificationFailed as refusal:
                if refusal.message != _ABSENT_COPY:
                    raise
                reason, object_failed = "the off-site copy is absent", True
            else:
                observed_sha, observed_bytes = observation.sha256, observation.byte_size
                if observation.byte_size != row.byte_size:
                    reason = "the off-site copy is a different size than its record"
                    object_failed = True
                elif observation.sha256 != row.checksum_sha256:
                    reason = "the off-site copy no longer hashes to its recorded digest"
                    object_failed = True
    detail["observedSha256"], detail["observedBytes"] = observed_sha, observed_bytes

    if reason is None and not derived:
        raise VerificationFailed(
            "a record made before copies were bound to their source is not re-verified; "
            "record the copy (naming this record as link_legacy_backup_id) to bind it",
            cause_ref=backup_id,
        )
    if reason is None:
        verify_backup(
            session,
            tenant_id=tenant_id,
            backup_id=backup_id,
            checksum_sha256=row.checksum_sha256,
            now=now,
        )
        # This record is the one the current map reproduces for this location;
        # any other record still current here (another mapping, an earlier
        # binding) stops being current in the same transaction.
        detail["superseded"] = _demote_others_at_location(
            session, tenant_id=tenant_id, location_ref=row.location_ref, keep=backup_id
        )
        session.flush()
        action, outcome = AUDIT_REVERIFIED, "allow"
    else:
        # Demote, keep the history: the digest and the last successful
        # verified_at stay; readiness counts only verified rows.
        row.verified = False
        also: list[str] = []
        if object_failed or location_withdrawn:
            # The object was seen to be wrong, or the location is no longer an
            # approved off-site location at all: nothing recorded there is current.
            also = _demote_others_at_location(
                session, tenant_id=tenant_id, location_ref=row.location_ref, keep=backup_id
            )
        session.flush()
        action, outcome = AUDIT_REVERIFY_FAILED, "error"
        detail["reason"] = reason
        detail["alsoDemoted"] = also
    _audit(session, actor=actor, action=action, outcome=outcome, tenant_id=tenant_id,
           backup_id=backup_id, now=now, detail=detail)
    return ReverifyResult(
        backup_id=backup_id,
        passed=reason is None,
        reason=reason,
        observed_sha256=observed_sha,
        observed_bytes=observed_bytes,
    )


# ---------------------------------------------------------------------- reconcile


AUDIT_WITHDRAWN: Final[str] = "backup.off_site_copy_withdrawn"


def withdraw_unmapped_off_site_copies(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    domains: FailureDomains,
    actor_id: str,
    now: dt.datetime,
) -> list[str]:
    """Stop counting every current off-site record whose location left the map.

    Readiness cannot read the approved map -- it lives with the workers -- so a
    location removed from it would keep counting until something re-checks it.
    This is that re-check for a whole tenant. It first takes the tenant lock
    *exclusively* (see :func:`_lock_tenant`), so no record or verify of this
    tenant is in flight while it enumerates: the locations it withdraws are
    exactly those current after every call ordered before it. Then each
    withdrawn location is taken under its own lock (same order as everywhere),
    and every current record there is demoted with an audit event, all in one
    transaction. Approved locations, other tenants, and other tenants' locks
    are not touched. Returns the demoted IDs.
    """
    _require_read_committed(session)
    if not isinstance(domains, FailureDomains):
        raise VerificationFailed("an approved failure-domain map is required")
    actor = _clean_text(actor_id, name="actor_id", limit=MAX_TEXT)
    _lock_tenant(session, tenant_id=tenant_id, exclusive=True)
    locations = sorted(
        {
            location
            for location in session.scalars(
                select(BackupRecord.location_ref).where(
                    BackupRecord.tenant_id == tenant_id,
                    BackupRecord.off_site.is_(True),
                    BackupRecord.verified.is_(True),
                )
            )
            if domains.domain_of(location) is None
        }
    )
    withdrawn: list[str] = []
    for location in locations:
        _lock_location(session, tenant_id=tenant_id, location_ref=location)
        demoted = _demote_others_at_location(
            session, tenant_id=tenant_id, location_ref=location, keep=""
        )
        session.flush()
        for backup_id in demoted:
            _audit(session, actor=actor, action=AUDIT_WITHDRAWN, outcome="error",
                   tenant_id=tenant_id, backup_id=backup_id, now=now,
                   detail={"locationRef": location,
                           "reason": "the location is not in the current approved failure-domain map",
                           "failureDomainsSha256": domains.sha256})
        withdrawn.extend(demoted)
    return withdrawn
