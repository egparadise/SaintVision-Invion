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
    registry["verifiedAgainst"].pop("verifierFollowUpTree", None)
    registry["verifiedAgainst"].pop("reconciliationReceipts", None)
    return registry, manifest


def _write_json_receipt(tmp_path: Path, rel: str, payload: dict) -> str:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _build_synthetic_tree_with_reconciliation_receipts(tmp_path: Path) -> tuple[dict, dict]:
    registry, manifest = _build_synthetic_tree(tmp_path)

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
            "provenance": {"sourceRevision": VALID_SHA, "cleanCheckout": True},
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
            "provenance": {"sourceRevision": FOLLOW_UP_SHA, "cleanCheckout": True},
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
            "provenance": {"sourceRevision": FOLLOW_UP_SHA, "cleanCheckout": True},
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
            "provenance": {"sourceRevision": FOLLOW_UP_SHA, "cleanCheckout": True},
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
            "provenance": {"sourceRevision": VALID_SHA, "cleanCheckout": True},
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
    assert any("VF-GM-06.webkitRehearsal" in f and "executedBrowsers" in f for f in wk_findings)
    assert any(
        "VF-GM-06.webkitRehearsal" in f and "webkit slot receipt must include 'webkit'" in f
        for f in wk_findings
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
        "VF-GM-02" in f and "not in allowed verifiedAgainst trees" in f for f in findings_third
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
        "VF-GM-02" in f and "not in allowed verifiedAgainst trees" in f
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
