"""Read-only expiry countdown for attested VF-CL CI receipts.

Reads the canonical VF-CL task registry (``docs/vf-cl-task-registry.json``),
cross-checks it against ``docs/vf-cl-registry-manifest.json`` and the committed
authoritative receipt file(s), and reports remaining time until artifact expiry
along with the recommended refresh-by timestamp.

Design boundaries:
- Strictly read-only: never writes, modifies, or deletes repository files.
- Fail-closed on drift, duplicate JSON keys, missing receipt/bundle files,
  tampered receipt digests, non-UTC artifact timestamps, or invalid clocks.
- Preserves expiration enforcement untouched: ``tools/check_vf_cl_registry.py``
  and ``tools/verify_vf_cl_ci_attestation.py`` remain the authoritative gates.
  The exact boundary ``now >= expiresAt`` (equivalent to ``expiresAt <= now``
  in ``tools/check_vf_cl_registry.py``) is treated as expired and exits 1.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import sys
from typing import Any

try:
    from tools import check_vf_cl_registry as checker
    from tools import verify_vf_cl_ci_attestation as attestation_verifier
except ModuleNotFoundError:  # Direct ``python tools/vf_cl_expiry_countdown.py`` execution.
    import check_vf_cl_registry as checker
    import verify_vf_cl_ci_attestation as attestation_verifier


SCHEMA_VERSION = "vf-cl-expiry-countdown:1"
DEFAULT_REFRESH_LEAD_DAYS = 7
KST = dt.timezone(dt.timedelta(hours=9))

# Strict RFC3339 with explicit timezone offset; rejects naive timestamps, space
# separators, lowercase 't'/'z', and out-of-range offsets.  '-00:00' (RFC3339
# unknown local offset) is refused separately to match check_vf_cl_registry.py.
RFC3339_AWARE_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$"
)

STATUS_SEVERITY = {
    "none": 0,
    "ok": 1,
    "refresh-due": 2,
    "expired": 3,
}


class CountdownError(ValueError):
    """Raised when canonical registry/receipt inputs or clock arguments fail closed."""


def validate_refresh_lead_days(value: Any) -> int:
    """Require a non-negative integer lead window (rejecting booleans)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CountdownError(
            f"refresh_lead_days must be a non-negative integer, got {value!r}"
        )
    return value


def parse_utc_timestamp(value: Any, label: str) -> dt.datetime:
    """Parse a canonical UTC RFC3339 timestamp using checker's exact rule."""
    if not checker._is_utc_timestamp(value):
        raise CountdownError(f"{label} must be a UTC RFC3339 timestamp, got {value!r}")
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def parse_clock(value: str) -> dt.datetime:
    """Parse an explicit RFC3339 evaluation clock (UTC or fixed offset) to UTC."""
    if not isinstance(value, str) or not RFC3339_AWARE_TIMESTAMP.fullmatch(value):
        raise CountdownError(
            f"evaluation clock must be an RFC3339 timestamp with timezone offset, got {value!r}"
        )
    if value.endswith("-00:00"):
        raise CountdownError(
            "evaluation clock cannot use RFC3339 '-00:00' (unknown local offset)"
        )
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise CountdownError(f"evaluation clock is not a valid calendar date: {value!r}") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CountdownError(f"evaluation clock must include a timezone offset: {value!r}")
    return parsed.astimezone(dt.timezone.utc)


