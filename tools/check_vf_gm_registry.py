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
- Enforces candidate-tree provenance (`verifiedAgainst.tree` must be a valid 40-hex
  commit in git history; if `candidate: true`, `reverifyAt` must be set and fails once
  the candidate reaches `origin/<reverifyAt>`; if `evidenceReceipt` is declared, it must
  exist, pass, stay mock-scoped, and match `verifiedAgainst.tree` with a clean checkout).

Exit codes:
  0: registry matches tree and invariants
  1: drift or invariant violation detected
  2: registry or manifest is unusable
"""

from __future__ import annotations

import argparse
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
EXPECTED_CARDS = (
    "VF-GM-01",
    "VF-GM-02",
    "VF-GM-03",
    "VF-GM-04",
    "VF-GM-05",
    "VF-GM-06",
)
VALID_STATES = frozenset({"planned", "in_progress", "review", "blocked", "accepted"})
BOOLEAN_FIELDS = (
    "locallyVerified",
    "ciVerified",
    "independentlyReviewed",
    "operationallyAccepted",
)
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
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
        if implied is not True and implied is not False and implied is not None and implied != "partial":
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
            raise RegistryUnusable(f"{name} asserts nothing about ciVerified and lacks whyCiVerified")
        closed = entry.get("closedBlockers", {})
        if not isinstance(closed, dict):
            raise RegistryUnusable(f"{name}.closedBlockers must be an object")
        forbidden = entry.get("forbiddenBlockers", [])
        if not isinstance(forbidden, list) or not all(isinstance(v, str) and v.strip() for v in forbidden):
            raise RegistryUnusable(f"{name}.forbiddenBlockers must be a list of strings")
    return manifest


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
        findings.append(f"acceptanceDenominator must be integer {len(EXPECTED_CARDS)}, not {denom!r}")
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
        if not isinstance(blockers, list) or not all(isinstance(b, str) and b.strip() for b in blockers):
            findings.append(f"{cid}: blockers must be a list of non-empty strings")
            blockers = []

        # Rule 2: No open blocker may cite an already-merged PR
        for blocker in blockers:
            for match in PULL_REQUEST.finditer(blocker):
                pr_num = int(match.group(1))
                if pr_num in merged_prs:
                    findings.append(f"{cid}: open blocker {blocker!r} references already-merged PR #{pr_num}")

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
            if not isinstance(closed_entry, dict) or not isinstance(closed_entry.get("blocker"), str):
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
                findings.append(f"{cid}: registry states implemented=true but manifest tree checks failed")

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
        if not isinstance(tree, str) or not COMMIT_PATTERN.fullmatch(tree):
            findings.append(f"verifiedAgainst.tree must be a 40-hex commit sha, not {tree!r}")
        elif check_git:
            if not commit_exists(tree, root):
                findings.append(f"verifiedAgainst.tree {tree} does not exist in this git repository")
            if va.get("candidate") is True:
                reverify_at = va.get("reverifyAt")
                if not isinstance(reverify_at, str) or not reverify_at.strip():
                    findings.append("verifiedAgainst.candidate=true requires non-empty reverifyAt")
                else:
                    tip = remote_tip(reverify_at, root)
                    base_tree = va.get("baseTree")
                    if tip and tree != base_tree and ancestry(tree, tip, root) is True:
                        findings.append(
                            f"candidate tree {tree} already reached origin/{reverify_at} ({tip}); "
                            "re-verify and re-record at the landed tree"
                        )

        receipt_rel = va.get("evidenceReceipt")
        if receipt_rel is not None:
            if not isinstance(receipt_rel, str) or not receipt_rel.strip():
                findings.append("verifiedAgainst.evidenceReceipt must be a non-empty relative path")
            else:
                receipt_path = (root / receipt_rel).resolve()
                try:
                    receipt_path.relative_to(root.resolve())
                except ValueError:
                    findings.append(f"evidenceReceipt escapes repo root: {receipt_rel!r}")
                    receipt_path = None
                if receipt_path is not None:
                    if not receipt_path.is_file():
                        findings.append(f"evidenceReceipt file missing: {receipt_rel}")
                    else:
                        receipt = load_json_strictly(receipt_path, "evidenceReceipt")
                        if receipt.get("schemaVersion") != EVIDENCE_SCHEMA:
                            findings.append(
                                f"evidenceReceipt.schemaVersion must be {EVIDENCE_SCHEMA!r}"
                            )
                        if receipt.get("cardId") != "VF-GM-01":
                            findings.append("evidenceReceipt.cardId must be 'VF-GM-01'")
                        if receipt.get("status") != "PASS":
                            findings.append(f"evidenceReceipt.status must be 'PASS', not {receipt.get('status')!r}")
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

    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate docs/vf-gm-task-registry.json against the tree")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--no-git", action="store_true", help="Skip git ancestry/PR checks (unit testing only)")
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

    print(f"PASS: VF-GM registry verified ({len(EXPECTED_CARDS)} cards, acceptedCards={registry['acceptedCards']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
