---
doc_id: "GEMINI-PUBLIC-LOGIN-ZOOM-REFLOW-FIX-20261202"
title: "Scoped Public Login Zoom, Reflow, Landmark, Error-Alert, and Focus-Ring Fix on 3e1e44ba"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Codex, Claude"
updated: "2026-12-02T15:24:00+09:00"
timezone: "Asia/Seoul"
source_of_truth: "Git"
task_ids: ["S11-FE"]
tags: ["accessibility", "zoom-reflow", "keyboard", "public-login", "3e1e44ba", "gemini"]
---

# Scoped Public Login Zoom, Reflow, Landmark, Error-Alert, and Focus-Ring Fix on `3e1e44ba`

> [!IMPORTANT]
> **Isolation & Honesty Boundaries**:
> - Isolated follow-up branch `agent/gemini/login-zoom-reflow-3e1e44ba` based directly on latest reviewed frontend integration candidate `3e1e44baf3ceaecdc1bf7f193cd25aaf8420449b` (no shared merge, no live connection change, no deployment).
> - Product code change is strictly scoped to a single file (`apps/web/src/features/auth/Login.tsx`); `apps/web/src/shared/ui/Button.tsx`, `apps/web/src/index.css`, `apps/web/src/app/App.tsx`, `apps/web/src/features/auth/session.ts`, `deploy/`, `.github/`, and backend/contract files are **unchanged**.
> - Real-browser verification ran against the actual built frontend production bundle over a disposable loopback server under strict deployment CSP (`script-src 'self'; style-src 'self'; ...`). Real operator-device manual accessibility acceptance (`ACC-MANUAL-ZOOM-REFLOW`) remains open and unattested.

---

## 1. Base Confirmation (`3e1e44ba`) & Exact Patch (`2d23f9ae`)

Confirmed pre-fix blobs on `3e1e44baf3ceaecdc1bf7f193cd25aaf8420449b`:
- `apps/web/src/features/auth/Login.tsx`: `bd64d5e03b30ec62722b901d920e956c52d9e6f7` (identical to unified `bdac371d` and live `127.0.0.1:3100` observed in `97d2cbbe`)
- `apps/web/src/shared/ui/Button.tsx`: `02136312e991d49a48c9936ea488a2f4158f7032` (preserved unchanged in `2d23f9ae`)
- `apps/web/src/index.css`: `0d022ed97f335faea03c496c8f663b212b9de983` (preserved unchanged in `2d23f9ae`)

Commit A (`2d23f9ae44703297c24ec5e40df63dcd8a1c760e`) changes exactly three files:

1. **`apps/web/src/features/auth/Login.tsx`** (blob `7bed8b1844a74479078cd9e1001ed410edadd633`, `+73 / -7` lines):
   - **`LOGIN-REFLOW-D1` (Focus-ring overlap)**: Uses flex column layout (`display: 'flex'`, `flexDirection: 'column'`, `alignItems: 'flex-start'`, `gap: '12px'`), giving `8px` clear separation above the `4px` `:focus-visible` outline (`focusRingOverlaps: []` across all viewports/zooms).
   - **`LOGIN-REFLOW-D2` (Flush-edge focus-ring clipping)**: Adds `scrollMarginBlock: '16px'` and `onFocus={ensureButtonFocusRingInView}` (`8px` vertical viewport margin guard) on `<Button type="button">`, keeping the full `:focus-visible` outline unclipped even when scrolled flush to the bottom or top edge at `320x256`.
   - **`LOGIN-REFLOW-D3` (Excessive fixed vertical whitespace at 400% zoom)**: Replaces `margin: '80px auto', padding: 32` with `width: '100%'`, `maxWidth: '480px'`, `margin: 'clamp(16px, 8vh, 80px) auto'`, `padding: 'clamp(16px, 5vw, 32px)'`.
   - **`LOGIN-REFLOW-D4` (`320px` + `200%` text resize overflow / long alert strings)**: Sets `fontSize: 'clamp(1.375rem, 6vw, 2rem)'`, `lineHeight: 1.25`, `maxWidth: '100%'`, and `overflowWrap: 'anywhere'` across `<section>`, `<h1>`, `<p>`, and `<p role="alert">`, plus `maxWidth: '100%'` on `<Button>`.
   - **`LOGIN-REFLOW-D5` (Missing `<main>` landmark & unstyled error alert)**: Wraps `<section>` in `<main aria-label="SaintVision 로그인">` (`mainLandmarkCount === 1`) and styles `[data-testid="login-error-alert"]` with existing WCAG AA ACC-09 design tokens (`--color-risk-l3-bg`, `--color-risk-l3-text`, `--color-risk-l3-border`, `--radius-md`).
   - **Normal login behavior preserved**: `beginLogin()`, `completeLogin()`, `completeStepUp()`, `authConfig()`, `initialError`, `isLoading`, and error recovery are untouched.
2. **`apps/web/tests/login-zoom-reflow-a11y.test.tsx`** (5 Vitest unit regressions covering D1–D5, `ensureButtonFocusRingInView`, ACC-09 token styling, and normal login initiation/error recovery).
3. **`tools/verify_public_login_zoom_reflow_browser.py`** (SHA-256 `ced09c66f6136c4d8473afb2d9e390c32798f1b3d8a357add3f13674d7ee36d0`): Multi-engine product-entry verifier driving Playwright Chromium (Blink), Mozilla Firefox (Gecko via native W3C WebDriver BiDi), and Playwright WebKit (when installed; fail-closed `not_installed` when absent) against the built frontend bundle under strict deployment CSP.

---

## 2. Verification Evidence (`2d23f9ae44703297c24ec5e40df63dcd8a1c760e`)

### 2.1 Static, Contract, Build, Unit, and Integrity Gates

