#!/usr/bin/env python3
"""Re-derive and validate the VF-GM six-card machine registry against the tree.

Follows the fail-closed discipline established by tools/check_vf_cl_registry.py:
- Strict JSON parsing refusing duplicate keys anywhere in registry, manifest, or receipt.
- Exact bool/int type checks (so True/False cannot satisfy integer counts or vice versa).
- Separate manifest (docs/vf-gm-registry-manifest.json) that the registry cannot relax:
  refuses missing/extra cards, re-derives `implemented` from actual files/references in
  the tree, verifies every closed blocker against the tree, and forbids reopened
  `forbiddenBlockers`.
- Counts `acceptedCards` from `operationallyAccepted is True` and refuses operational
  acceptance whenever blockers remain open, state != "accepted", or any required
  verification stage is false.
- Refuses open blockers that reference already-merged pull requests.
- Enforces candidate-tree provenance (`verifiedAgainst.tree` and optional
  `verifiedAgainst.verifierFollowUpTree` must be valid 40-hex commits in git history;
  if `candidate: true`, `reverifyAt` must be set and fails once a candidate tree
  reaches `origin/<reverifyAt>`; if `evidenceReceipt` is declared, it must exist,
  pass, stay mock-scoped, and match `verifiedAgainst.tree` with a clean checkout; if
  `reconciliationReceipts` is declared, every registered tracked browser receipt is
  validated against its recorded SHA-256 digest, card identity, pass/honesty-boundary
  invariants, and applicable source revision within the legitimate source trees).

Exit codes:
  0: registry matches tree and invariants
  1: drift or invariant violation detected
  2: registry or manifest is unusable
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRY = REPO_ROOT / "docs/vf-gm-task-registry.json"
DEFAULT_MANIFEST = REPO_ROOT / "docs/vf-gm-registry-manifest.json"
MANIFEST_SCHEMA = "vf-gm-registry-manifest:1"
EVIDENCE_SCHEMA = "vf-gm-01-responsive-a11y:1"
VF_GM_06_EVIDENCE_SCHEMA = "vf-gm-06-strict-csp-browser-matrix-v2"
MOCK_BROWSER_PASS_STATUS = "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION"
EXPECTED_CARDS = (
    "VF-GM-01",
    "VF-GM-02",
    "VF-GM-03",
    "VF-GM-04",
    "VF-GM-05",
    "VF-GM-06",
)
CARDS_WITH_HEALTHZ_GUARD = frozenset({"VF-GM-02", "VF-GM-03", "VF-GM-04"})
RECEIPT_ENTRY_KEYS = frozenset({"path", "trackedBlobSha256", "sourceRevision"})
CARD_CONTAINER_METADATA_KEYS = frozenset(
    {"mechanicallyCheckedByRegistryTool", "scope", "offlineVerifierReview"}
)
VALID_SOURCE_REVISION_REFS = frozenset({"tree", "verifierFollowUpTree"})
VALID_VERIFIER_PATH_FIELDS = frozenset({"toolPath", "verifierPath"})
VALID_VERIFIER_SHA_FIELDS = frozenset({"toolSha256", "verifierSha256"})
VALID_STATES = frozenset({"planned", "in_progress", "review", "blocked", "accepted"})
BOOLEAN_FIELDS = (
    "locallyVerified",
    "ciVerified",
    "independentlyReviewed",
    "operationallyAccepted",
)
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
PULL_REQUEST = re.compile(r"(?:\bpr-|#)(\d{1,5})\b")
CHECK_KINDS = ("references", "absent", "path-exists", "path-absent")


class RegistryUnusable(ValueError):
    """The registry or manifest cannot be evaluated."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for key, value in pairs:
        if key in seen:
            raise RegistryUnusable(f"duplicate JSON key {key!r}")
        seen[key] = value
    return seen


def load_json_strictly(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except RegistryUnusable as refusal:
        raise RegistryUnusable(f"{label}: {refusal}") from None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RegistryUnusable(f"{label} is not readable JSON: {type(error).__name__}") from None
    if not isinstance(value, dict):
        raise RegistryUnusable(f"{label} must be a JSON object")
    return value


def shallow_repository(root: Path) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def commit_exists(sha: str, root: Path) -> bool:
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=root,
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )


def ancestry(candidate: str, descendant: str, root: Path) -> bool | None:
    if not (commit_exists(candidate, root) and commit_exists(descendant, root)):
        return None
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", candidate, descendant],
            cwd=root,
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )


def remote_tip(ref: str, root: Path) -> str | None:
    done = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{ref}"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    tip = done.stdout.strip()
    return tip if done.returncode == 0 and tip else None


def git_blob_sha256(rev: str, rel_path: str, root: Path) -> str | None:
    done = subprocess.run(
        ["git", "cat-file", "blob", f"{rev}:{rel_path}"],
        cwd=root,
        capture_output=True,
    )
    if done.returncode != 0:
        return None
    return hashlib.sha256(done.stdout).hexdigest()


