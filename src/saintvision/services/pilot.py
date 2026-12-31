"""Pilot operations: backups, recovery drills, release and acceptance (S12).

AC-12 wants the pilot recorded — the release manifest, the acceptance, the
recovery evidence and the known limitations. The job of this module is to make
those records honest, which mostly means refusing to write a claim that the
measurements do not support.

The one piece of judgement worth stating: a database recovery drill must check
that the fencing sequence was advanced past the highest token issued before the
restore point. That is ERR-DESIGN-006, raised in the HO-DOC-CLAUDE-001 review
and still awaiting an ADR from Codex. Until that decision lands, the drill
refuses to pass without the check — an open design question should block a
claim of success, not be silently assumed away.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db.models import (
    TARGET_RPO_SECONDS,
    TARGET_RTO_SECONDS,
    AcceptanceRecord,
    BackupRecord,
    DataLocation,
    PermissionSnapshot,
    RecoveryDrill,
    ReleaseManifest,
    StorageCheck,
    StorageContribution,
)
from ..errors import RES_ARTIFACT_NOT_FOUND, RES_RELEASE_NOT_FOUND, VAL_SCHEMA, InvError
from ..ids import new_id
from . import release_sign_off
from . import release_acceptance_resolver

BACKUP_KINDS = ("base", "wal", "logical")
DRILL_SCOPES = ("database", "workspace", "artifact", "node")


@dataclass(frozen=True, slots=True)
class DrillMeasurement:
    """What a drill actually measured.

    Both fields are required for a pass. "The restore worked" without numbers
    is not evidence for a quantitative target.
    """

    rpo_seconds: int
    rto_seconds: int

    def validate(self) -> None:
        if self.rpo_seconds < 0 or self.rto_seconds < 0:
            raise InvError(VAL_SCHEMA, "measured durations must not be negative")


@dataclass(frozen=True, slots=True)
class ReleaseComponent:
    name: str
    kind: str
    digest: str

    def validate(self) -> None:
        if not self.name or not self.kind:
            raise InvError(VAL_SCHEMA, "a release component needs a name and a kind")
        if not self.digest:
            # A component without a digest makes the manifest unverifiable, and
            # the manifest is the whole point.
            raise InvError(VAL_SCHEMA, f"release component {self.name!r} has no digest")


def canonical_digest(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def record_backup(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    kind: str,
    location_ref: str,
    now: dt.datetime,
    off_site: bool = False,
    byte_size: int = 0,
    retention_days: int = 35,
) -> BackupRecord:
    """Record a backup that was taken.

    ``off_site`` is the caller's assertion and is stored as one. ADR-018
    separates a locally durable write from surviving the loss of the failure
    domain, and a backup beside the database it protects is why that
    distinction is in the plan.
    """
    if kind not in BACKUP_KINDS:
        raise InvError(VAL_SCHEMA, f"unknown backup kind: {kind!r}")

    row = BackupRecord(
        backup_id=new_id("backup"),
        tenant_id=tenant_id,
        kind=kind,
        location_ref=location_ref,
        off_site=off_site,
        byte_size=byte_size,
        started_at=now,
        retention_until=now + dt.timedelta(days=retention_days),
    )
    session.add(row)
    session.flush()
    return row


def verify_backup(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    backup_id: str,
    checksum_sha256: str,
    now: dt.datetime,
) -> BackupRecord:
    """Mark a backup verified. Requires a checksum — presence is not verification."""
    row = session.get(BackupRecord, backup_id)
    if row is None or row.tenant_id != tenant_id:
        raise InvError(RES_ARTIFACT_NOT_FOUND, "backup not found")
    if len(checksum_sha256 or "") != 64 or not all(
        c in "0123456789abcdef" for c in checksum_sha256
    ):
        raise InvError(VAL_SCHEMA, "checksum must be a lowercase hex SHA-256")
    row.checksum_sha256 = checksum_sha256
    row.verified = True
    row.verified_at = now
    session.flush()
    return row


def record_recovery_drill(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    scope: str,
    outcome: str,
    performed_by_user_id: str,
    now: dt.datetime,
    measurement: DrillMeasurement | None = None,
    backup_id: str | None = None,
    subject_id: str | None = None,
    fencing_verified: bool = False,
    fencing_note: str | None = None,
    integrity_verified: bool = False,
    evidence_id: str | None = None,
    target_rpo_seconds: int = TARGET_RPO_SECONDS,
    target_rto_seconds: int = TARGET_RTO_SECONDS,
    notes: dict[str, Any] | None = None,
) -> RecoveryDrill:
    """Record a recovery rehearsal.

    ``met_targets`` is computed from the measurements rather than accepted from
    the caller, so the flag and the numbers cannot disagree. A drill that
    exceeded the target is still recorded as a pass if it restored correctly —
    it just did not meet the target, and both facts are kept.
    """
    if scope not in DRILL_SCOPES:
        raise InvError(VAL_SCHEMA, f"unknown drill scope: {scope!r}")
    if outcome not in ("passed", "failed", "aborted"):
        raise InvError(VAL_SCHEMA, f"unknown drill outcome: {outcome!r}")

    if outcome == "passed":
        if measurement is None:
            raise InvError(
                VAL_SCHEMA,
                "a passing drill must carry measured RPO and RTO; "
                "'it worked' is not evidence for a quantitative target",
            )
        if not integrity_verified:
            raise InvError(
                VAL_SCHEMA,
                "a passing drill must have verified integrity by checksum, "
                "not by the data being present",
            )
        if scope == "database" and not fencing_verified:
            # ERR-DESIGN-006, still awaiting an ADR. An open design question
            # blocks the claim rather than being assumed away.
            raise InvError(
                VAL_SCHEMA,
                "a database recovery drill cannot pass without verifying that the "
                "fencing sequence was advanced past the last token issued before "
                "the restore point (ERR-DESIGN-006)",
            )
    if measurement is not None:
        measurement.validate()

    met = bool(
        outcome == "passed"
        and measurement
        and measurement.rpo_seconds <= target_rpo_seconds
        and measurement.rto_seconds <= target_rto_seconds
    )

    row = RecoveryDrill(
        drill_id=new_id("drill"),
        tenant_id=tenant_id,
        scope=scope,
        backup_id=backup_id,
        subject_id=subject_id,
        outcome=outcome,
        measured_rpo_seconds=measurement.rpo_seconds if measurement else None,
        measured_rto_seconds=measurement.rto_seconds if measurement else None,
        target_rpo_seconds=target_rpo_seconds,
        target_rto_seconds=target_rto_seconds,
        met_targets=met,
        fencing_verified=fencing_verified,
        fencing_note=fencing_note,
        integrity_verified=integrity_verified,
        performed_by_user_id=performed_by_user_id,
        performed_at=now,
        evidence_id=evidence_id,
        notes=notes or {},
    )
    session.add(row)
    session.flush()
    return row


def record_storage_check(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    contribution_id: str,
    now: dt.datetime,
    reachable: bool,
    sampled_count: int = 0,
    mismatch_count: int = 0,
    free_bytes: int | None = None,
    detail: dict[str, Any] | None = None,
) -> StorageCheck:
    """Record a contributed folder health check.

    ``healthy`` is derived: any checksum mismatch makes the folder unhealthy
    however many files were intact. A corrupted byte is not outvoted.
    """
    contribution = session.get(StorageContribution, contribution_id)
    if contribution is None or contribution.tenant_id != tenant_id:
        raise InvError(RES_ARTIFACT_NOT_FOUND, "storage contribution not found")
    if (
        type(sampled_count) is not int
        or type(mismatch_count) is not int
        or sampled_count < 0
        or mismatch_count < 0
    ):
        raise InvError(VAL_SCHEMA, "sample counts must be nonnegative integers")
    if type(reachable) is not bool or (detail is not None and not isinstance(detail, dict)):
        raise InvError(VAL_SCHEMA, "invalid storage observation")
    if mismatch_count > sampled_count:
        raise InvError(VAL_SCHEMA, "more mismatches than samples")

    row = StorageCheck(
        check_id=new_id("storage_check"),
        tenant_id=tenant_id,
        contribution_id=contribution_id,
        reachable=reachable,
        sampled_count=sampled_count,
        mismatch_count=mismatch_count,
        free_bytes=free_bytes,
        healthy=bool(
            reachable
            and sampled_count > 0
            and mismatch_count == 0
            and not (detail or {}).get("unverifiable")
        ),
        checked_at=now,
        detail=detail or {},
    )
    session.add(row)
    session.flush()
    return row


def contributions_needing_attention(
    session: Session, *, tenant_id: uuid.UUID, now: dt.datetime, stale_after_days: int = 7
) -> list[dict[str, Any]]:
    """Active contributions that are unhealthy or have not been checked lately.

    A folder that was healthy a month ago and has not been looked at since is
    reported alongside one that failed, because both mean the same thing
    operationally: nobody currently knows.
    """
    cutoff = now - dt.timedelta(days=stale_after_days)
    latest = (
        select(
            StorageCheck.contribution_id.label("contribution_id"),
            func.max(StorageCheck.checked_at).label("last_checked"),
        )
        .where(StorageCheck.tenant_id == tenant_id)
        .group_by(StorageCheck.contribution_id)
        .subquery()
    )
    rows = session.execute(
        select(StorageContribution, latest.c.last_checked)
        .join(
            latest,
            latest.c.contribution_id == StorageContribution.contribution_id,
            isouter=True,
        )
        .where(
            StorageContribution.tenant_id == tenant_id,
            StorageContribution.status == "active",
        )
    ).all()

    out: list[dict[str, Any]] = []
    for contribution, last_checked in rows:
        if last_checked is None:
            reason = "never checked"
        elif last_checked > now:
            reason = "future observation"
        elif last_checked < cutoff:
            reason = "stale"
        else:
            checks = session.scalars(
                select(StorageCheck)
                .where(
                    StorageCheck.tenant_id == tenant_id,
                    StorageCheck.contribution_id == contribution.contribution_id,
                    StorageCheck.checked_at == last_checked,
                )
                .execution_options(populate_existing=True)
            ).all()
            # Re-evaluate legacy rows, including ties, instead of trusting the
            # old boolean that labelled zero verifiable files as healthy.
            if checks and all(
                c.healthy
                and c.reachable
                and c.sampled_count > 0
                and c.mismatch_count == 0
                and isinstance(c.detail, dict)
                and not (c.detail or {}).get("unverifiable")
                for c in checks
            ):
                continue
            reason = "unhealthy"
        out.append(
            {
                "contributionId": contribution.contribution_id,
                "nodeId": contribution.node_id,
                "reason": reason,
                "lastChecked": last_checked,
            }
        )
    return out


def create_release_manifest(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    version: str,
    components: list[ReleaseComponent],
    created_by_user_id: str,
    now: dt.datetime,
) -> ReleaseManifest:
    """Pin what a release consists of.

    Every component carries a digest, so "we shipped R4" becomes checkable
    rather than a label. The manifest hash covers the ordered component list.
    """
    if not components:
        raise InvError(VAL_SCHEMA, "a release manifest needs at least one component")
    for component in components:
        component.validate()

    payload = [
        {"name": c.name, "kind": c.kind, "digest": c.digest}
        for c in sorted(components, key=lambda c: (c.kind, c.name))
    ]
    target_registry = release_acceptance_resolver.load_target_registry()
    row = ReleaseManifest(
        release_id=new_id("release"),
        tenant_id=tenant_id,
        version=version,
        components=payload,
        component_count=len(payload),
        manifest_sha256=canonical_digest(payload),
        created_by_user_id=created_by_user_id,
        created_at=now,
        target_registry_version=target_registry.document.registry_version,
        target_registry_git_blob_sha=target_registry.git_blob_sha,
        target_registry_file_sha256=target_registry.file_sha256,
    )
    session.add(row)
    session.flush()
    return row


def record_acceptance(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    release_id: str,
    acceptance_criterion: str,
    outcome: str,
    accepted_by_user_id: str,
    now: dt.datetime,
    known_limitations: list[str] | None = None,
    notes: str | None = None,
) -> AcceptanceRecord:
    """Record a person's decision on a release.

    The manifest hash is read from the release, not supplied: accepting "R4"
    and shipping a differently-composed R4 is the failure this prevents.

    A conditional acceptance without limitations is refused — that is a plain
    acceptance wearing a hedge, and AC-12 asks for the limitations to be
    recorded.
    """
    if outcome not in ("accepted", "conditional", "rejected"):
        raise InvError(VAL_SCHEMA, f"unknown acceptance outcome: {outcome!r}")

    release = session.get(ReleaseManifest, release_id)
    if release is None or release.tenant_id != tenant_id:
        raise InvError(RES_ARTIFACT_NOT_FOUND, "release manifest not found")

    limitations = list(known_limitations or [])
    if outcome == "conditional" and not limitations:
        raise InvError(
            VAL_SCHEMA,
            "a conditional acceptance must record what it is conditional on",
        )

    row = AcceptanceRecord(
        acceptance_id=new_id("acceptance"),
        tenant_id=tenant_id,
        release_id=release_id,
        acceptance_id_ref=acceptance_criterion,
        outcome=outcome,
        accepted_manifest_sha256=release.manifest_sha256,
        known_limitations=limitations,
        accepted_by_user_id=accepted_by_user_id,
        decided_at=now,
        notes=notes,
    )
    session.add(row)
    session.flush()
    return row


def take_permission_snapshot(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    subject_type: str,
    subject_id: str,
    grants: list[dict[str, Any]],
    now: dt.datetime,
) -> PermissionSnapshot:
    if subject_type not in ("user", "role", "node", "app_role"):
        raise InvError(VAL_SCHEMA, f"unknown subject type: {subject_type!r}")

    ordered = sorted(grants, key=lambda g: json.dumps(g, sort_keys=True, default=str))
    row = PermissionSnapshot(
        snapshot_id=new_id("permission_snapshot"),
        tenant_id=tenant_id,
        subject_type=subject_type,
        subject_id=subject_id,
        grants=ordered,
        digest_sha256=canonical_digest(ordered),
        taken_at=now,
    )
    session.add(row)
    session.flush()
    return row


def pilot_readiness(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    now: dt.datetime,
    release_id: str | None = None,
    observation=None,
) -> dict[str, Any]:
    """Whether the evidence AC-12 requires actually exists.

    Returns the gaps, not a verdict dressed as one. Every ``blocker`` is
    something that has not been recorded — the function does not decide whether
    the pilot is good, only whether it can be shown.

    ``release_id`` is optional. Most of what AC-12 asks for — a passing
    database drill, a verified backup, one that survives losing the domain,
    contributed folders somebody has actually looked at — is evidence about the
    deployment and not about which release is being cut. Requiring a manifest to
    see those gaps means nobody can see them until the release exists, which is
    backwards for something whose whole purpose is preparation. Without one, the
    acceptance side is reported as not assessed rather than as satisfied.
    """
    release = None
    if release_id is not None:
        release = session.get(ReleaseManifest, release_id)
        if release is None or release.tenant_id != tenant_id:
            raise InvError(RES_ARTIFACT_NOT_FOUND, "release manifest not found")

    acceptances = (
        list(
            session.scalars(
                select(AcceptanceRecord).where(
                    AcceptanceRecord.tenant_id == tenant_id,
                    AcceptanceRecord.release_id == release_id,
                )
            ).all()
        )
        if release_id is not None
        else []
    )
    database_drills = list(
        session.scalars(
            select(RecoveryDrill).where(
                RecoveryDrill.tenant_id == tenant_id,
                RecoveryDrill.scope == "database",
                RecoveryDrill.outcome == "passed",
            )
        ).all()
    )
    verified_backups = session.scalar(
        select(func.count())
        .select_from(BackupRecord)
        .where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.verified.is_(True),
            BackupRecord.retention_until > now,
        )
    )
    off_site_backups = session.scalar(
        select(func.count())
        .select_from(BackupRecord)
        .where(
            BackupRecord.tenant_id == tenant_id,
            BackupRecord.verified.is_(True),
            BackupRecord.off_site.is_(True),
            BackupRecord.retention_until > now,
        )
    )
    unhealthy = contributions_needing_attention(session, tenant_id=tenant_id, now=now)

    blockers: list[str] = []
    sign_off: release_sign_off.SignOff | None = None
    if release_id is None:
        # Not a blocker and not a pass: this call was not asked about a release,
        # so it has nothing to say about acceptance and says that instead.
        pass
    else:
        # The catalogue question stays a catalogue question: is the record there.
        if not any(a.acceptance_id_ref == "AC-12" for a in acceptances):
            blockers.append("no acceptance record for AC-12 in this release")
        # The *judgement* questions move to the one projection (design #282 §5). This
        # function used to decide two of them itself -- no ``rejected`` row may stand, no
        # row may name another manifest -- and it could disagree with the read route
        # about the same release. Both rules are gone from here; the projection owns
        # them, and a rejected criterion needs no separate rule because it is simply not
        # an accepted one.
        #
        # Reported beside the blockers rather than inside them, because "every record
        # AC-12 asks for exists" and "this release is operator-signed" are different
        # questions and this report's own scope line says so
        # ("record-catalog-not-operational-acceptance"). Folding the second into the
        # first would make a complete catalogue impossible to observe until the whole
        # two-person write path and its prerequisites are deployed.
        sign_off = release_sign_off.evaluate(
            session, tenant_id=tenant_id, release=release, now=now, observation=observation
        )
    if not database_drills:
        blockers.append("no passing database recovery drill")
    elif not any(
        d.met_targets and d.integrity_verified and d.fencing_verified for d in database_drills
    ):
        blockers.append("no database recovery drill meeting targets and integrity/fencing checks")
    if not verified_backups:
        blockers.append("no verified backup")
    if not off_site_backups:
        # ADR-018: local durability is not recovery from losing the domain.
        blockers.append("no verified off-site backup")
    if unhealthy:
        blockers.append(f"{len(unhealthy)} contributed folder(s) need attention")

    limitations: list[str] = []
    for record in acceptances:
        limitations.extend(record.known_limitations or [])
    missed_targets = [
        {
            "drillId": d.drill_id,
            "measuredRpoSeconds": d.measured_rpo_seconds,
            "measuredRtoSeconds": d.measured_rto_seconds,
            "targetRpoSeconds": d.target_rpo_seconds,
            "targetRtoSeconds": d.target_rto_seconds,
        }
        for d in database_drills
        if not d.met_targets
    ]

    return {
        "releaseId": release_id,
        "version": release.version if release else None,
        "manifestSha256": release.manifest_sha256 if release else None,
        # Stated rather than left to be inferred from a null release id: an
        # unassessed criterion must never read as a met one.
        "acceptanceAssessed": release_id is not None,
        # The single sign-off projection's answer (design #282 §5). ``None`` when this
        # call was not asked about a release, which is not the same as false.
        "operatorSignOff": None if sign_off is None else sign_off.operator_sign_off,
        "operatorSignOffBlockedBy": None if sign_off is None else sign_off.blocked_by,
        "signOffUnmet": (
            [] if sign_off is None else release_sign_off.unmet_criteria(sign_off)
        ),
        "acceptances": [
            {"criterion": a.acceptance_id_ref, "outcome": a.outcome} for a in acceptances
        ],
        "knownLimitations": limitations,
        # A drill can pass and still miss the target. Both are reported.
        "drillsMissingTargets": missed_targets,
        "contributionsNeedingAttention": unhealthy,
        "blockers": blockers,
        # Complete only when everything was actually looked at. Without a
        # release there is no acceptance record to check, so the evidence for
        # AC-12 cannot be complete however good the rest of it is.
        "catalogComplete": not blockers and release_id is not None,
        "scope": "record-catalog-not-operational-acceptance",
        "operationalAcceptanceAssessed": False,
        "unverified": [
            "operational RPO and full-service recovery",
            "off-site bytes and failure-domain proof",
            "physical Node and authenticated browser acceptance",
        ],
        "evidenceComplete": False,
    }


#: A read page is bounded so a tenant with a long release history cannot be
#: asked for all of it in one request. The ceiling is the contract's, not a
#: preference: ``ReleaseManifestPageResponse`` declares ``max_length=200``.
RELEASE_PAGE_MAX = 200
RELEASE_PAGE_DEFAULT = 50


def _release_components(manifest: ReleaseManifest) -> list[dict]:
    """The pinned component list, with entries that are not a mapping dropped.

    ``components`` is JSONB, so the column can hold a shape the current writer
    would never produce -- an older row, or a hand-edited one. A reader that
    assumed the shape would turn that into a 500; dropping the entry keeps the
    answer honest about what the row contains, and ``componentCount`` is read
    from its own column so the discrepancy stays visible rather than being
    papered over.
    """

    rows = manifest.components if isinstance(manifest.components, list) else []
    components = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, kind, digest = row.get("name"), row.get("kind"), row.get("digest")
        if not all(isinstance(value, str) and value for value in (name, kind, digest)):
            continue
        components.append({"name": name, "kind": kind, "digest": digest})
    return components


#: The quorum the write contract (``#282``, card 184) requires before a sign-off
#: exists at all. Named here so this reader reports "1 of 2" instead of a count
#: whose target lives only in a design document.
REQUIRED_DISTINCT_OPERATOR_COUNT = 2

#: Why ``operatorSignOff`` is false on every row this module produces. The write
#: The contract for human attestation exists (``#282``, card 184), but verified
#: fresh-auth supply and authoritative target/Evidence resolvers are still absent.
#: The value names the complete prerequisite boundary rather than leaving a reader
#: to decide whether "false" means nobody signed or this surface cannot tell.
OPERATOR_SIGN_OFF_BLOCKED_BY = "release-acceptance-prerequisites-unavailable"

#: Distinct operators whose decision is attested to a person. Zero, as a constant,
#: because the attestation this counts is ``#282``'s and nothing implements it yet.
#: It is not computed from the rows: no arrangement of rows this module can read
#: would make it anything else, and a function would invite someone to try.
CONFIRMED_OPERATOR_COUNT = 0


def matching_accepted_user_count(
    manifest: ReleaseManifest, acceptances: list[AcceptanceRecord]
) -> int:
    """How many **distinct user ids** have an ``accepted`` row pinning this composition.

    The recorded fact, and the name says only what is recorded. Two earlier names
    for this number were both wrong, each in a way worth keeping visible:

    * ``operator_sign_off``, returning true from exactly this condition on the
      reasoning that ``accepted_by_user_id`` is a foreign key to ``users`` and so
      "the system cannot sign its own acceptance". **Codex measured that and it is
      false**: ``users`` does not distinguish a person from a service, a Principal
      is built from any ``external_subject``, and the key proves only that the
      referenced row exists. A subject of ``svc:release-bot`` produced a true
      sign-off;
    * ``confirmed_operator_count``, which fixed the boolean but kept the word
      "operator" over a number a service account can raise. The coordinator
      reserved ``confirmedOperatorCount`` for human-attested operators (``#282``)
      and this count took a name that claims nothing.

    Distinct ids rather than rows, because the unique constraint is on (release,
    criterion) and counting rows would let one account reach a quorum by itself.
    """

    return len({
        str(record.accepted_by_user_id)
        for record in acceptances
        if record.outcome == "accepted"
        and str(record.accepted_manifest_sha256) == str(manifest.manifest_sha256)
    })


def _acceptance_payload(record: AcceptanceRecord, manifest: ReleaseManifest) -> dict:
    limitations = record.known_limitations if isinstance(record.known_limitations, list) else []
    return {
        "acceptanceId": record.acceptance_id,
        "acceptanceIdRef": record.acceptance_id_ref,
        "outcome": record.outcome,
        "acceptedManifestSha256": record.accepted_manifest_sha256,
        "manifestMatches": str(record.accepted_manifest_sha256)
        == str(manifest.manifest_sha256),
        "knownLimitations": [item for item in limitations if isinstance(item, str)],
        "decidedAt": record.decided_at,
    }


def _manifest_payload(manifest: ReleaseManifest, acceptances: list[AcceptanceRecord]) -> dict:
    """The recorded release. ``operatorSignOff`` and ``confirmedOperatorCount`` are literals.

    Not computations that currently evaluate to false and zero -- the literals.
    There is no input to this function that can change either, which is the
    point: a reader of the code should not have to work out whether some row
    could flip them. The number that does move with the rows is
    ``matchingAcceptedUserCount``, and its name says what it counts.
    """

    return {
        "releaseId": manifest.release_id,
        "version": manifest.version,
        "componentCount": int(manifest.component_count),
        "manifestSha256": manifest.manifest_sha256,
        "components": _release_components(manifest),
        "createdAt": manifest.created_at,
        "operatorSignOff": False,
        "operatorSignOffBlockedBy": OPERATOR_SIGN_OFF_BLOCKED_BY,
        "requiredDistinctOperatorCount": REQUIRED_DISTINCT_OPERATOR_COUNT,
        "confirmedOperatorCount": CONFIRMED_OPERATOR_COUNT,
        "matchingAcceptedUserCount": matching_accepted_user_count(manifest, acceptances),
        "acceptanceCount": len(acceptances),
    }


#: The three reads below are built by named functions rather than inline, so a test
#: can compile each one and assert the tenant predicate is in the SQL.
#:
#: Why that matters: row-level security also restricts these tables, so deleting an
#: explicit ``tenant_id ==`` condition leaves the cross-tenant test passing -- RLS
#: catches it and the assertion that was supposed to catch it never fires. Codex
#: measured exactly that. Defence in depth is worth having, but a layer no test can
#: see is a layer that can be deleted by accident, and then only RLS stands between a
#: bug and a cross-tenant read. Compiling the statement tests the layer itself.


def release_page_query(*, tenant_id, cursor: str | None = None, limit: int = 50):
    """The page read. Named so its SQL can be compiled and asserted."""

    query = select(ReleaseManifest).where(ReleaseManifest.tenant_id == tenant_id)
    if cursor:
        query = query.where(ReleaseManifest.release_id < cursor)
    return query.order_by(ReleaseManifest.release_id.desc()).limit(limit)


def release_detail_query(*, tenant_id, release_id: str):
    """The single-release read. Named for the same reason."""

    return select(ReleaseManifest).where(
        ReleaseManifest.tenant_id == tenant_id,
        ReleaseManifest.release_id == release_id,
    )


def acceptances_query(*, tenant_id, release_ids: list[str]):
    """The acceptance read. Named for the same reason."""

    return (
        select(AcceptanceRecord)
        .where(
            AcceptanceRecord.tenant_id == tenant_id,
            AcceptanceRecord.release_id.in_(release_ids),
        )
        .order_by(AcceptanceRecord.decided_at, AcceptanceRecord.acceptance_id)
    )


def _acceptances_for(session: Session, *, tenant_id, release_ids: list[str]) -> dict[str, list]:
    """Every acceptance row for these releases, grouped, in one query.

    One query rather than one per release: a page of fifty releases would
    otherwise be fifty-one round trips, and the page size is bounded precisely
    so this stays a single bounded read.
    """

    if not release_ids:
        return {}
    rows = session.scalars(
        acceptances_query(tenant_id=tenant_id, release_ids=release_ids)
    ).all()
    grouped: dict[str, list] = {release_id: [] for release_id in release_ids}
    for row in rows:
        grouped.setdefault(str(row.release_id), []).append(row)
    return grouped


def release_manifest_page(
    session: Session,
    *,
    tenant_id,
    limit: int = RELEASE_PAGE_DEFAULT,
    cursor: str | None = None,
) -> dict:
    """A bounded page of recorded releases, newest first.

    A tenant with no releases is an empty list. That is not a 404: the question
    "what has been released here" has an answer, and the answer is "nothing
    yet". Returning a not-found for it would make an empty pilot
    indistinguishable from a tenant the caller cannot see.
    """

    bounded = max(1, min(int(limit), RELEASE_PAGE_MAX))
    manifests = session.scalars(
        release_page_query(tenant_id=tenant_id, cursor=cursor, limit=bounded + 1)
    ).all()
    page = list(manifests[:bounded])
    acceptances = _acceptances_for(
        session, tenant_id=tenant_id, release_ids=[str(row.release_id) for row in page]
    )
    return {
        "items": [
            _manifest_payload(row, acceptances.get(str(row.release_id), [])) for row in page
        ],
        "nextCursor": str(page[-1].release_id) if len(manifests) > bounded and page else None,
    }


def release_manifest_detail(session: Session, *, tenant_id, release_id: str) -> dict:
    """One release and every acceptance decision recorded against it.

    A release in another tenant is the same ``RES-RELEASE-NOT-FOUND`` as one
    that does not exist -- the row is not visible under this tenant's scope, and
    saying "exists but not yours" would answer a question the caller is not
    allowed to ask.
    """

    manifest = session.scalars(
        release_detail_query(tenant_id=tenant_id, release_id=release_id)
    ).first()
    if manifest is None:
        raise InvError(RES_RELEASE_NOT_FOUND, "release manifest not found", status=404)
    acceptances = _acceptances_for(
        session, tenant_id=tenant_id, release_ids=[str(manifest.release_id)]
    ).get(str(manifest.release_id), [])
    return {
        "release": _manifest_payload(manifest, acceptances),
        "acceptances": [_acceptance_payload(row, manifest) for row in acceptances],
    }
