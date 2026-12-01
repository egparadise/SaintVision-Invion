---
doc_id: "HISTORY-VF-GM-01-REGISTRY-EVIDENCE-20261201"
title: "VF-GM Six-Card Machine Registry and VF-GM-01 Responsive & Accessibility Evidence (Gemini)"
version: "1.0.0"
status: "review"
author: "Gemini"
updated: "2026-12-01T15:10:00+09:00"
source_of_truth: "Git"
tags: ["saintvision", "vf-gm", "vf-gm-01", "desktop-shell", "accessibility", "responsive", "registry"]
---

# VF-GM Six-Card Machine Registry and VF-GM-01 Responsive & Accessibility Evidence

## 1. Assignment & Provenance

- **Task**: `task_d7902bffb659` (`VF-GM-01` routed by Codex full-board routing report `db50377549443d5749dec5ad14247966fcb9dbfb`).
- **Owner / Reviewer**: Gemini (owner) / Codex (independent reviewer).
- **Unified Base Revision**: `origin/integration/all-agents-unified` @ `bdac371d22a32fa208052e2ce7f17a02dee5577f`.
- **Candidate Branch**: `agent/gemini/vf-gm-01-desktop-shell-registry`.
- **Implementation Revision (Commit A)**: `0e15a9f3b0c63948852bf6de3d9c155689decedd`.
- **Evidence Receipt**: `docs/vault/30_Development/Evidence/vf-gm-01/vf-gm-01-responsive-a11y-evidence.json` (captured on clean checkout `0e15a9f3b0c63948852bf6de3d9c155689decedd`, `cleanCheckout: true`, `toolSha256: 8b27c02a642a8ad0e69771d3beed7ebfd83ba00628ead99a582c79557794ff6a`).
- **Scope Boundary**: `mockContractOnly: true`, `realUserOrHardwareAcceptance: false`, `acceptedCards: 0`. No card is promoted to `done` or `accepted`, and the original 48-task registry (`docs/task-registry.json`) is unchanged.

## 2. Six-Card VF-GM Machine Registry

Added the missing machine registry for the six `VF-GM` cards from `ROADMAP-VIRTUAL-COMPUTER-001@1.0.0`, paired with a separate re-derivation manifest and mechanical checker following the `VF-CL` fail-closed pattern:

- Registry: `docs/vf-gm-task-registry.json` (`acceptanceDenominator: 6`, `acceptedCards: 0`)
- Separate re-derivation manifest: `docs/vf-gm-registry-manifest.json` (`vf-gm-registry-manifest:1`)
- Mechanical validator: `tools/check_vf_gm_registry.py`
- Mutation-killing regression suite: `tests/core/test_check_vf_gm_registry.py` (11 passed)

| Card | Title | Dependency | Pass Evidence | State | `implemented` | `locallyVerified` | `ciVerified` | `independentlyReviewed` | `operationallyAccepted` |
|---|---|---|---|---|---|---|---|---|---|
| `VF-GM-01` | Web Desktop Shell and navigation | API mock contract | responsive/accessibility tests | `review` | `true` | `true` | `false` | `false` | `false` |
| `VF-GM-02` | My Computer / Resource Explorer | resource API | logical total + physical topology verification | `planned` | `true` | `false` | `false` | `false` | `false` |
| `VF-GM-03` | File Explorer and `inv://` UX | `VF-CL-01` | upload/version/error/partial failure E2E | `planned` | `true` | `false` | `false` | `false` | `false` |
| `VF-GM-04` | Model Studio and shard/replica state | `VF-CL-03` | import/repair/run journey E2E | `planned` | `true` | `false` | `false` | `false` | `false` |
| `VF-GM-05` | Terminal/IDE/PowerShell/Bash session UX | PTY API | reconnect/expiry/permission E2E | `planned` | `true` | `false` | `false` | `false` | `false` |
| `VF-GM-06` | External HTTPS, browser matrix, rollback | `W0~W4` | real-browser acceptance report | `planned` | `true` | `false` | `false` | `false` | `false` |

## 3. VF-GM-01 Implementation Changes (Commit A `0e15a9f3`)

