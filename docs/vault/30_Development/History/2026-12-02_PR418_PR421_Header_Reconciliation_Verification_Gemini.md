---
doc_id: "GEMINI-PR418-PR421-HEADER-RECONCILIATION-20261202"
title: "PR #418 & PR #421 Shared Portal Header Reconciliation Verification Report (Claude Review d0310588)"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Claude, Codex"
updated: "2026-12-02T09:33:00+09:00"
source_of_truth: "Git"
tags: ["header-reconciliation", "pr-418", "pr-421", "d0310588", "390px", "oidc-masking", "gemini"]
---

# PR #418 & PR #421 Shared Portal Header Reconciliation Verification Report

> [!IMPORTANT]
> **Isolation & Honesty Boundary**: This isolated integration rehearsal merges the exact reviewed heads of PR `#418` (`ac9f086dcd4423cab1c4c20d41245f9c8b649913`) and PR `#421` (`3eaa058013344cd60e3345c9110c07f49e374280`) onto a separate branch `agent/gemini/reconcile-header-pr418-pr421`. Both reviewed PR heads remain 100% untouched, no integration merge onto `integration/all-agents-unified` occurred, no deployment occurred, and real-browser verification used mock contract fixtures (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`).

---

## 1. Exact Conflict Reconciled Per Claude Review `d0310588`

Merging PR `#421` (`3eaa0580`) onto PR `#418` (`ac9f086d`) produced a single content conflict in `apps/web/src/shared/ui/Header.tsx` (lines 322–341); `apps/web/src/app/App.tsx` auto-merged cleanly.

### Resolution Applied in `apps/web/src/shared/ui/Header.tsx`
- Preserved all PR `#418` features: `formatUserDisplayName`, `/gateway-healthz` polling with `GatewayState` (`unknown`/`healthy`/`degraded`/`offline`) and `reqSeqRef` sequence fence, and honest `onlineNodesCount = null` / `totalNodesCount = null` defaults.
- Preserved all PR `#421` features: responsive wrapping (`flexWrap: 'wrap'`, `maxWidth: '100%'`, `minWidth: 0`), scrollable nav with synchronous focus centering (`ensureNavButtonInView`), `ProjectSelectorControl.tsx` in `App.tsx`, and bounded ellipsis styling (`maxWidth: '180px'`, `overflow: 'hidden'`, `textOverflow: 'ellipsis'`, `whiteSpace: 'nowrap'`).
- Reconciled the user display pill per Claude review `d0310588`:
  - Computed `const formattedUserName = formatUserDisplayName(currentUser.name)` and used `formattedUserName` for **both** text (`👤 {formattedUserName}`) and `title={formattedUserName}`.
  - Raw OIDC subjects (`oidc:<64-hex>`) render only as `사용자 (<8-hex>…)` in both text and `title` with zero exposure of the raw subject in text, attributes, or header HTML.
  - Long human display names remain intact in `title` while truncating cleanly with ellipsis inside `maxWidth: '180px'`.

### Test & Verifier Updates
- `apps/web/tests/portal-header-responsive-a11y.test.tsx`: Replaced old full-hash `span[title="${longOidcSubject}"]` expectation with `span[title="사용자 (aaaaaaaa…)"]`, asserted raw subject and 64-hex hash are absent from `container.textContent`, `container.innerHTML`, and every element's DOM attributes, and added a dedicated test case for long human display names preserving full `title` + ellipsis while keeping raw OIDC `id` absent from DOM text and attributes.
- `apps/web/tests/portal-refresh-fleet-ui.test.tsx`: Added DOM attribute, `innerHTML`, `title`, and ellipsis assertions to Section 7 (`Honest OIDC user pill formatting`).
- `tools/verify_portal_header_responsive_browser.py`: Added `/gateway-healthz` route stub and real-browser `390x844` DOM verification (`userLabelFormatting390`) asserting formatted label in text & `title`, ellipsis styles, and raw subject absence from text, all element attributes, and `header.outerHTML`.

---

## 2. Verification Evidence

- **TypeScript & Lint & Production Build**:
  - `npx tsc -b`: PASS (0 errors)
  - `npm run lint` (`eslint . --max-warnings 0`): PASS (0 warnings, 0 errors)
  - `npm run build` (`tsc -b && vite build`): PASS (`dist/assets/index-CxW6IrTu.js` built in 5.61s)
- **Vitest (`NODE_OPTIONS="--experimental-vm-modules --no-experimental-webstorage"`)**:
  - `apps/web/tests/portal-header-responsive-a11y.test.tsx`: 4/4 PASS
  - `apps/web/tests/portal-refresh-fleet-ui.test.tsx`: 46/46 PASS
  - `apps/web/tests/node-certificate-validator-csp.test.ts`: 15/15 PASS
  - `apps/web/tests/dashboard-canonical-resources.test.tsx`: 25/25 PASS
  - `apps/web/tests/dashboard-app-join.test.tsx`: 4/4 PASS
- **Backend & Frontend Integrity Gates**:
  - `pytest tests/test_route_coverage.py`: 41/41 PASS
  - `python tools/check_frontend_integrity.py`: PASS (97 files, 0 violations)
- **Real-Browser `390x844` Product-Entry Evidence**:
  - Receipt: `docs/vault/30_Development/Evidence/portal-header/portal-header-pr418-pr421-reconciliation-390px-evidence.json`
  - Status: `PASS_MOCK_CONTRACT_BROWSER_VERIFICATION` (0 console errors, 0 page errors)
  - `userLabelFormatting390`: `spanFound: true`, `spanTitle: "사용자 (aaaaaaaa…)"`, `spanText: "👤 사용자 (aaaaaaaa…)"`, `ellipsisStyle: { maxWidth: "180px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }`, `rawSubjectAbsentFromText: true`, `rawSubjectAbsentFromAttributes: true`, `rawSubjectAbsentFromHeaderHtml: true`
  - `390x844` fit: `headerScrollWidth: 390`, `headerClientWidth: 390`, `docScrollWidth: 390`, `scrollX: 0`, full keyboard Tab/Shift+Tab/Enter reachability PASS
  - Contrast: Dark min `5.77:1`, Light min `4.72:1` (>= 4.5:1)