| Gate | Command | Exit | Result |
|---|---|---:|---|
| ESLint | `cd apps/web && npm run lint` | `0` | `0` errors, `0` warnings |
| API Contracts & Standalone Validators | `cd apps/web && npm run contracts:check` | `0` | `41` API types + `1` standalone validator PASS |
| TypeScript & Production Bundle | `cd apps/web && npx tsc -b && npm run build` | `0` | `0` TS errors, `122` modules (`distSha256`: `359ccd437489a66281c2c71671d684718ee29f8c8bb75795b8b68203baf92df7`) |
| Focused A11y / ACC-09 / Header / Login Vitest | `NODE_OPTIONS=--no-experimental-webstorage npx vitest run tests/login-zoom-reflow-a11y.test.tsx tests/auth-login-callback-routing.test.tsx tests/auth-app-oidc-integration.test.tsx tests/acc09-contrast-tokens.test.tsx tests/acc-interactive-navigation.test.tsx tests/portal-header-responsive-a11y.test.tsx` | `0` | `6` files / `73` passed (`var(--color-border-subtle)` `458/31` ratchet intact) |
| Full Auth Vitest Suite | `NODE_OPTIONS=--no-experimental-webstorage npx vitest run tests/auth-oidc-contract.test.ts tests/auth-pkce.test.ts tests/auth-session.test.ts tests/auth-step-up-contract.test.ts tests/auth-step-up-ui.test.tsx` | `0` | `5` files / `125` passed |
| Fixture Problem-Code Integrity | `NODE_OPTIONS=--no-experimental-webstorage npx vitest run tests/fixture-problem-codes-integrity.test.ts` | `0` | `1` passed |
| Python Route / Integrity / Bindings | `pytest -p no:typeguard tests/test_route_coverage.py -q`, `python tools/check_frontend_integrity.py`, `python tools/check_contract_bindings.py` | `0` | `41` passed, `102` files / `0` violations, `57` fixtures / `21` types / `14` replay guards PASS |

### 2.2 Clean-Checkout Multi-Engine Real-Browser Receipt (`2d23f9ae`)

- **Receipt**: `docs/vault/30_Development/Evidence/public-login-zoom-reflow/public-login-zoom-reflow-2d23f9ae-clean-evidence.json` (SHA-256 `0117824650f77feddcfd4aced6e2ef7a2008cc03c2930078c36537fcf34ad463`).
- **Provenance**: `sourceRevision = 2d23f9ae44703297c24ec5e40df63dcd8a1c760e`, `cleanCheckout = true`, `cleanCheckoutAfter = true`, `dirtyPaths = []`, `verifierSha256 = ced09c66...`, `distSha256 = 359ccd43...`.
- **Executed Engines**:
  - **Mozilla Firefox (`Firefox/127.0`, Gecko / native W3C WebDriver BiDi)**: `9/9` scenarios PASS, `normalLoginInitiation = true`, `0` CSP/console/page errors.
  - **Playwright Chromium (`151.0.7922.34`, Blink)**: `9/9` scenarios PASS, `normalLoginInitiation = true`, `0` CSP/console/page errors.
- **Unavailable Engine**:
  - **Playwright WebKit**: `status = "not_installed"` (no Playwright WebKit binary present in default host cache). Negative control `--browsers webkit --require-all-requested` exited `1` fail-closed.
- **Key Measured Before (`97d2cbbe`) vs After (`2d23f9ae`) Results**:
  - `focusRingOverlaps`: `4px` on every viewport → **`0px`** across all `9/9` scenarios in both Firefox and Chromium.
  - `flush_bottom_focus_320x256`: `ringClippedBottom = true` (`btnB = 256`, `ringBottom = 260`) → **`ringInViewport = true`** (`btnB = 247.97` Firefox / `239.97` Chromium, `hit9 = 9/9`).
  - `zoom400_wcag_320x256` / `zoom400_320x200`: `h1Y = 112..208` → **`h1Y = 36.47..63.97`** (`320x256`) and **`32..59.5`** (`320x200`), unclipped on initial load.
  - `zoom400_text200_320x256`: `hOverflow = 49px` → **`0px`** in both Firefox and Chromium.
  - `error_alert_320x256`: `mainLandmarkCount = 0`, unstyled `<p>` → **`mainLandmarkCount = 1`**, ACC-09 token-styled `[data-testid="login-error-alert"]` with **`11.28:1`** text contrast (`>= 4.5:1`) in both Firefox and Chromium.
  - `normalLoginInitiation`: clicking `"조직 계정으로 로그인"` redirected to `/realms/saintvision/protocol/openid-connect/auth` with `client_id=sv-portal`, `response_type=code`, `code_challenge_method=S256`, `code_challenge`, `state`, and `nonce` in both Firefox and Chromium.
- **End-to-End VF-GM-06 Regression Check**: `python tools/verify_vf_gm_06_browser_matrix_https.py --browsers chromium` (against the built bundle) exited `0` (`strictPortalCspAllExecutedBrowsersPassed = true`, `provenanceComplete = true`, `transportLayerPassed = true`).

---

## 3. Handoff & Remaining Items

- **Integration Owner Review**: Review Commit A (`2d23f9ae`) and Commit B on `agent/gemini/login-zoom-reflow-3e1e44ba` (stacked on `3e1e44ba`); no shared merge or deployment performed.
- **WebKit Engine Run**: Run `python tools/verify_public_login_zoom_reflow_browser.py --browsers chromium,webkit --require-all-requested` (after `npm run build` in `apps/web`) in an Ubuntu/hosted environment where Playwright WebKit is installed (not available in this host's default cache).
- **Operator Acceptance**: Real user-device manual accessibility acceptance (`ACC-MANUAL-ZOOM-REFLOW`) and live deployment remain separate external gates.