1. **Responsive Window & Shell Containment**:
   - Added `fitDesktopWindowToViewport` in `apps/web/src/features/desktop/desktopLayout.ts` (preserving `restoreDesktopLayout` backward compatibility) and wired a live `resize` listener in `apps/web/src/features/desktop/DesktopShell.tsx` so active windows never clip horizontally or vertically across narrow/tablet/desktop viewports.
   - Added responsive overflow containment (`maxWidth: 'calc(100vw - 16px)'` + `overflowX: 'auto'` on dock `[data-testid="desktop-taskbar"]`; `overflowX: 'auto'` on `<header>`; `maxWidth`/`maxHeight`/`overflowY: 'auto'` on Start Menu and Notification drawer) inside existing style objects, preserving every Card 230 ACC-09 AST contrast ratchet (`50/8/22/14/22/14/15`, 0 violations).
2. **Keyboard & Screen-Reader Semantics**:
   - Completed WAI-ARIA `role="button"` keyboard activation for all 8 desktop shortcuts by supporting both `Enter` and `Space` (with `preventDefault()` on Space).
   - Added explicit `aria-label="테마 전환"` and `aria-pressed={currentTheme === 'dark'}` on the theme toggle button.
3. **Mock-Contract Verification Harness & Tests**:
   - Added `apps/web/tests/vf-gm-01-desktop-shell-responsive-a11y.test.tsx` (10 tests).
   - Added isolated mock-contract browser harness `apps/web/tests/browser/vf-gm-01-desktop.html` + `apps/web/tests/browser/vf-gm-01-desktop.tsx` and headless Chromium verifier `tools/verify_vf_gm_01_desktop_shell_browser.py`.

## 4. Measured Verification Results (KST 2026-12-01)

- `cd apps/web && npm run lint`: **exit 0** (0 errors, 0 warnings).
- `cd apps/web && npm run contracts:check`: **exit 0** (41 API response TypeScript types match JSON Schemas).
- `cd apps/web && npm run build` (`tsc -b && vite build`): **exit 0** (297 modules transformed).
- Focused Vitest (8 files): **126 passed, 0 failed, exit 0** (`vf-gm-01-desktop-shell-responsive-a11y` 10, `desktop-shell-a11y` 14, `desktop-layout` 16, `virtual-desktop` 8, `acc09-contrast-tokens` 46, `acc-interactive-navigation` 6, `accessibility-status-and-guards` 16, `browser-matrix-acceptance` 10).
- Real Headless Chromium (`chromium 158.0.8127.37`, `python tools/verify_vf_gm_01_desktop_shell_browser.py` on clean `0e15a9f3`): **exit 0, STATUS=PASS**:
  - **5/5 responsive breakpoints PASS**: `1440x900`, `1280x800`, `1024x768`, `768x1024` (window clamped to `736px`), `390x844` (window clamped to `358px`, dock clamped to `374px`) — header, dock, normal & maximized window, Start Menu, and Notification drawer strictly inside viewport bounds.
  - **9/9 real browser keyboard & ARIA checks PASS**: landmarks, theme toggle, Start Menu Arrow/End/Tab trap + Escape focus return, overlay mutual exclusion, Notification focus trap + Escape focus return, Space shortcut activation + focus transfer to `#window-title-win_approvals`, `Alt+Tab` window cycling.
  - **10/10 computed WCAG 2.2 AA contrast probes PASS** (`window.getComputedStyle`): dark theme `8.11:1`–`14.05:1`, light theme `5.49:1`–`16.30:1`.
  - **2/2 persistence & navigation checks PASS**: `localStorage` open window persisted across `page.reload()`, Classic Portal round trip.
  - **0 page errors, 0 console errors**.
- `python tools/check_vf_gm_registry.py`: **exit 0** (`PASS: VF-GM registry verified (6 cards, acceptedCards=0)`).
- `python -m pytest -p no:typeguard tests/core/test_check_vf_gm_registry.py tests/test_route_coverage.py`: **52 passed, exit 0**.
- `PYTHONUTF8=1 python tools/check_frontend_integrity.py`: **exit 0** (94 files, 0 violations).
- `python tools/check_contract_bindings.py`, `python tools/check_docs.py`, `python tools/check_ontology.py`, `python tools/check_doc_single_source.py --ratchet`, `git diff --check`: **all exit 0**.

## 5. Outstanding Manual & Downstream Checks

1. Manual keyboard-only walkthrough and screen-reader announcement verification (NVDA/VoiceOver) on an operator user device (`AC-11 manualAcceptanceMissingCount`).
2. Authenticated live-API browser E2E with real OIDC session and live `/v1` backend (`VF-GM-06` / `VF-02`).
3. Independent Codex review of this candidate PR, hosted CI completion, and post-landing re-verification on `integration/all-agents-unified` (at which point `verifiedAgainst.candidate` is cleared and re-recorded at the landed SHA).