def _normalize_aware_utc(moment: dt.datetime, label: str) -> dt.datetime:
    if not isinstance(moment, dt.datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise CountdownError(f"{label} must be a timezone-aware datetime")
    return moment.astimezone(dt.timezone.utc)


def _format_utc(moment: dt.datetime) -> str:
    utc = moment.astimezone(dt.timezone.utc)
    if utc.microsecond:
        return utc.isoformat().replace("+00:00", "Z")
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_kst(moment: dt.datetime) -> str:
    kst = moment.astimezone(KST)
    if kst.microsecond:
        return kst.isoformat()
    return kst.strftime("%Y-%m-%dT%H:%M:%S+09:00")


def _delta_microseconds(delta: dt.timedelta) -> int:
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _split_duration(total_seconds: int) -> dict[str, int]:
    days, remainder = divmod(total_seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return {"days": days, "hours": hours, "minutes": minutes, "seconds": seconds}


def _resolve_within(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise CountdownError(f"{label} must be a non-empty relative path")
    rel_path = Path(relative)
    if rel_path.is_absolute():
        raise CountdownError(f"{label} must be relative to the repository root: {relative!r}")
    root_resolved = root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        raise CountdownError(f"{label} escapes the repository root: {relative!r}") from None
    return candidate


def compute_expiry_countdown(
    expires_at: dt.datetime,
    now: dt.datetime,
    *,
    refresh_lead_days: int = DEFAULT_REFRESH_LEAD_DAYS,
    created_at: dt.datetime | None = None,
) -> dict[str, Any]:
    """Compute deterministic countdown and refresh-by state for one expiry instant.

    Boundary rule mirrors ``tools/check_vf_cl_registry.py`` verbatim:
    ``expires_at <= now`` is expired (no grace period at exact equality).
    """
    lead_days = validate_refresh_lead_days(refresh_lead_days)
    expires_utc = _normalize_aware_utc(expires_at, "expires_at")
    now_utc = _normalize_aware_utc(now, "now")
    created_utc = (
        _normalize_aware_utc(created_at, "created_at") if created_at is not None else None
    )
    if created_utc is not None and created_utc >= expires_utc:
        raise CountdownError(
            f"evidence artifact createdAt ({_format_utc(created_utc)}) must precede "
            f"expiresAt ({_format_utc(expires_utc)})"
        )

    refresh_by_utc = expires_utc - dt.timedelta(days=lead_days)
    remaining_us = _delta_microseconds(expires_utc - now_utc)
    until_refresh_us = _delta_microseconds(refresh_by_utc - now_utc)

    expired = remaining_us <= 0
    refresh_due = until_refresh_us <= 0
    if expired:
        status = "expired"
        enforcement_status = "refused-expired"
    elif refresh_due:
        status = "refresh-due"
        enforcement_status = "active-before-expiry"
    else:
        status = "ok"
        enforcement_status = "active-before-expiry"

    seconds_remaining = (remaining_us + 999_999) // 1_000_000 if remaining_us > 0 else 0
    seconds_overdue = (-remaining_us) // 1_000_000 if remaining_us < 0 else 0
    seconds_until_refresh_by = (
        (until_refresh_us + 999_999) // 1_000_000 if until_refresh_us > 0 else 0
    )

    countdown = _split_duration(seconds_remaining)
    overdue = _split_duration(seconds_overdue)
    if not expired:
        countdown_label = (
            f"{countdown['days']}d {countdown['hours']:02d}h "
            f"{countdown['minutes']:02d}m {countdown['seconds']:02d}s remaining"
        )
    elif remaining_us == 0:
        countdown_label = "EXPIRED (at exact expiry instant)"
    elif seconds_overdue == 0:
        countdown_label = "EXPIRED (<1s overdue)"
    else:
        countdown_label = (
            f"EXPIRED ({overdue['days']}d {overdue['hours']:02d}h "
            f"{overdue['minutes']:02d}m {overdue['seconds']:02d}s overdue)"
        )

    result: dict[str, Any] = {
        "status": status,
        "expired": expired,
        "refreshDue": refresh_due,
        "enforcementStatus": enforcement_status,
        "evaluatedAtUtc": _format_utc(now_utc),
        "evaluatedAtKst": _format_kst(now_utc),
        "expiresAtUtc": _format_utc(expires_utc),
        "expiresAtKst": _format_kst(expires_utc),
        "refreshLeadDays": lead_days,
        "refreshByUtc": _format_utc(refresh_by_utc),
        "refreshByKst": _format_kst(refresh_by_utc),
        "secondsRemaining": seconds_remaining,
        "secondsOverdue": seconds_overdue,
        "secondsUntilRefreshBy": seconds_until_refresh_by,
        "exactDeltaMicroseconds": remaining_us,
        "countdown": countdown,
        "countdownLabel": countdown_label,
    }
    if created_utc is not None:
        result["createdAtUtc"] = _format_utc(created_utc)
        result["createdAtKst"] = _format_kst(created_utc)
    return result


def _validate_and_extract_card_countdown(
    card: dict[str, Any],
    manifest_entry: dict[str, Any],
    root: Path,
    now_utc: dt.datetime,
    refresh_lead_days: int,
) -> dict[str, Any]:
    identifier = card["id"]
    expectation = manifest_entry.get("ciVerifiedAttestation")
    if (
        not isinstance(expectation, dict)
        or set(expectation) != set(checker.ATTESTATION_EXPECTATION_KEYS)
    ):
        raise CountdownError(
            f"{identifier}: manifest ciVerifiedAttestation does not carry exact required keys"
        )
    recorded = card.get("ciVerifiedAttestation")
    if not isinstance(recorded, dict):
        raise CountdownError(f"{identifier}: registry is missing ciVerifiedAttestation object")

    if manifest_entry.get("impliesCiVerified") is True and card.get("ciVerified") is not True:
        raise CountdownError(
            f"{identifier}: manifest impliesCiVerified=True but registry ciVerified is "
            f"{card.get('ciVerified')!r}"
        )
    if type(card.get("operationallyAccepted")) is not bool:
        raise CountdownError(
            f"{identifier}: operationallyAccepted must be boolean, got "
            f"{card.get('operationallyAccepted')!r}"
        )

    receipt_relative = expectation["receiptPath"]
    bundle_relative = expectation["bundlePath"]
    receipt_path = _resolve_within(root, receipt_relative, f"{identifier}.receiptPath")
    bundle_path = _resolve_within(root, bundle_relative, f"{identifier}.bundlePath")
    if not receipt_path.is_file():
        raise CountdownError(f"{identifier}: attested receipt file is missing: {receipt_relative}")
    if not bundle_path.is_file() or bundle_path.stat().st_size == 0:
        raise CountdownError(
            f"{identifier}: attestation bundle file is missing or empty: {bundle_relative}"
        )

    try:
        receipt = attestation_verifier.load_receipt(receipt_path)
    except attestation_verifier.AttestationError as error:
        raise CountdownError(f"{identifier}: canonical receipt invalid: {error}") from None

    for field, actual, expected in (
        ("card", receipt.get("card"), identifier),
        ("repository", receipt.get("repository"), expectation["repository"]),
        ("workflowPath", receipt.get("workflowPath"), expectation["workflowPath"]),
        ("headSha", receipt.get("headSha"), expectation["headSha"]),
        ("headRef", receipt.get("headRef"), expectation["headRef"]),
    ):
        if actual != expected:
            raise CountdownError(
                f"{identifier}: receipt.{field} is {actual!r}, expected {expected!r}"
            )

    for field, expected in (
        ("runId", receipt.get("runId")),
        ("headSha", receipt.get("headSha")),
        ("headRef", receipt.get("headRef")),
        ("receipt", receipt_relative),
        ("bundle", bundle_relative),
    ):
        if recorded.get(field) != expected:
            raise CountdownError(
                f"{identifier}: registry ciVerifiedAttestation.{field} is {recorded.get(field)!r}, "
                f"expected {expected!r}"
            )

    receipt_artifact = receipt.get("evidenceArtifact")
    recorded_artifact = recorded.get("evidenceArtifact")
    if not isinstance(receipt_artifact, dict) or not isinstance(recorded_artifact, dict):
        raise CountdownError(f"{identifier}: evidenceArtifact metadata is missing")

    for field in ("id", "digest", "expiresAt"):
        if recorded_artifact.get(field) != receipt_artifact.get(field):
            raise CountdownError(
                f"{identifier}: registry evidenceArtifact.{field} differs from committed receipt"
            )

    created_dt = parse_utc_timestamp(
        receipt_artifact.get("createdAt"),
        f"{identifier}.receipt.evidenceArtifact.createdAt",
    )
    expires_dt = parse_utc_timestamp(
        recorded_artifact.get("expiresAt"),
        f"{identifier}.ciVerifiedAttestation.evidenceArtifact.expiresAt",
    )

    timing = compute_expiry_countdown(
        expires_dt,
        now_utc,
        refresh_lead_days=refresh_lead_days,
        created_at=created_dt,
    )

    return {
        "cardId": identifier,
        "ciVerified": card.get("ciVerified"),
        "operationallyAccepted": card.get("operationallyAccepted"),
        "runId": receipt["runId"],
        "workflowPath": receipt["workflowPath"],
        "headSha": receipt["headSha"],
        "headRef": receipt["headRef"],
        "receiptPath": receipt_relative,
        "bundlePath": bundle_relative,
        "receiptSha256": receipt["receiptSha256"],
        "artifactId": receipt_artifact["id"],
        "artifactName": receipt_artifact["name"],
        "artifactDigest": receipt_artifact["digest"],
        **timing,
    }


def build_countdown_report(
    *,
    registry_path: Path = checker.DEFAULT_REGISTRY,
    manifest_path: Path = checker.DEFAULT_MANIFEST,
    root: Path = checker.REPO_ROOT,
    now: dt.datetime | None = None,
    refresh_lead_days: int = DEFAULT_REFRESH_LEAD_DAYS,
) -> dict[str, Any]:
    """Read canonical VF-CL registry + manifest + receipts and compute expiry countdowns."""
    lead_days = validate_refresh_lead_days(refresh_lead_days)
    now_utc = (
        dt.datetime.now(dt.timezone.utc)
        if now is None
        else _normalize_aware_utc(now, "now")
    )

    try:
        registry = checker.load_json_strictly(registry_path, "the registry")
    except checker.RegistryUnusable as error:
        raise CountdownError(str(error)) from None

    if not isinstance(registry, dict) or not isinstance(registry.get("cards"), list):
        raise CountdownError("the registry must be an object with a cards array")

    identifiers: list[str] = []
    seen_ids: set[str] = set()
    for card in registry["cards"]:
        if not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"]:
            raise CountdownError("every registry card must have a non-empty string id")
        if card["id"] in seen_ids:
            raise CountdownError(f"duplicate card id in registry: {card['id']!r}")
        seen_ids.add(card["id"])
        identifiers.append(card["id"])

    try:
        manifest = checker.load_manifest(manifest_path, identifiers)["cards"]
    except checker.RegistryUnusable as error:
        raise CountdownError(str(error)) from None

    tracked_cards: list[dict[str, Any]] = []
    for card in registry["cards"]:
        identifier = card["id"]
        entry = manifest[identifier]
        if entry.get("impliesCiVerified") is True or "ciVerifiedAttestation" in card:
            tracked_cards.append(
                _validate_and_extract_card_countdown(
                    card, entry, root, now_utc, lead_days
                )
            )

    ok_count = sum(1 for item in tracked_cards if item["status"] == "ok")
    refresh_due_count = sum(1 for item in tracked_cards if item["status"] == "refresh-due")
    expired_count = sum(1 for item in tracked_cards if item["status"] == "expired")

    worst_status = "none"
    for item in tracked_cards:
        if STATUS_SEVERITY[item["status"]] > STATUS_SEVERITY[worst_status]:
            worst_status = item["status"]

    earliest = (
        min(tracked_cards, key=lambda item: (item["exactDeltaMicroseconds"], item["cardId"]))
        if tracked_cards
        else None
    )

    try:
        rel_registry = registry_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_registry = str(registry_path)
    try:
        rel_manifest = manifest_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_manifest = str(manifest_path)

    return {
        "schemaVersion": SCHEMA_VERSION,
        "readOnly": True,
        "verificationScope": "read-only-canonical-registry-countdown",
        "registryPath": rel_registry,
        "registryVersion": registry.get("version"),
        "manifestPath": rel_manifest,
        "evaluatedAtUtc": _format_utc(now_utc),
        "evaluatedAtKst": _format_kst(now_utc),
        "refreshLeadDays": lead_days,
        "summary": {
            "totalTracked": len(tracked_cards),
            "ok": ok_count,
            "refreshDue": refresh_due_count,
            "expired": expired_count,
            "worstStatus": worst_status,
            "earliestCardId": earliest["cardId"] if earliest else None,
            "earliestExpiresAtUtc": earliest["expiresAtUtc"] if earliest else None,
            "earliestExpiresAtKst": earliest["expiresAtKst"] if earliest else None,
            "earliestRefreshByUtc": earliest["refreshByUtc"] if earliest else None,
            "earliestRefreshByKst": earliest["refreshByKst"] if earliest else None,
        },
        "cards": tracked_cards,
        "enforcementNote": (
            "Read-only countdown derived from canonical registry, manifest, and receipt files. "
            "Authoritative Sigstore verification and strict expiresAt <= now enforcement remain "
            "unchanged in tools/verify_vf_cl_ci_attestation.py and tools/check_vf_cl_registry.py."
        ),
    }


def format_text_report(report: dict[str, Any]) -> str:
    """Render an ASCII-safe human-readable summary for terminals (including Windows CP949)."""
    summary = report["summary"]
    lines = [
        f"VF-CL Attestation Expiry Countdown (read-only, registry v{report.get('registryVersion')})",
        f"Evaluated : {report['evaluatedAtUtc']} ({report['evaluatedAtKst']} KST)",
        f"Lead days : {report['refreshLeadDays']}d before expiry",
        (
            f"Summary   : tracked={summary['totalTracked']} "
            f"ok={summary['ok']} refresh-due={summary['refreshDue']} "
            f"expired={summary['expired']} worst={summary['worstStatus']}"
        ),
    ]
    for card in report["cards"]:
        lines.extend(
            [
                "",
                f"[{card['cardId']}] status={card['status']} enforcement={card['enforcementStatus']}",
                f"  runId       : {card['runId']} (head {card['headSha'][:12]} on {card['headRef']})",
                f"  artifact    : {card['artifactId']} ({card['artifactName']})",
                f"  expiresAt   : {card['expiresAtUtc']} ({card['expiresAtKst']} KST)",
                f"  refreshBy   : {card['refreshByUtc']} ({card['refreshByKst']} KST)",
                f"  countdown   : {card['countdownLabel']}",
                (
                    f"  acceptance  : ciVerified={card['ciVerified']} "
                    f"operationallyAccepted={card['operationallyAccepted']}"
                ),
            ]
        )
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    result.add_argument("--registry", type=Path, default=checker.DEFAULT_REGISTRY)
    result.add_argument("--manifest", type=Path, default=checker.DEFAULT_MANIFEST)
    result.add_argument("--root", type=Path, default=checker.REPO_ROOT)
    result.add_argument(
        "--now",
        type=str,
        default=None,
        help="Optional RFC3339 evaluation timestamp with timezone offset (default: current UTC).",
    )
    result.add_argument(
        "--refresh-lead-days",
        type=int,
        default=DEFAULT_REFRESH_LEAD_DAYS,
        help=f"Days before expiresAt when refresh-due starts (default: {DEFAULT_REFRESH_LEAD_DAYS}).",
    )
    result.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON instead of text.",
    )
    result.add_argument(
        "--fail-on-refresh-due",
        action="store_true",
        help="Exit 1 during the refresh-due window in addition to expired.",
    )
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        clock = parse_clock(args.now) if args.now is not None else None
        report = build_countdown_report(
            registry_path=args.registry,
            manifest_path=args.manifest,
            root=args.root,
            now=clock,
            refresh_lead_days=args.refresh_lead_days,
        )
    except CountdownError as error:
        print(f"unusable: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        print(f"unusable: {type(error).__name__}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_text_report(report))

    summary = report["summary"]
    if summary["expired"] > 0:
        return 1
    if args.fail_on_refresh_due and summary["refreshDue"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