def merged_pull_requests(root: Path) -> set[int]:
    result = subprocess.run(
        ["git", "log", "--format=%s%n%b"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RegistryUnusable("git log failed; cannot inspect merged pull requests")
    merged: set[int] = set()
    for line in result.stdout.splitlines():
        lowered = line.lower()
        if "merge" not in lowered and "landed" not in lowered:
            continue
        for match in re.finditer(r"#(\d{1,5})\b", line):
            merged.add(int(match.group(1)))
    return merged


def same_claim(left: object, right: object) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return left == right


def run_check(check: dict[str, Any], root: Path) -> bool:
    kind = check.get("kind")
    rel = check.get("path")
    if kind not in CHECK_KINDS or not isinstance(rel, str) or not rel.strip():
        raise RegistryUnusable(f"malformed check {check!r}")
    target = (root / rel).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        raise RegistryUnusable(f"check path escapes repo root: {rel!r}") from None
    if kind == "path-exists":
        return target.is_file()
    if kind == "path-absent":
        return not target.exists()
    text = check.get("text")
    if not isinstance(text, str) or not text:
        raise RegistryUnusable(f"check {kind!r} requires non-empty text")
    if not target.is_file():
        return kind == "absent"
    content = target.read_text(encoding="utf-8", errors="replace")
    present = text in content
    return present if kind == "references" else not present


def load_manifest(path: Path, identifiers: list[str]) -> dict[str, Any]:
    if not path.is_file():
        raise RegistryUnusable(f"the re-derivation manifest is missing: {path.name}")
    manifest = load_json_strictly(path, "the manifest")
    if manifest.get("schemaVersion") != MANIFEST_SCHEMA:
        raise RegistryUnusable(f"the manifest must declare schemaVersion {MANIFEST_SCHEMA}")
    cards = manifest.get("cards")
    if not isinstance(cards, dict):
        raise RegistryUnusable("the manifest must carry a cards object")
    missing = [name for name in identifiers if name not in cards]
    if missing:
        raise RegistryUnusable(f"the manifest does not cover {', '.join(missing)}")
    unknown = [name for name in cards if name not in identifiers]
    if unknown:
        raise RegistryUnusable(
            f"the manifest covers cards the registry does not have: {', '.join(sorted(unknown))}"
        )
    for name, entry in cards.items():
        if not isinstance(entry, dict):
            raise RegistryUnusable(f"manifest entry for {name} is not an object")
        implied = entry.get("impliesImplemented")
        if (
            implied is not True
            and implied is not False
            and implied is not None
            and implied != "partial"
        ):
            raise RegistryUnusable(f"{name}.impliesImplemented is {implied!r}")
        checks = entry.get("checks")
        if not isinstance(checks, list):
            raise RegistryUnusable(f"{name} requires a checks array")
        if implied is not None and not checks:
            raise RegistryUnusable(f"{name} claims impliesImplemented={implied!r} with no checks")
        if "impliesCiVerified" not in entry:
            raise RegistryUnusable(f"{name} must declare impliesCiVerified")
        ci_implied = entry["impliesCiVerified"]
        if ci_implied is not True and ci_implied is not False and ci_implied is not None:
            raise RegistryUnusable(f"{name}.impliesCiVerified is {ci_implied!r}")
        if ci_implied is None and not str(entry.get("whyCiVerified") or "").strip():
            raise RegistryUnusable(
                f"{name} asserts nothing about ciVerified and lacks whyCiVerified"
            )
        closed = entry.get("closedBlockers", {})
        if not isinstance(closed, dict):
            raise RegistryUnusable(f"{name}.closedBlockers must be an object")
        forbidden = entry.get("forbiddenBlockers", [])
        if not isinstance(forbidden, list) or not all(
            isinstance(v, str) and v.strip() for v in forbidden
        ):
            raise RegistryUnusable(f"{name}.forbiddenBlockers must be a list of strings")
        _validate_manifest_receipt_spec(name, entry.get("reconciliationReceipts"))
    return manifest


def _validate_manifest_slot_spec(label: str, spec: object) -> None:
    if not isinstance(spec, dict):
        raise RegistryUnusable(f"{label} must be an object")
    schema_ver = spec.get("schemaVersion")
    if not isinstance(schema_ver, str) or not schema_ver.strip():
        raise RegistryUnusable(f"{label}.schemaVersion must be a non-empty string")
    vpath = spec.get("verifierPath")
    if (
        not isinstance(vpath, str)
        or not vpath.strip()
        or Path(vpath).is_absolute()
        or ".." in Path(vpath).parts
    ):
        raise RegistryUnusable(f"{label}.verifierPath must be a clean relative path")
    if spec.get("verifierPathField") not in VALID_VERIFIER_PATH_FIELDS:
        raise RegistryUnusable(
            f"{label}.verifierPathField must be one of {sorted(VALID_VERIFIER_PATH_FIELDS)}"
        )
    if spec.get("verifierShaField") not in VALID_VERIFIER_SHA_FIELDS:
        raise RegistryUnusable(
            f"{label}.verifierShaField must be one of {sorted(VALID_VERIFIER_SHA_FIELDS)}"
        )
    if spec.get("sourceRevisionRef") not in VALID_SOURCE_REVISION_REFS:
        raise RegistryUnusable(
            f"{label}.sourceRevisionRef must be one of {sorted(VALID_SOURCE_REVISION_REFS)}"
        )
    if "expectedEngineFamilies" in spec:
        ef = spec["expectedEngineFamilies"]
        if (
            not isinstance(ef, list)
            or not ef
            or not all(isinstance(v, str) and v.strip() for v in ef)
        ):
            raise RegistryUnusable(
                f"{label}.expectedEngineFamilies must be a non-empty list of strings"
            )


def _validate_manifest_receipt_spec(card_name: str, spec: object) -> None:
    if not isinstance(spec, dict):
        raise RegistryUnusable(f"{card_name}.reconciliationReceipts must be an object")
    mode = spec.get("mode")
    if mode == "direct":
        _validate_manifest_slot_spec(f"{card_name}.reconciliationReceipts", spec)
    elif mode == "slots":
        slots = spec.get("slots")
        if not isinstance(slots, dict) or not slots:
            raise RegistryUnusable(
                f"{card_name}.reconciliationReceipts.slots must be a non-empty object"
            )
        for slot_name, slot_spec in slots.items():
            if (
                not isinstance(slot_name, str)
                or not slot_name.strip()
                or slot_name in CARD_CONTAINER_METADATA_KEYS
                or slot_name in RECEIPT_ENTRY_KEYS
            ):
                raise RegistryUnusable(
                    f"{card_name}.reconciliationReceipts.slots has invalid slot name {slot_name!r}"
                )
            _validate_manifest_slot_spec(
                f"{card_name}.reconciliationReceipts.slots.{slot_name}", slot_spec
            )
    else:
        raise RegistryUnusable(
            f"{card_name}.reconciliationReceipts.mode must be 'direct' or 'slots', not {mode!r}"
        )


def _resolve_repo_path(
    rel: object,
    root: Path,
    label: str,
    findings: list[str],
) -> Path | None:
    if not isinstance(rel, str) or not rel.strip():
        findings.append(f"{label} must be a non-empty relative path")
        return None
    if Path(rel).is_absolute():
        findings.append(f"{label} escapes repo root: {rel!r}")
        return None
    resolved = (root / rel).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        findings.append(f"{label} escapes repo root: {rel!r}")
        return None
    if not resolved.is_file():
        findings.append(f"{label} file missing: {rel}")
        return None
    return resolved


def _validate_honesty_boundary(
    receipt: dict[str, Any],
    label: str,
    findings: list[str],
) -> None:
    mock_values: list[object] = []
    real_values: list[object] = []

    if "mockContractOnly" in receipt:
        mock_values.append(receipt["mockContractOnly"])
    if "realUserOrHardwareAcceptance" in receipt:
        real_values.append(receipt["realUserOrHardwareAcceptance"])

    hb = receipt.get("honestyBoundary")
    if hb is not None:
        if not isinstance(hb, dict):
            findings.append(f"{label}: honestyBoundary must be an object")
        else:
            if "mockContractOnly" in hb:
                mock_values.append(hb["mockContractOnly"])
            if "realUserOrHardwareAcceptance" in hb:
                real_values.append(hb["realUserOrHardwareAcceptance"])

    if not mock_values or any(v is not True for v in mock_values):
        findings.append(f"{label}: mockContractOnly must be true")
    if not real_values or any(v is not False for v in real_values):
        findings.append(f"{label}: realUserOrHardwareAcceptance must be false")


def _extract_reconciliation_entries(
    cid: str,
    card_entry: object,
    manifest_spec: dict[str, Any],
    findings: list[str],
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    if not isinstance(card_entry, dict):
        findings.append(f"{cid}: reconciliationReceipts entry must be an object")
        return []
    mode = manifest_spec["mode"]
    has_direct = any(key in card_entry for key in RECEIPT_ENTRY_KEYS)
    nested_dicts = [k for k, v in card_entry.items() if isinstance(v, dict)]

    if mode == "direct":
        if nested_dicts:
            findings.append(
                f"{cid}: manifest requires a direct receipt entry, found unexpected nested slots: "
                f"{', '.join(sorted(nested_dicts))}"
            )
        if not has_direct:
            findings.append(f"{cid}: reconciliationReceipts entry is missing direct receipt fields")
            return []
        return [(cid, card_entry, manifest_spec)]

    # mode == "slots"
    if has_direct:
        findings.append(f"{cid}: manifest requires named receipt slots, not direct receipt fields")
    expected_slots: dict[str, dict[str, Any]] = manifest_spec["slots"]
    actual_slot_keys = {
        key
        for key in card_entry
        if key not in CARD_CONTAINER_METADATA_KEYS and key not in RECEIPT_ENTRY_KEYS
    }
    missing_slots = sorted(set(expected_slots.keys()) - actual_slot_keys)
    extra_slots = sorted(actual_slot_keys - set(expected_slots.keys()))
    for slot_name in missing_slots:
        findings.append(f"{cid}.{slot_name}: missing required receipt slot")
    for slot_name in extra_slots:
        findings.append(f"{cid}.{slot_name}: unexpected extra receipt slot")

    extracted: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for slot_name, slot_spec in expected_slots.items():
        if slot_name not in card_entry:
            continue
        slot_val = card_entry[slot_name]
        if not isinstance(slot_val, dict):
            findings.append(f"{cid}.{slot_name}: reconciliationReceipts entry must be an object")
            continue
        extracted.append((f"{cid}.{slot_name}", slot_val, slot_spec))
    return extracted


def _validate_reconciliation_receipt_entry(
    *,
    label: str,
    cid: str,
    entry: dict[str, Any],
    slot_spec: dict[str, Any],
    root: Path,
    tree_map: dict[str, str | None],
    evidence_receipt_rel: str | None,
    seen_paths: dict[Path, str],
    seen_recorded_digests: dict[str, str],
    seen_actual_digests: dict[str, str],
    check_git: bool,
    findings: list[str],
) -> None:
    expected_sha = entry.get("trackedBlobSha256")
    sha_valid = isinstance(expected_sha, str) and bool(SHA256_PATTERN.fullmatch(expected_sha))
    if not sha_valid:
        findings.append(
            f"{label}: trackedBlobSha256 must be a 64-hex lowercase sha256, not {expected_sha!r}"
        )
    else:
        prior_rec = seen_recorded_digests.get(expected_sha)
        if prior_rec is not None:
            findings.append(
                f"{label}: duplicate recorded receipt digest {expected_sha} already used by {prior_rec}"
            )
        else:
            seen_recorded_digests[expected_sha] = label

    source_artifact_sha = entry.get("sourceArtifactSha256")
    if source_artifact_sha is not None and (
        not isinstance(source_artifact_sha, str)
        or not SHA256_PATTERN.fullmatch(source_artifact_sha)
    ):
        findings.append(
            f"{label}: sourceArtifactSha256 must be a 64-hex lowercase sha256, not {source_artifact_sha!r}"
        )

    rev_ref_name = slot_spec["sourceRevisionRef"]
    expected_tree_rev = tree_map.get(rev_ref_name)
    if expected_tree_rev is None:
        findings.append(
            f"{label}: manifest requires verifiedAgainst.{rev_ref_name} to be a valid 40-hex commit sha"
        )

    entry_rev = entry.get("sourceRevision")
    rev_valid = isinstance(entry_rev, str) and bool(COMMIT_PATTERN.fullmatch(entry_rev))
    if not rev_valid:
        findings.append(f"{label}: sourceRevision must be a 40-hex commit sha, not {entry_rev!r}")
    elif expected_tree_rev is not None and entry_rev != expected_tree_rev:
        findings.append(
            f"{label}: recorded sourceRevision ({entry_rev}) must match "
            f"verifiedAgainst.{rev_ref_name} ({expected_tree_rev})"
        )

    for bool_key, expected_bool in (
        ("cleanCheckout", True),
        ("mockContractOnly", True),
        ("realUserOrHardwareAcceptance", False),
        ("vfGm06Accepted", False),
    ):
        if bool_key in entry and entry[bool_key] is not expected_bool:
            findings.append(f"{label}: recorded {bool_key} must be {str(expected_bool).lower()}")

    rel_path = entry.get("path")
    if (
        cid == "VF-GM-01"
        and evidence_receipt_rel is not None
        and isinstance(rel_path, str)
        and rel_path != evidence_receipt_rel
    ):
        findings.append(
            f"{label}: path ({rel_path!r}) does not match verifiedAgainst.evidenceReceipt ({evidence_receipt_rel!r})"
        )

    receipt_path = _resolve_repo_path(rel_path, root, f"{label}.path", findings)
    if receipt_path is None:
        return

    prior_label = seen_paths.get(receipt_path)
    if prior_label is not None:
        findings.append(f"{label}: receipt path {rel_path!r} duplicates slot {prior_label}")
    else:
        seen_paths[receipt_path] = label

    actual_sha = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    prior_digest_label = seen_actual_digests.get(actual_sha)
    if prior_digest_label is not None:
        findings.append(
            f"{label}: duplicate receipt digest {actual_sha} already used by {prior_digest_label}"
        )
    else:
        seen_actual_digests[actual_sha] = label

    if sha_valid and actual_sha != expected_sha:
        findings.append(
            f"{label}: trackedBlobSha256 mismatch for {rel_path!r} "
            f"(recorded {expected_sha}, actual {actual_sha})"
        )

    receipt = load_json_strictly(receipt_path, f"reconciliationReceipt {label}")

    expected_schema = slot_spec["schemaVersion"]
    if receipt.get("schemaVersion") != expected_schema:
        findings.append(
            f"{label}: receipt schemaVersion ({receipt.get('schemaVersion')!r}) must be {expected_schema!r}"
        )

    prov = receipt.get("provenance")
    if not isinstance(prov, dict):
        findings.append(f"{label}: receipt provenance must be an object")
    else:
        if prov.get("cleanCheckout") is not True:
            findings.append(f"{label}: receipt must be captured from a cleanCheckout")
        receipt_rev = prov.get("sourceRevision")
        receipt_rev_valid = isinstance(receipt_rev, str) and bool(
            COMMIT_PATTERN.fullmatch(receipt_rev)
        )
        if not receipt_rev_valid:
            findings.append(
                f"{label}: receipt provenance.sourceRevision must be a 40-hex commit sha, not {receipt_rev!r}"
            )
        else:
            if rev_valid and receipt_rev != entry_rev:
                findings.append(
                    f"{label}: receipt provenance.sourceRevision ({receipt_rev}) "
                    f"does not match recorded sourceRevision ({entry_rev})"
                )
            if expected_tree_rev is not None and receipt_rev != expected_tree_rev:
                findings.append(
                    f"{label}: receipt provenance.sourceRevision ({receipt_rev}) must match "
                    f"verifiedAgainst.{rev_ref_name} ({expected_tree_rev})"
                )
            if "sourceRevisionAfter" in prov and prov.get("sourceRevisionAfter") != receipt_rev:
                findings.append(
                    f"{label}: receipt provenance.sourceRevisionAfter ({prov.get('sourceRevisionAfter')!r}) "
                    f"does not match sourceRevision ({receipt_rev!r})"
                )
        if "cleanCheckoutBefore" in prov and prov.get("cleanCheckoutBefore") is not True:
            findings.append(f"{label}: receipt provenance.cleanCheckoutBefore must be true")
        if "cleanCheckoutAfter" in prov and prov.get("cleanCheckoutAfter") is not True:
            findings.append(f"{label}: receipt provenance.cleanCheckoutAfter must be true")

        vpath_field = slot_spec["verifierPathField"]
        vsha_field = slot_spec["verifierShaField"]
        expected_vpath = slot_spec["verifierPath"]
        recorded_vpath = prov.get(vpath_field)
        if recorded_vpath != expected_vpath:
            findings.append(
                f"{label}: receipt provenance.{vpath_field} ({recorded_vpath!r}) "
                f"must be {expected_vpath!r}"
            )
        recorded_vsha = prov.get(vsha_field)
        if not isinstance(recorded_vsha, str) or not SHA256_PATTERN.fullmatch(recorded_vsha):
            findings.append(
                f"{label}: receipt provenance.{vsha_field} must be a 64-hex lowercase sha256, "
                f"not {recorded_vsha!r}"
            )
        elif check_git:
            if receipt_rev_valid:
                expected_blob_sha = git_blob_sha256(receipt_rev, expected_vpath, root)
                if expected_blob_sha is None:
                    findings.append(
                        f"{label}: verifier blob {expected_vpath!r} not found at {receipt_rev}"
                    )
                elif recorded_vsha != expected_blob_sha:
                    findings.append(
                        f"{label}: receipt provenance.{vsha_field} mismatch against git blob "
                        f"{receipt_rev}:{expected_vpath} (recorded {recorded_vsha}, expected {expected_blob_sha})"
                    )
        else:
            vfile = _resolve_repo_path(expected_vpath, root, f"{label}.verifierPath", findings)
            if vfile is not None:
                expected_local_sha = hashlib.sha256(vfile.read_bytes()).hexdigest()
                if recorded_vsha != expected_local_sha:
                    findings.append(
                        f"{label}: receipt provenance.{vsha_field} mismatch against "
                        f"{expected_vpath} (recorded {recorded_vsha}, expected {expected_local_sha})"
                    )

    _validate_honesty_boundary(receipt, label, findings)

    if cid == "VF-GM-01":
        if receipt.get("cardId") != "VF-GM-01":
            findings.append(
                f"{label}: receipt cardId ({receipt.get('cardId')!r}) must be 'VF-GM-01'"
            )
        if receipt.get("status") != "PASS":
            findings.append(
                f"{label}: receipt status must be 'PASS', not {receipt.get('status')!r}"
            )
        if "pageErrors" in receipt and receipt.get("pageErrors") != []:
            findings.append(f"{label}: receipt pageErrors must be empty")
    elif cid in ("VF-GM-02", "VF-GM-03", "VF-GM-04", "VF-GM-05"):
        if receipt.get("cardId") != cid:
            findings.append(
                f"{label}: receipt cardId ({receipt.get('cardId')!r}) does not match expected {cid!r}"
            )
        if receipt.get("status") != MOCK_BROWSER_PASS_STATUS:
            findings.append(
                f"{label}: receipt status must be {MOCK_BROWSER_PASS_STATUS!r}, not {receipt.get('status')!r}"
            )
        if receipt.get("pageErrors") != []:
            findings.append(f"{label}: receipt pageErrors must be an empty list")
        if cid in CARDS_WITH_HEALTHZ_GUARD:
            if receipt.get("unexpectedGatewayHealthzRequests") != []:
                findings.append(
                    f"{label}: receipt unexpectedGatewayHealthzRequests must be an empty list"
                )
        elif (
            "unexpectedGatewayHealthzRequests" in receipt
            and receipt.get("unexpectedGatewayHealthzRequests") != []
        ):
            findings.append(f"{label}: receipt unexpectedGatewayHealthzRequests must be empty")
    elif cid == "VF-GM-06":
        hb = receipt.get("honestyBoundary")
        if not isinstance(hb, dict) or hb.get("vfGm06Accepted") is not False:
            findings.append(f"{label}: receipt honestyBoundary.vfGm06Accepted must be false")
        summary = receipt.get("summary")
        if not isinstance(summary, dict):
            findings.append(f"{label}: receipt summary must be an object")
        else:
            for flag in (
                "provenanceComplete",
                "transportLayerPassed",
                "strictPortalCspAllExecutedBrowsersPassed",
                "requestedCoverageComplete",
            ):
                if summary.get(flag) is not True:
                    findings.append(f"{label}: receipt summary.{flag} must be true")
            if summary.get("strictPortalCspBlockingBrowsers") != []:
                findings.append(
                    f"{label}: receipt summary.strictPortalCspBlockingBrowsers must be empty"
                )
            expected_families = slot_spec.get("expectedEngineFamilies")
            if (
                expected_families is not None
                and summary.get("executedEngineFamilies") != expected_families
            ):
                findings.append(
                    f"{label}: receipt summary.executedEngineFamilies "
                    f"({summary.get('executedEngineFamilies')!r}) must match manifest "
                    f"expectedEngineFamilies ({expected_families!r})"
                )
            if "browsers" in entry:
                if (
                    not isinstance(entry["browsers"], list)
                    or summary.get("executedBrowsers") != entry["browsers"]
                ):
                    findings.append(
                        f"{label}: receipt summary.executedBrowsers ({summary.get('executedBrowsers')!r}) "
                        f"does not match recorded browsers ({entry.get('browsers')!r})"
                    )
            if "engineFamilies" in entry:
                if (
                    not isinstance(entry["engineFamilies"], list)
                    or summary.get("executedEngineFamilies") != entry["engineFamilies"]
                ):
                    findings.append(
                        f"{label}: receipt summary.executedEngineFamilies "
                        f"({summary.get('executedEngineFamilies')!r}) does not match recorded "
                        f"engineFamilies ({entry.get('engineFamilies')!r})"
                    )
            exec_families = summary.get("executedEngineFamilies")
            if isinstance(exec_families, list) and "webkit" in exec_families:
                matrix = receipt.get("browserMatrix")
                wk = matrix.get("webkit") if isinstance(matrix, dict) else None
                wk_full = wk.get("strictPortalCspFullMatrix") if isinstance(wk, dict) else None
                wk_tls = (
                    wk.get("tlsNegativeControlWithoutIgnoreHttpsErrors")
                    if isinstance(wk, dict)
                    else None
                )
                if not isinstance(wk_full, dict) or wk_full.get("passed") is not True:
                    findings.append(
                        f"{label}: webkit strictPortalCspFullMatrix.passed must be true"
                    )
                if not isinstance(wk_tls, dict) or wk_tls.get("rejected") is not True:
                    findings.append(
                        f"{label}: webkit tlsNegativeControlWithoutIgnoreHttpsErrors.rejected must be true"
                    )


def audit(
    registry: dict[str, Any],
    manifest: dict[str, Any],
    root: Path,
    *,
    check_git: bool = True,
) -> list[str]:
    findings: list[str] = []

    if registry.get("track") != "VF-GM":
        findings.append(f"track must be 'VF-GM', not {registry.get('track')!r}")
    if registry.get("owner") != "Gemini":
        findings.append(f"owner must be 'Gemini', not {registry.get('owner')!r}")

    denom = registry.get("acceptanceDenominator")
    accepted_stated = registry.get("acceptedCards")
    if type(denom) is not int or denom != len(EXPECTED_CARDS):
        findings.append(
            f"acceptanceDenominator must be integer {len(EXPECTED_CARDS)}, not {denom!r}"
        )
    if type(accepted_stated) is not int or accepted_stated < 0:
        findings.append(f"acceptedCards must be a non-negative integer, not {accepted_stated!r}")

    cards = registry.get("cards")
    if not isinstance(cards, list):
        raise RegistryUnusable("registry.cards must be a list")

    ids = [c.get("id") for c in cards if isinstance(c, dict)]
    if tuple(ids) != EXPECTED_CARDS:
        findings.append(f"cards must be exactly {list(EXPECTED_CARDS)}, got {ids}")

    if check_git and shallow_repository(root):
        findings.append("shallow git clone cannot verify history or merged PR blockers")
        merged_prs: set[int] = set()
    elif check_git:
        merged_prs = merged_pull_requests(root)
    else:
        merged_prs = set()

    counted_accepted = 0
    manifest_cards = manifest["cards"]

    for card in cards:
        if not isinstance(card, dict):
            findings.append("card entry is not an object")
            continue
        cid = card.get("id")
        if cid not in manifest_cards:
            findings.append(f"card {cid!r} missing from manifest")
            continue
        m_entry = manifest_cards[cid]

        if card.get("owner") != "Gemini":
            findings.append(f"{cid}: owner must be 'Gemini', not {card.get('owner')!r}")
        if card.get("reviewer") != "Codex":
            findings.append(f"{cid}: reviewer must be 'Codex', not {card.get('reviewer')!r}")
        if card.get("state") not in VALID_STATES:
            findings.append(f"{cid}: state {card.get('state')!r} is not valid")

        impl = card.get("implemented")
        if impl is not True and impl is not False and impl != "partial":
            findings.append(f"{cid}: implemented must be true, false, or 'partial', not {impl!r}")

        for field in BOOLEAN_FIELDS:
            if type(card.get(field)) is not bool:
                findings.append(f"{cid}: {field} must be a boolean, not {card.get(field)!r}")

        blockers = card.get("blockers")
        if not isinstance(blockers, list) or not all(
            isinstance(b, str) and b.strip() for b in blockers
        ):
            findings.append(f"{cid}: blockers must be a list of non-empty strings")
            blockers = []

        # Rule 2: No open blocker may cite an already-merged PR
        for blocker in blockers:
            for match in PULL_REQUEST.finditer(blocker):
                pr_num = int(match.group(1))
                if pr_num in merged_prs:
                    findings.append(
                        f"{cid}: open blocker {blocker!r} references already-merged PR #{pr_num}"
                    )

        # Rule 3: Forbidden blockers cannot reopen; closed blockers must have holding tree checks
        forbidden = set(m_entry.get("forbiddenBlockers", []))
        for blocker in blockers:
            if blocker in forbidden:
                findings.append(f"{cid}: retired blocker {blocker!r} reopened")

        closed_list = card.get("closedBlockers", [])
        if not isinstance(closed_list, list):
            findings.append(f"{cid}: closedBlockers must be a list")
            closed_list = []
        manifest_closed = m_entry.get("closedBlockers", {})
        for closed_entry in closed_list:
            if not isinstance(closed_entry, dict) or not isinstance(
                closed_entry.get("blocker"), str
            ):
                findings.append(f"{cid}: malformed closedBlockers entry")
                continue
            b_name = closed_entry["blocker"]
            if b_name not in manifest_closed or not manifest_closed[b_name]:
                findings.append(f"{cid}: closed blocker {b_name!r} has no checks in manifest")
                continue
            for chk in manifest_closed[b_name]:
                if not run_check(chk, root):
                    findings.append(f"{cid}: closed blocker {b_name!r} check failed: {chk}")

        # Rule 4: Tree re-derives `implemented`
        implied_impl = m_entry.get("impliesImplemented")
        if implied_impl is not None:
            all_hold = all(run_check(chk, root) for chk in m_entry["checks"])
            if all_hold and not same_claim(impl, implied_impl):
                findings.append(
                    f"{cid}: tree checks hold (implies implemented={implied_impl!r}), "
                    f"but registry states implemented={impl!r}"
                )
            elif not all_hold and impl is True:
                findings.append(
                    f"{cid}: registry states implemented=true but manifest tree checks failed"
                )

        # Rule 5: Operational acceptance guard
        if card.get("operationallyAccepted") is True:
            counted_accepted += 1
            if blockers:
                findings.append(f"{cid}: operationallyAccepted=true while blockers remain open")
            if card.get("state") != "accepted":
                findings.append(f"{cid}: operationallyAccepted=true requires state='accepted'")
            if impl is not True:
                findings.append(f"{cid}: operationallyAccepted=true requires implemented=true")
            for req in ("locallyVerified", "ciVerified", "independentlyReviewed"):
                if card.get(req) is not True:
                    findings.append(f"{cid}: operationallyAccepted=true requires {req}=true")

    if type(accepted_stated) is int and accepted_stated != counted_accepted:
        findings.append(
            f"acceptedCards states {accepted_stated}, but {counted_accepted} cards are operationallyAccepted"
        )

    # Rule 6: verifiedAgainst provenance & evidence receipt binding
    va = registry.get("verifiedAgainst")
    if not isinstance(va, dict):
        findings.append("verifiedAgainst must be an object")
    else:
        tree = va.get("tree")
        tree_valid = isinstance(tree, str) and bool(COMMIT_PATTERN.fullmatch(tree))
        reverify_at = va.get("reverifyAt")
        base_tree = va.get("baseTree")
        tip: str | None = None

        if not tree_valid:
            findings.append(f"verifiedAgainst.tree must be a 40-hex commit sha, not {tree!r}")
        else:
            if check_git:
                if not commit_exists(tree, root):
                    findings.append(
                        f"verifiedAgainst.tree {tree} does not exist in this git repository"
                    )
                if va.get("candidate") is True:
                    if not isinstance(reverify_at, str) or not reverify_at.strip():
                        findings.append(
                            "verifiedAgainst.candidate=true requires non-empty reverifyAt"
                        )
                    else:
                        tip = remote_tip(reverify_at, root)
                        if tip and tree != base_tree and ancestry(tree, tip, root) is True:
                            findings.append(
                                f"candidate tree {tree} already reached origin/{reverify_at} ({tip}); "
                                "re-verify and re-record at the landed tree"
                            )

        follow_up_tree = va.get("verifierFollowUpTree")
        follow_up_valid = False
        if follow_up_tree is not None:
            if not isinstance(follow_up_tree, str) or not COMMIT_PATTERN.fullmatch(follow_up_tree):
                findings.append(
                    f"verifiedAgainst.verifierFollowUpTree must be a 40-hex commit sha, not {follow_up_tree!r}"
                )
            else:
                follow_up_valid = True
                if check_git:
                    if not commit_exists(follow_up_tree, root):
                        findings.append(
                            f"verifiedAgainst.verifierFollowUpTree {follow_up_tree} does not exist in this git repository"
                        )
                    elif (
                        tree_valid
                        and commit_exists(tree, root)
                        and ancestry(tree, follow_up_tree, root) is not True
                    ):
                        findings.append(
                            f"verifiedAgainst.verifierFollowUpTree {follow_up_tree} is not a descendant of "
                            f"verifiedAgainst.tree {tree}"
                        )
                    if (
                        va.get("candidate") is True
                        and isinstance(reverify_at, str)
                        and reverify_at.strip()
                        and tip
                        and follow_up_tree != base_tree
                        and ancestry(follow_up_tree, tip, root) is True
                    ):
                        findings.append(
                            f"candidate follow-up tree {follow_up_tree} already reached origin/{reverify_at} ({tip}); "
                            "re-verify and re-record at the landed tree"
                        )

        receipt_rel = va.get("evidenceReceipt")
        if receipt_rel is not None:
            receipt_path = _resolve_repo_path(receipt_rel, root, "evidenceReceipt", findings)
            if receipt_path is not None:
                receipt = load_json_strictly(receipt_path, "evidenceReceipt")
                if receipt.get("schemaVersion") != EVIDENCE_SCHEMA:
                    findings.append(f"evidenceReceipt.schemaVersion must be {EVIDENCE_SCHEMA!r}")
                if receipt.get("cardId") != "VF-GM-01":
                    findings.append("evidenceReceipt.cardId must be 'VF-GM-01'")
                if receipt.get("status") != "PASS":
                    findings.append(
                        f"evidenceReceipt.status must be 'PASS', not {receipt.get('status')!r}"
                    )
                if receipt.get("mockContractOnly") is not True:
                    findings.append("evidenceReceipt.mockContractOnly must be true")
                if receipt.get("realUserOrHardwareAcceptance") is not False:
                    findings.append("evidenceReceipt.realUserOrHardwareAcceptance must be false")
                prov = receipt.get("provenance")
                if not isinstance(prov, dict):
                    findings.append("evidenceReceipt.provenance must be an object")
                else:
                    if prov.get("sourceRevision") != tree:
                        findings.append(
                            f"evidenceReceipt sourceRevision ({prov.get('sourceRevision')!r}) "
                            f"does not match verifiedAgainst.tree ({tree!r})"
                        )
                    if prov.get("cleanCheckout") is not True:
                        findings.append("evidenceReceipt must be captured from a cleanCheckout")

        reconciliation = va.get("reconciliationReceipts")
        if reconciliation is not None:
            if not isinstance(reconciliation, dict) or not reconciliation:
                findings.append("verifiedAgainst.reconciliationReceipts must be a non-empty object")
            else:
                unknown_cards = sorted(set(reconciliation.keys()) - set(EXPECTED_CARDS))
                if unknown_cards:
                    findings.append(
                        f"verifiedAgainst.reconciliationReceipts contains unknown cards: {', '.join(unknown_cards)}"
                    )
                for card in cards:
                    if (
                        isinstance(card, dict)
                        and card.get("id") in EXPECTED_CARDS
                        and card.get("locallyVerified") is True
                        and card["id"] not in reconciliation
                    ):
                        findings.append(
                            f"{card['id']}: locallyVerified=true but missing from "
                            "verifiedAgainst.reconciliationReceipts"
                        )
                seen_paths: dict[Path, str] = {}
                seen_recorded_digests: dict[str, str] = {}
                seen_actual_digests: dict[str, str] = {}
                tree_map: dict[str, str | None] = {
                    "tree": tree if tree_valid else None,
                    "verifierFollowUpTree": follow_up_tree if follow_up_valid else None,
                }
                for cid in EXPECTED_CARDS:
                    if cid not in reconciliation:
                        continue
                    card_manifest_spec = manifest_cards[cid]["reconciliationReceipts"]
                    for label, entry, slot_spec in _extract_reconciliation_entries(
                        cid, reconciliation[cid], card_manifest_spec, findings
                    ):
                        _validate_reconciliation_receipt_entry(
                            label=label,
                            cid=cid,
                            entry=entry,
                            slot_spec=slot_spec,
                            root=root,
                            tree_map=tree_map,
                            evidence_receipt_rel=(
                                receipt_rel if isinstance(receipt_rel, str) else None
                            ),
                            seen_paths=seen_paths,
                            seen_recorded_digests=seen_recorded_digests,
                            seen_actual_digests=seen_actual_digests,
                            check_git=check_git,
                            findings=findings,
                        )

    return findings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate docs/vf-gm-task-registry.json against the tree"
    )
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--no-git", action="store_true", help="Skip git ancestry/PR checks (unit testing only)"
    )
    args = parser.parse_args()

    try:
        registry = load_json_strictly(args.registry, "the registry")
        cards = registry.get("cards")
        if not isinstance(cards, list):
            raise RegistryUnusable("registry.cards must be a list")
        ids = [c["id"] for c in cards if isinstance(c, dict) and isinstance(c.get("id"), str)]
        manifest = load_manifest(args.manifest, ids)
        findings = audit(registry, manifest, args.root, check_git=not args.no_git)
    except RegistryUnusable as error:
        print(f"UNUSABLE: {error}", file=sys.stderr)
        return 2

    if findings:
        for item in findings:
            print(f"DRIFT: {item}", file=sys.stderr)
        return 1

    print(
        f"PASS: VF-GM registry verified ({len(EXPECTED_CARDS)} cards, acceptedCards={registry['acceptedCards']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
