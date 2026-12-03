"""Regression and mutation-killing tests for tools/check_vf_gm_registry.py."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from tools import check_vf_gm_registry as checker

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_REGISTRY = REPO_ROOT / "docs/vf-gm-task-registry.json"
LIVE_MANIFEST = REPO_ROOT / "docs/vf-gm-registry-manifest.json"
VALID_SHA = "a" * 40
FOLLOW_UP_SHA = "b" * 40
OTHER_SHA = "c" * 40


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
        "tools/verify_vf_gm_01_desktop_shell_browser.py": "# vf-gm-01 verifier\n",
        "tools/verify_vf_gm_02_resource_explorer_browser.py": "# vf-gm-02 verifier\n",
        "tools/verify_vf_gm_03_file_explorer_browser.py": "# vf-gm-03 verifier\n",
        "tools/verify_vf_gm_04_model_studio_browser.py": "# vf-gm-04 verifier\n",
        "tools/verify_vf_gm_05_terminal_session_browser.py": "# vf-gm-05 verifier\n",
        "tools/verify_vf_gm_06_browser_matrix_https.py": "# vf-gm-06 verifier\n",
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
    registry["verifiedAgainst"].pop("verifierFollowUpTree", None)
    registry["verifiedAgainst"].pop("reconciliationReceipts", None)
    return registry, manifest


def _write_json_receipt(tmp_path: Path, rel: str, payload: dict) -> str:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(tmp_path: Path, rel: str) -> str:
    return hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest()


def _build_synthetic_tree_with_reconciliation_receipts(tmp_path: Path) -> tuple[dict, dict]:
    registry, manifest = _build_synthetic_tree(tmp_path)

    v1 = "tools/verify_vf_gm_01_desktop_shell_browser.py"
    v2 = "tools/verify_vf_gm_02_resource_explorer_browser.py"
    v3 = "tools/verify_vf_gm_03_file_explorer_browser.py"
    v4 = "tools/verify_vf_gm_04_model_studio_browser.py"
    v5 = "tools/verify_vf_gm_05_terminal_session_browser.py"
    v6 = "tools/verify_vf_gm_06_browser_matrix_https.py"

    r1_rel = "docs/vault/30_Development/Evidence/vf-gm-01/r1.json"
    r1_sha = _write_json_receipt(
        tmp_path,
        r1_rel,
        {
            "schemaVersion": checker.EVIDENCE_SCHEMA,
            "cardId": "VF-GM-01",
            "status": "PASS",
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
            "pageErrors": [],
            "provenance": {
                "sourceRevision": VALID_SHA,
                "cleanCheckout": True,
                "toolPath": v1,
                "toolSha256": _file_sha256(tmp_path, v1),
            },
        },
    )

    r2_rel = "docs/vault/30_Development/Evidence/vf-gm-02/r2.json"
    r2_sha = _write_json_receipt(
        tmp_path,
        r2_rel,
        {
            "schemaVersion": "2.0.0",
            "cardId": "VF-GM-02",
            "status": checker.MOCK_BROWSER_PASS_STATUS,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
            "pageErrors": [],
            "unexpectedGatewayHealthzRequests": [],
            "provenance": {
                "sourceRevision": FOLLOW_UP_SHA,
                "cleanCheckout": True,
                "toolPath": v2,
                "toolSha256": _file_sha256(tmp_path, v2),
            },
        },
    )

    r3_rel = "docs/vault/30_Development/Evidence/vf-gm-03/r3.json"
    r3_sha = _write_json_receipt(
        tmp_path,
        r3_rel,
        {
            "schemaVersion": "1.1.0",
            "cardId": "VF-GM-03",
            "status": checker.MOCK_BROWSER_PASS_STATUS,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
            "pageErrors": [],
            "unexpectedGatewayHealthzRequests": [],
            "provenance": {
                "sourceRevision": FOLLOW_UP_SHA,
                "cleanCheckout": True,
                "toolPath": v3,
                "toolSha256": _file_sha256(tmp_path, v3),
            },
        },
    )

    r4_rel = "docs/vault/30_Development/Evidence/vf-gm-04/r4.json"
    r4_sha = _write_json_receipt(
        tmp_path,
        r4_rel,
        {
            "schemaVersion": "1.0.0",
            "cardId": "VF-GM-04",
            "status": checker.MOCK_BROWSER_PASS_STATUS,
            "honestyBoundary": {
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
            },
            "pageErrors": [],
            "unexpectedGatewayHealthzRequests": [],
            "provenance": {
                "sourceRevision": FOLLOW_UP_SHA,
                "cleanCheckout": True,
                "toolPath": v4,
                "toolSha256": _file_sha256(tmp_path, v4),
            },
        },
    )

    r5_rel = "docs/vault/30_Development/Evidence/vf-gm-05/r5.json"
    r5_sha = _write_json_receipt(
        tmp_path,
        r5_rel,
        {
            "schemaVersion": "1.2.0",
            "cardId": "VF-GM-05",
            "status": checker.MOCK_BROWSER_PASS_STATUS,
            "honestyBoundary": {
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
            },
            "pageErrors": [],
            "provenance": {
                "sourceRevision": VALID_SHA,
                "cleanCheckout": True,
                "toolPath": v5,
                "toolSha256": _file_sha256(tmp_path, v5),
            },
        },
    )

    r6_4b_rel = "docs/vault/30_Development/Evidence/vf-gm-06/r6-4browser.json"
    r6_4b_sha = _write_json_receipt(
        tmp_path,
        r6_4b_rel,
        {
            "schemaVersion": checker.VF_GM_06_EVIDENCE_SCHEMA,
            "honestyBoundary": {
                "mockContractOnly": True,
                "disposableLoopbackTls": True,
                "realUserOrHardwareAcceptance": False,
                "vfGm06Accepted": False,
            },
            "provenance": {
                "sourceRevision": VALID_SHA,
                "sourceRevisionAfter": VALID_SHA,
                "cleanCheckoutBefore": True,
                "cleanCheckoutAfter": True,
                "cleanCheckout": True,
                "verifierPath": v6,
                "verifierSha256": _file_sha256(tmp_path, v6),
            },
            "summary": {
                "executedBrowsers": ["chrome:158", "firefox:127"],
                "executedEngineFamilies": ["blink", "gecko"],
                "provenanceComplete": True,
                "transportLayerPassed": True,
                "strictPortalCspAllExecutedBrowsersPassed": True,
                "requestedCoverageComplete": True,
                "strictPortalCspBlockingBrowsers": [],
            },
        },
    )

    r6_wk_rel = "docs/vault/30_Development/Evidence/vf-gm-06/r6-webkit.json"
    r6_wk_sha = _write_json_receipt(
        tmp_path,
        r6_wk_rel,
        {
            "schemaVersion": checker.VF_GM_06_EVIDENCE_SCHEMA,
            "honestyBoundary": {
                "mockContractOnly": True,
                "disposableLoopbackTls": True,
                "realUserOrHardwareAcceptance": False,
                "vfGm06Accepted": False,
            },
            "provenance": {
                "sourceRevision": VALID_SHA,
                "sourceRevisionAfter": VALID_SHA,
                "cleanCheckoutBefore": True,
                "cleanCheckoutAfter": True,
                "cleanCheckout": True,
                "verifierPath": v6,
                "verifierSha256": _file_sha256(tmp_path, v6),
            },
            "browserMatrix": {
                "webkit": {
                    "tlsNegativeControlWithoutIgnoreHttpsErrors": {"rejected": True},
                    "strictPortalCspFullMatrix": {"passed": True},
                }
            },
            "summary": {
                "executedBrowsers": ["webkit:26.5"],
                "executedEngineFamilies": ["webkit"],
                "provenanceComplete": True,
                "transportLayerPassed": True,
                "strictPortalCspAllExecutedBrowsersPassed": True,
                "requestedCoverageComplete": True,
                "strictPortalCspBlockingBrowsers": [],
            },
        },
    )

    registry["verifiedAgainst"]["tree"] = VALID_SHA
    registry["verifiedAgainst"]["verifierFollowUpTree"] = FOLLOW_UP_SHA
    registry["verifiedAgainst"]["evidenceReceipt"] = r1_rel
    registry["verifiedAgainst"]["reconciliationReceipts"] = {
        "VF-GM-01": {
            "path": r1_rel,
            "trackedBlobSha256": r1_sha,
            "sourceRevision": VALID_SHA,
            "cleanCheckout": True,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
        },
        "VF-GM-02": {
            "path": r2_rel,
            "trackedBlobSha256": r2_sha,
            "sourceRevision": FOLLOW_UP_SHA,
            "cleanCheckout": True,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
        },
        "VF-GM-03": {
            "path": r3_rel,
            "trackedBlobSha256": r3_sha,
            "sourceRevision": FOLLOW_UP_SHA,
            "cleanCheckout": True,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
        },
        "VF-GM-04": {
            "path": r4_rel,
            "trackedBlobSha256": r4_sha,
            "sourceRevision": FOLLOW_UP_SHA,
            "cleanCheckout": True,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
        },
        "VF-GM-05": {
            "path": r5_rel,
            "trackedBlobSha256": r5_sha,
            "sourceRevision": VALID_SHA,
            "cleanCheckout": True,
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
        },
        "VF-GM-06": {
            "loopbackFourBrowser": {
                "path": r6_4b_rel,
                "trackedBlobSha256": r6_4b_sha,
                "sourceRevision": VALID_SHA,
                "cleanCheckout": True,
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "vfGm06Accepted": False,
                "browsers": ["chrome:158", "firefox:127"],
                "engineFamilies": ["blink", "gecko"],
            },
            "webkitRehearsal": {
                "path": r6_wk_rel,
                "trackedBlobSha256": r6_wk_sha,
                "sourceRevision": VALID_SHA,
                "cleanCheckout": True,
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "vfGm06Accepted": False,
                "browsers": ["webkit:26.5"],
                "engineFamilies": ["webkit"],
            },
            "mechanicallyCheckedByRegistryTool": True,
            "scope": "synthetic",
        },
    }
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


def test_reconciliation_receipts_two_source_trees_pass(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    assert checker.audit(registry, manifest, tmp_path, check_git=False) == []


def test_incorrect_vf_gm_02_digest_fails_on_live_and_synthetic_registries(tmp_path: Path) -> None:
    live_reg = checker.load_json_strictly(LIVE_REGISTRY, "live registry")
    live_ids = [c["id"] for c in live_reg["cards"]]
    live_manifest = checker.load_manifest(LIVE_MANIFEST, live_ids)
    tampered_live = copy.deepcopy(live_reg)
    tampered_live["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["trackedBlobSha256"] = (
        "0" * 64
    )
    live_findings = checker.audit(tampered_live, live_manifest, REPO_ROOT, check_git=True)
    assert any("VF-GM-02" in f and "trackedBlobSha256 mismatch" in f for f in live_findings)

    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    registry["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["trackedBlobSha256"] = (
        "f" * 64
    )
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("VF-GM-02" in f and "trackedBlobSha256 mismatch" in f for f in findings)


@pytest.mark.parametrize(
    ("card_id", "subkey", "expected_label"),
    [
        ("VF-GM-01", None, "VF-GM-01"),
        ("VF-GM-02", None, "VF-GM-02"),
        ("VF-GM-03", None, "VF-GM-03"),
        ("VF-GM-04", None, "VF-GM-04"),
        ("VF-GM-05", None, "VF-GM-05"),
        ("VF-GM-06", "loopbackFourBrowser", "VF-GM-06.loopbackFourBrowser"),
        ("VF-GM-06", "webkitRehearsal", "VF-GM-06.webkitRehearsal"),
    ],
)
def test_tampered_receipt_bytes_fail_for_every_registered_slot(
    tmp_path: Path,
    card_id: str,
    subkey: str | None,
    expected_label: str,
) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    rr = registry["verifiedAgainst"]["reconciliationReceipts"]
    entry = rr[card_id] if subkey is None else rr[card_id][subkey]
    receipt_path = tmp_path / entry["path"]
    receipt_path.write_bytes(receipt_path.read_bytes() + b"\n")
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any(expected_label in f and "trackedBlobSha256 mismatch" in f for f in findings)


def test_cross_card_and_vf_gm_06_slot_swaps_fail(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    rr = registry["verifiedAgainst"]["reconciliationReceipts"]

    swapped_card = copy.deepcopy(registry)
    swapped_card["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"] = copy.deepcopy(
        rr["VF-GM-03"]
    )
    findings = checker.audit(swapped_card, manifest, tmp_path, check_git=False)
    assert any("VF-GM-02" in f and "does not match expected 'VF-GM-02'" in f for f in findings)

    swapped_webkit = copy.deepcopy(registry)
    wk_slot = swapped_webkit["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"][
        "webkitRehearsal"
    ]
    four_slot = rr["VF-GM-06"]["loopbackFourBrowser"]
    wk_slot["path"] = four_slot["path"]
    wk_slot["trackedBlobSha256"] = four_slot["trackedBlobSha256"]
    wk_findings = checker.audit(swapped_webkit, manifest, tmp_path, check_git=False)
    assert any("VF-GM-06.webkitRehearsal" in f and "duplicates slot" in f for f in wk_findings)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "duplicate receipt digest" in f for f in wk_findings
    )
    assert any("VF-GM-06.webkitRehearsal" in f and "executedBrowsers" in f for f in wk_findings)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "expectedEngineFamilies" in f for f in wk_findings
    )


def test_disallowed_or_mismatched_source_revision_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)

    # 1. Third unapproved commit SHA even when digest and entry match receipt
    unapproved = copy.deepcopy(registry)
    r2_rel = unapproved["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["path"]
    r2_doc = json.loads((tmp_path / r2_rel).read_text(encoding="utf-8"))
    r2_doc["provenance"]["sourceRevision"] = OTHER_SHA
    new_sha = _write_json_receipt(tmp_path, r2_rel, r2_doc)
    unapproved["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"][
        "trackedBlobSha256"
    ] = new_sha
    unapproved["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"][
        "sourceRevision"
    ] = OTHER_SHA
    findings_third = checker.audit(unapproved, manifest, tmp_path, check_git=False)
    assert any(
        "VF-GM-02" in f and "must match verifiedAgainst.verifierFollowUpTree" in f
        for f in findings_third
    )

    # 2. Entry revision disagrees with receipt provenance revision
    registry2, manifest2 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    registry2["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["sourceRevision"] = VALID_SHA
    findings_mismatch = checker.audit(registry2, manifest2, tmp_path, check_git=False)
    assert any(
        "VF-GM-02" in f and "does not match recorded sourceRevision" in f for f in findings_mismatch
    )

    # 3. Removing verifierFollowUpTree rejects follow-up revisions on VF-GM-02..04
    registry3, manifest3 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    registry3["verifiedAgainst"].pop("verifierFollowUpTree")
    findings_no_followup = checker.audit(registry3, manifest3, tmp_path, check_git=False)
    assert any(
        "VF-GM-02" in f and "manifest requires verifiedAgainst.verifierFollowUpTree" in f
        for f in findings_no_followup
    )


def test_reconciliation_honesty_healthz_and_webkit_guards_fail(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    rr = registry["verifiedAgainst"]["reconciliationReceipts"]

    # Mutate VF-GM-04 nested honestyBoundary
    r4_doc = json.loads((tmp_path / rr["VF-GM-04"]["path"]).read_text(encoding="utf-8"))
    r4_doc["honestyBoundary"]["realUserOrHardwareAcceptance"] = True
    rr["VF-GM-04"]["trackedBlobSha256"] = _write_json_receipt(
        tmp_path, rr["VF-GM-04"]["path"], r4_doc
    )

    # Mutate VF-GM-02 unexpectedGatewayHealthzRequests
    r2_doc = json.loads((tmp_path / rr["VF-GM-02"]["path"]).read_text(encoding="utf-8"))
    r2_doc["unexpectedGatewayHealthzRequests"] = [
        {"method": "GET", "pathCategory": "exact", "hasQuery": True}
    ]
    rr["VF-GM-02"]["trackedBlobSha256"] = _write_json_receipt(
        tmp_path, rr["VF-GM-02"]["path"], r2_doc
    )

    # Mutate VF-GM-06 webkit TLS negative control and vfGm06Accepted
    wk_entry = rr["VF-GM-06"]["webkitRehearsal"]
    wk_doc = json.loads((tmp_path / wk_entry["path"]).read_text(encoding="utf-8"))
    wk_doc["honestyBoundary"]["vfGm06Accepted"] = True
    wk_doc["browserMatrix"]["webkit"]["tlsNegativeControlWithoutIgnoreHttpsErrors"][
        "rejected"
    ] = False
    wk_entry["trackedBlobSha256"] = _write_json_receipt(tmp_path, wk_entry["path"], wk_doc)

    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any(
        "VF-GM-04" in f and "realUserOrHardwareAcceptance must be false" in f for f in findings
    )
    assert any("VF-GM-02" in f and "unexpectedGatewayHealthzRequests" in f for f in findings)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "vfGm06Accepted must be false" in f for f in findings
    )
    assert any(
        "VF-GM-06.webkitRehearsal" in f
        and "tlsNegativeControlWithoutIgnoreHttpsErrors.rejected" in f
        for f in findings
    )


def test_missing_card_non_object_slot_and_mechanically_checked_false_cannot_bypass(
    tmp_path: Path,
) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)

    missing_card = copy.deepcopy(registry)
    del missing_card["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]
    assert any(
        "VF-GM-02" in f and "missing from verifiedAgainst.reconciliationReceipts" in f
        for f in checker.audit(missing_card, manifest, tmp_path, check_git=False)
    )

    bad_nested = copy.deepcopy(registry)
    bad_nested["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"]["webkitRehearsal"] = None
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "must be an object" in f
        for f in checker.audit(bad_nested, manifest, tmp_path, check_git=False)
    )

    # Setting mechanicallyCheckedByRegistryTool=False (legacy af113ea8 flag) never skips validation
    flag_false = copy.deepcopy(registry)
    flag_false["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"][
        "mechanicallyCheckedByRegistryTool"
    ] = False
    assert checker.audit(flag_false, manifest, tmp_path, check_git=False) == []
    flag_false["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["trackedBlobSha256"] = (
        "1" * 64
    )
    assert any(
        "VF-GM-02" in f and "trackedBlobSha256 mismatch" in f
        for f in checker.audit(flag_false, manifest, tmp_path, check_git=False)
    )


def test_git_follow_up_tree_must_be_descendant_of_primary_tree() -> None:
    live_reg = checker.load_json_strictly(LIVE_REGISTRY, "live registry")
    live_ids = [c["id"] for c in live_reg["cards"]]
    live_manifest = checker.load_manifest(LIVE_MANIFEST, live_ids)
    inverted = copy.deepcopy(live_reg)
    inverted["verifiedAgainst"]["tree"], inverted["verifiedAgainst"]["verifierFollowUpTree"] = (
        live_reg["verifiedAgainst"]["verifierFollowUpTree"],
        live_reg["verifiedAgainst"]["tree"],
    )
    findings = checker.audit(inverted, live_manifest, REPO_ROOT, check_git=True)
    assert any("is not a descendant of verifiedAgainst.tree" in f for f in findings)


def test_reconciliation_receipt_duplicate_json_key_is_unusable(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    r2_entry = registry["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]
    bad_bytes = b'{"cardId": "VF-GM-02", "cardId": "VF-GM-02"}\n'
    (tmp_path / r2_entry["path"]).write_bytes(bad_bytes)
    r2_entry["trackedBlobSha256"] = hashlib.sha256(bad_bytes).hexdigest()
    with pytest.raises(checker.RegistryUnusable, match="duplicate JSON key"):
        checker.audit(registry, manifest, tmp_path, check_git=False)


def test_manifest_missing_reconciliation_spec_is_unusable(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    bad_manifest = copy.deepcopy(manifest)
    del bad_manifest["cards"]["VF-GM-02"]["reconciliationReceipts"]
    manifest_path = tmp_path / "bad-manifest.json"
    manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
    with pytest.raises(checker.RegistryUnusable, match="VF-GM-02.reconciliationReceipts"):
        checker.load_manifest(manifest_path, [c["id"] for c in registry["cards"]])


def test_reviewer_substitution_wrong_tree_between_the_two_legitimate_trees_fails(
    tmp_path: Path,
) -> None:
    # Substituting a primary-tree (VALID_SHA) receipt into VF-GM-02 (pinned to verifierFollowUpTree) fails
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    r2_entry = registry["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]
    r2_doc = json.loads((tmp_path / r2_entry["path"]).read_text(encoding="utf-8"))
    r2_doc["provenance"]["sourceRevision"] = VALID_SHA
    r2_entry["trackedBlobSha256"] = _write_json_receipt(tmp_path, r2_entry["path"], r2_doc)
    r2_entry["sourceRevision"] = VALID_SHA
    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any(
        "VF-GM-02" in f and "must match verifiedAgainst.verifierFollowUpTree" in f for f in findings
    )

    # Substituting a follow-up-tree (FOLLOW_UP_SHA) receipt into VF-GM-05 (pinned to tree) fails
    registry2, manifest2 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    r5_entry = registry2["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-05"]
    r5_doc = json.loads((tmp_path / r5_entry["path"]).read_text(encoding="utf-8"))
    r5_doc["provenance"]["sourceRevision"] = FOLLOW_UP_SHA
    r5_entry["trackedBlobSha256"] = _write_json_receipt(tmp_path, r5_entry["path"], r5_doc)
    r5_entry["sourceRevision"] = FOLLOW_UP_SHA
    findings2 = checker.audit(registry2, manifest2, tmp_path, check_git=False)
    assert any("VF-GM-05" in f and "must match verifiedAgainst.tree" in f for f in findings2)


def test_missing_or_extra_vf_gm_06_slots_and_wrong_mode_fail(tmp_path: Path) -> None:
    # 1. Missing webkitRehearsal slot (only loopbackFourBrowser present)
    reg_no_wk, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    del reg_no_wk["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"]["webkitRehearsal"]
    findings_no_wk = checker.audit(reg_no_wk, manifest, tmp_path, check_git=False)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "missing required receipt slot" in f
        for f in findings_no_wk
    )

    # 2. Missing loopbackFourBrowser slot (only webkitRehearsal present)
    reg_no_4b, manifest2 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    del reg_no_4b["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"]["loopbackFourBrowser"]
    findings_no_4b = checker.audit(reg_no_4b, manifest2, tmp_path, check_git=False)
    assert any(
        "VF-GM-06.loopbackFourBrowser" in f and "missing required receipt slot" in f
        for f in findings_no_4b
    )

    # 3. Extra unpinned slot on VF-GM-06
    reg_extra, manifest3 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    reg_extra["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"]["extraBrowser"] = (
        copy.deepcopy(
            reg_extra["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"]["webkitRehearsal"]
        )
    )
    findings_extra = checker.audit(reg_extra, manifest3, tmp_path, check_git=False)
    assert any(
        "VF-GM-06.extraBrowser" in f and "unexpected extra receipt slot" in f
        for f in findings_extra
    )

    # 4. Unexpected nested slot on direct card VF-GM-02
    reg_nested_direct, manifest4 = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    reg_nested_direct["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]["extraSlot"] = {}
    findings_nested = checker.audit(reg_nested_direct, manifest4, tmp_path, check_git=False)
    assert any(
        "VF-GM-02" in f and "manifest requires a direct receipt entry" in f for f in findings_nested
    )


def test_duplicate_receipt_digest_across_distinct_filenames_fails(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    rr = registry["verifiedAgainst"]["reconciliationReceipts"]
    four_entry = rr["VF-GM-06"]["loopbackFourBrowser"]
    dup_rel = "docs/vault/30_Development/Evidence/vf-gm-06/distinct-copy-of-4browser.json"
    dup_bytes = (tmp_path / four_entry["path"]).read_bytes()
    (tmp_path / dup_rel).write_bytes(dup_bytes)

    wk_entry = rr["VF-GM-06"]["webkitRehearsal"]
    wk_entry["path"] = dup_rel
    wk_entry["trackedBlobSha256"] = hashlib.sha256(dup_bytes).hexdigest()
    # Even if registry omits browsers/engineFamilies, duplicate digest and manifest expectedEngineFamilies catch it
    wk_entry.pop("browsers", None)
    wk_entry.pop("engineFamilies", None)

    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "duplicate receipt digest" in f for f in findings
    )
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "duplicate recorded receipt digest" in f
        for f in findings
    )
    assert any("VF-GM-06.webkitRehearsal" in f and "expectedEngineFamilies" in f for f in findings)


@pytest.mark.parametrize(
    ("slot_name", "wrong_families"),
    [
        ("loopbackFourBrowser", ["webkit"]),
        ("webkitRehearsal", ["blink", "gecko"]),
    ],
)
def test_both_vf_gm_06_slots_independently_enforce_schema_verifier_revision_and_engines(
    tmp_path: Path,
    slot_name: str,
    wrong_families: list[str],
) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    slot = registry["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-06"][slot_name]
    doc = json.loads((tmp_path / slot["path"]).read_text(encoding="utf-8"))
    doc["schemaVersion"] = "vf-gm-06-legacy-v1"
    doc["provenance"]["sourceRevision"] = FOLLOW_UP_SHA
    doc["provenance"]["sourceRevisionAfter"] = FOLLOW_UP_SHA
    doc["provenance"]["verifierPath"] = "tools/wrong_verifier.py"
    doc["provenance"]["verifierSha256"] = "0" * 64
    doc["summary"]["executedEngineFamilies"] = wrong_families
    doc["summary"]["transportLayerPassed"] = False
    slot["trackedBlobSha256"] = _write_json_receipt(tmp_path, slot["path"], doc)
    slot["sourceRevision"] = FOLLOW_UP_SHA
    slot.pop("engineFamilies", None)

    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    label = f"VF-GM-06.{slot_name}"
    assert any(label in f and "schemaVersion" in f for f in findings)
    assert any(label in f and "must match verifiedAgainst.tree" in f for f in findings)
    assert any(label in f and "provenance.verifierPath" in f for f in findings)
    assert any(label in f and "provenance.verifierSha256 mismatch" in f for f in findings)
    assert any(label in f and "expectedEngineFamilies" in f for f in findings)
    assert any(label in f and "transportLayerPassed" in f for f in findings)


def test_schema_version_and_verifier_path_or_sha_tampering_fail(tmp_path: Path) -> None:
    registry, manifest = _build_synthetic_tree_with_reconciliation_receipts(tmp_path)
    r2_entry = registry["verifiedAgainst"]["reconciliationReceipts"]["VF-GM-02"]
    r2_doc = json.loads((tmp_path / r2_entry["path"]).read_text(encoding="utf-8"))
    r2_doc["schemaVersion"] = "1.0.0"
    r2_doc["provenance"]["toolPath"] = "tools/verify_vf_gm_03_file_explorer_browser.py"
    r2_doc["provenance"]["toolSha256"] = "9" * 64
    r2_entry["trackedBlobSha256"] = _write_json_receipt(tmp_path, r2_entry["path"], r2_doc)

    findings = checker.audit(registry, manifest, tmp_path, check_git=False)
    assert any("VF-GM-02" in f and "schemaVersion" in f and "'2.0.0'" in f for f in findings)
    assert any("VF-GM-02" in f and "provenance.toolPath" in f for f in findings)
    assert any("VF-GM-02" in f and "provenance.toolSha256 mismatch" in f for f in findings)


def test_git_tool_sha256_checked_against_verifier_blob_at_source_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_reg = checker.load_json_strictly(LIVE_REGISTRY, "live registry")
    live_ids = [c["id"] for c in live_reg["cards"]]
    live_manifest = checker.load_manifest(LIVE_MANIFEST, live_ids)

    # Real git check passes when toolSha256 matches the exact blob at sourceRevision (4308cc50 / 72304968)
    assert checker.audit(live_reg, live_manifest, REPO_ROOT, check_git=True) == []

    # Simulate stale 72304968 verifier blob returned for VF-GM-02 at 4308cc50
    stale_v2_sha = checker.git_blob_sha256(
        "72304968c29fa3f563646a35e87fcd38c8f6fd8d",
        "tools/verify_vf_gm_02_resource_explorer_browser.py",
        REPO_ROOT,
    )
    assert stale_v2_sha is not None
    real_v2_sha = checker.git_blob_sha256(
        "4308cc5072381f324b58e46af5989e109636df28",
        "tools/verify_vf_gm_02_resource_explorer_browser.py",
        REPO_ROOT,
    )
    assert stale_v2_sha != real_v2_sha

    orig_git_blob_sha256 = checker.git_blob_sha256

    def _stale_v2_lookup(rev: str, rel_path: str, root: Path) -> str | None:
        if rel_path == "tools/verify_vf_gm_02_resource_explorer_browser.py":
            return stale_v2_sha
        return orig_git_blob_sha256(rev, rel_path, root)

    monkeypatch.setattr(checker, "git_blob_sha256", _stale_v2_lookup)
    findings = checker.audit(live_reg, live_manifest, REPO_ROOT, check_git=True)
    assert any(
        "VF-GM-02" in f and "provenance.toolSha256 mismatch against git blob" in f for f in findings
    )


def test_historical_v1_0_0_registry_without_reconciliation_receipts_still_passes(
    tmp_path: Path,
) -> None:
    registry, manifest = _build_synthetic_tree(tmp_path)
    receipt_rel = "docs/vault/30_Development/Evidence/vf-gm-01/legacy-v1.json"
    _write_json_receipt(
        tmp_path,
        receipt_rel,
        {
            "schemaVersion": checker.EVIDENCE_SCHEMA,
            "cardId": "VF-GM-01",
            "status": "PASS",
            "mockContractOnly": True,
            "realUserOrHardwareAcceptance": False,
            "provenance": {
                "sourceRevision": VALID_SHA,
                "cleanCheckout": True,
            },
        },
    )
    registry["version"] = "1.0.0"
    for card in registry["cards"]:
        if card["id"] != "VF-GM-01":
            card["state"] = "planned"
            card["locallyVerified"] = False
    registry["verifiedAgainst"]["evidenceReceipt"] = receipt_rel
    assert checker.audit(registry, manifest, tmp_path, check_git=False) == []
