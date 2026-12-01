"""Regression and mutation-killing tests for tools/check_vf_gm_registry.py."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tools import check_vf_gm_registry as checker

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_REGISTRY = REPO_ROOT / "docs/vf-gm-task-registry.json"
LIVE_MANIFEST = REPO_ROOT / "docs/vf-gm-registry-manifest.json"
VALID_SHA = "a" * 40


def _build_synthetic_tree(tmp_path: Path) -> tuple[dict, dict]:
    files = {
        "apps/web/src/app/App.tsx": "const pendingModeFocusRef = useRef(null);",
        "apps/web/src/features/desktop/DesktopShell.tsx": 'role="application" data-testid="desktop-taskbar" data-testid="desktop-shortcuts-grid" focusedShortcutZIndex <ResourceExplorer <InvFileExplorer <ModelStudioView <TerminalSessionView',
        "apps/web/src/features/desktop/DesktopWindow.tsx": "export const DesktopWindowComponent = () => null;",
        "apps/web/src/features/desktop/desktopLayout.ts": "export function fitDesktopWindowToViewport() {}",
        "apps/web/src/features/desktop/ResourceExplorer.tsx": "export const ResourceExplorer = () => null;",
        "apps/web/src/features/desktop/InvFileExplorer.tsx": "export const InvFileExplorer = () => null;",
        "apps/web/src/features/desktop/ModelStudioView.tsx": "export const ModelStudioView = () => null;",
        "apps/web/src/features/desktop/TerminalSessionView.tsx": "export const TerminalSessionView = () => null;",
        "apps/web/tests/desktop-shell-a11y.test.tsx": "test",
        "apps/web/tests/vf-gm-01-desktop-shell-responsive-a11y.test.tsx": "test",
        "apps/web/tests/resource-explorer-dom.test.tsx": "test",
        "apps/web/tests/inv-file-explorer-dom.test.tsx": "test",
        "apps/web/tests/model-studio-dom.test.tsx": "test",
        "apps/web/tests/terminal-session-dom.test.tsx": "test",
        "apps/web/tests/browser-matrix-acceptance.test.tsx": "test",
        "tools/verify_vf_gm_01_desktop_shell_browser.py": "test",
        "deploy/intranet/portal/Dockerfile": "FROM nginx",
        "deploy/intranet/portal/nginx.conf": "server {}",
        "deploy/intranet/portal/portal-up.sh": "#!/bin/sh",
        "deploy/intranet/portal/portal-down.sh": "#!/bin/sh",
        "docs/vf-gm-task-registry.json": "{}",
        "docs/vf-gm-registry-manifest.json": "{}",
        "tools/check_vf_gm_registry.py": "# checker",
    }
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    registry = json.loads(LIVE_REGISTRY.read_text(encoding="utf-8"))
    manifest = json.loads(LIVE_MANIFEST.read_text(encoding="utf-8"))
    registry["verifiedAgainst"]["tree"] = VALID_SHA
    registry["verifiedAgainst"].pop("evidenceReceipt", None)
    return registry, manifest


def test_live_repo_vf_gm_registry_passes() -> None:
    registry = checker.load_json_strictly(LIVE_REGISTRY, "live registry")
    ids = [c["id"] for c in registry["cards"]]
    manifest = checker.load_manifest(LIVE_MANIFEST, ids)
    assert checker.audit(registry, manifest, REPO_ROOT, check_git=True) == []


def test_synthetic_matching_tree_has_zero_findings(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    assert checker.audit(registry, manifest, tmp_path, check_git=False) == []


def test_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    bad = tmp_path / "dup.json"
    bad.write_text('{"acceptedCards": 0, "acceptedCards": 6}', encoding="utf-8")
    with pytest.raises(checker.RegistryUnusable, match="duplicate JSON key"):
        checker.load_json_strictly(bad, "dup")


def test_forged_accepted_cards_count_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    registry["acceptedCards"] = 1
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("acceptedCards states 1" in f for f in findings)


def test_boolean_in_integer_count_field_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    registry["acceptedCards"] = False
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("acceptedCards must be a non-negative integer" in f for f in findings)


def test_operationally_accepted_with_open_blockers_or_missing_review_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    registry["cards"][0]["operationallyAccepted"] = True
    registry["acceptedCards"] = 1
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("while blockers remain open" in f for f in findings)
    assert any("requires state='accepted'" in f for f in findings)
    assert any("requires independentlyReviewed=true" in f for f in findings)


def test_reverted_implemented_flag_fails_against_manifest(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    registry["cards"][0]["implemented"] = "partial"
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("implies implemented=True" in f for f in findings)


def test_reopened_forbidden_blocker_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    registry["cards"][1]["blockers"].append("no-machine-registry")
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("retired blocker 'no-machine-registry' reopened" in f for f in findings)


def test_missing_card_in_manifest_is_unusable(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    bad_manifest = copy.deepcopy(manifest)
    del bad_manifest["cards"]["VF-GM-06"]
    manifest_path = tmp_path / "bad-manifest.json"
    manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(checker.RegistryUnusable, match="does not cover VF-GM-06"):
        checker.load_manifest(manifest_path, [c["id"] for c in registry["cards"]])


def test_evidence_receipt_revision_mismatch_and_dirty_checkout_fail(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    receipt_rel = "docs/vault/30_Development/Evidence/vf-gm-01/receipt.json"
    receipt_path = tmp_path / receipt_rel
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(
        json.dumps(
            {
                "schemaVersion": checker.EVIDENCE_SCHEMA,
                "cardId": "VF-GM-01",
                "status": "PASS",
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "provenance": {
                    "sourceRevision": "b" * 40,
                    "cleanCheckout": False,
                },
            }
        ),
        encoding="utf-8",
    )
    registry["verifiedAgainst"]["evidenceReceipt"] = receipt_rel
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("does not match verifiedAgainst.tree" in f for f in findings)
    assert any("cleanCheckout" in f for f in findings)


def test_evidence_receipt_claiming_real_hardware_acceptance_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    receipt_rel = "docs/vault/30_Development/Evidence/vf-gm-01/receipt.json"
    receipt_path = tmp_path / receipt_rel
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(
        json.dumps(
            {
                "schemaVersion": checker.EVIDENCE_SCHEMA,
                "cardId": "VF-GM-01",
                "status": "PASS",
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": True,
                "provenance": {
                    "sourceRevision": VALID_SHA,
                    "cleanCheckout": True,
                },
            }
        ),
        encoding="utf-8",
    )
    registry["verifiedAgainst"]["evidenceReceipt"] = receipt_rel
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("realUserOrHardwareAcceptance must be false" in f for f in findings)
