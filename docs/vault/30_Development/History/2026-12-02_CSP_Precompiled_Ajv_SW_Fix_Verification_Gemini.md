---
doc_id: "GEMINI-CSP-PRECOMPILED-AJV-SW-FIX-20261202"
title: "Strict Deployment CSP Boot Failure Fix (Precompiled Standalone Ajv + Service Worker Asset Alignment) Verification Report"
version: "1.0.1"
status: "review"
author: "Gemini"
reviewer: "Codex"
updated: "2026-12-02T09:01:00+09:00"
source_of_truth: "Git"
tags: ["vf-gm-06", "csp", "ajv-standalone", "service-worker", "browser-matrix", "https", "wss", "gemini"]
---

# Strict Deployment CSP Boot Failure Fix Verification Report

> [!IMPORTANT]
> **Honesty Boundary**: Local multi-browser checks used disposable loopback TLS 1.3 certificates and disposable contract fixture services (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`, **`vfGm06Accepted: false`**). None of the six reviewed frontend PR heads (`#419`–`#424`) were modified, no live deployment occurred, and operational acceptance remains pending.

---

## 1. Root Cause Fixed Without Weakening Deployment CSP

In `c8a5d6ad`, testing the production bundle under `deploy/intranet/portal/security-headers.conf` (`script-src 'self'; style-src 'self'; ...`) produced an immediate boot white-screen (`#root` empty) across Chrome, Edge, Playwright Chromium, and Firefox because `apps/web/src/shared/api/nodeCertificateObservation.ts` called `ajv.compile(...)` (`new Function()`) at module top level without `try/catch`.

### Changes Landed on Review Branch `agent/gemini/csp-precompiled-ajv-sw-fix`
1. **Build-Time Precompiled Standalone Validators (`ajv/dist/standalone`)**:
   - Added `apps/web/scripts/compile-schema-validators.mjs` (`--write` / `--check`), wired into `npm run contracts:generate`, `npm run contracts:check`, `npm run validators:generate`, and `npm run validators:check` in `apps/web/package.json`.
   - Generated `apps/web/src/contracts/core-schema-validators.generated.js` and `apps/web/src/contracts/core-schema-validators.generated.d.ts` directly from `contracts/v1alpha1/core.schema.json` (`$defs.ProjectNodeCertificateObservationResponse` and `$defs.TerminalBrowserOutput`) with zero `eval()`, zero `new Function()`, and zero CommonJS `require()`.
   - Updated `apps/web/src/shared/api/nodeCertificateObservation.ts` to import `validateProjectNodeCertificateObservationResponse` directly instead of compiling schemas at runtime (also shrinking the built main JS chunk from ~1,395 kB to 1,065 kB, with 0 `new Function(` and 0 `eval(` matches across all `dist/assets/*.js` files).
2. **Service Worker & Public Asset Alignment**:
   - Added `apps/web/public/favicon.svg` (matching `<link rel="icon" href="/favicon.svg">` in `apps/web/index.html`).
   - Updated `apps/web/public/manifest.json` and `apps/web/public/sw.js` to replace nonexistent `/vite.svg` with `/favicon.svg`.
   - Updated `apps/web/public/sw.js` (`saintvision-portal-static-v2`) to precache only `['/manifest.json', '/favicon.svg']`, bypass navigation requests (`/` and `/index.html` always hit network for rollback freshness), and never cache `Cache-Control: no-store` responses (`/v1/*`, `/auth-config.js`, `/callback`, `/healthz`, `/readyz`).
3. **Preserved Strict Deployment CSP**:
   - `deploy/intranet/portal/security-headers.conf` was kept **100% unchanged** (`script-src 'self'; style-src 'self'; ...`, no `'unsafe-eval'`, no `'unsafe-inline'`).
4. **Regression Tests & Upgraded Verifier**:
   - Added `apps/web/tests/csp-static-validators-and-sw.test.ts` (5 unit tests).
   - Updated `tools/verify_vf_gm_06_browser_matrix_https.py` to exercise the full authenticated functional UI, computed CSS styles, Service Worker cache inventory, and CSP violation telemetry directly under `deploy/intranet/portal/security-headers.conf`.

---

## 2. Measured Four-Browser Strict-CSP Local HTTPS/WSS Results

### 2.1 Standalone Review Branch (`bdac371d` + CSP Fix) — ALL 4/4 EXECUTED BROWSERS PASSED
- Evidence receipt: `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-strict-csp-standalone-evidence.json`
- Transport parity: HTTP `/healthz` `200`, HTTP->HTTPS `301`, `TLSv1.3` (`TLS_AES_256_GCM_SHA384`), unknown-CA fail-closed rejected, `/sw.js`, `/manifest.json`, `/favicon.svg` all `200 OK`, `/assets/*` `public, immutable`, `/index.html` & `/auth-config.js` & `/callback` `no-store`, `/nonexistent-bundle.js` `404`.

| Browser / Engine | Version | Boot White-Screen | `script-src` CSP Violations | `style-src` CSP Violations | HTTP 4xx/5xx | Visible UI & Computed Style Verification | Service Worker & Storage | Overall |
|---|---|---|---|---|---|---|---|---|
| **Google Chrome** (Blink) | `158.0.8127.37` | `false` | `0` | `0` | `0` | Login `h1` `416x48`, btn `rgb(29, 78, 216)`, S11 rollback, S12 `REL-2026-PRELANDING-01`, Desktop dialog `920x600` (`rgb(17, 24, 39)`), `18.59:1` contrast, real `wss://` `inv-terminal-v1`, mobile `390/390` | SW active (`saintvision-portal-static-v2`), 0 forbidden cached paths, `localStorage=0`, `sessionStorage=0` | **PASS** |
| **Microsoft Edge** (Blink) | `158.0.4370.45` | `false` | `0` | `0` | `0` | Same visible functional UI & computed styles, real `wss://`, mobile `390/390` | SW active, 0 forbidden cached paths, storage `0/0` | **PASS** |
| **Playwright Chromium** (Blink) | `151.0.7922.34` | `false` | `0` | `0` | `0` | Same visible functional UI & computed styles, real `wss://`, mobile `390/390` | SW active, 0 forbidden cached paths, storage `0/0` | **PASS** |
| **Mozilla Firefox** (Gecko, BiDi) | `Firefox/127.0` | `false` | `0` | `0` | `0` | Login `416x36`, S11 rollback, S12 manifests, Desktop dialog `920x600` (`18.59:1`), real `wss://`, mobile `390/390`, 0 log errors | Storage `0/0`, 0 server 404s | **PASS** |
| **WebKit / Safari** | **NOT INSTALLED** | N/A | N/A | N/A | N/A | Unavailable on Windows host | N/A | **UNEXECUTED** |

### 2.2 Style Behavior Verified Under `style-src 'self'`
- Across all four executed browsers, **`styleCspViolations == 0`** while full visual styling rendered cleanly (Login button `rgb(29, 78, 216)`, Desktop floating windows positioned at `920x600` on desktop and `358x600` on `390x844` mobile, body contrast `18.59:1`).
- React applies `style={{...}}` via the DOM CSSOM property API (`element.style.*`), which does not violate CSP Level 3 `style-src 'self'`, and Vite bundles CSS into external same-origin `/assets/index-*.css`.

### 2.3 Combined 6-PR Disposable Preview (`bdac371d` + PRs `#419`–`#424` + CSP Fix)
- Evidence receipt: `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-strict-csp-combined-6pr-evidence.json`
- Across all 4 browsers: **`whiteScreened: false`**, **`pageErrors: 0`**, **`styleCspViolations: 0`**, **`httpErrors4xx5xx: 0`**, S11/S12 header pointer interception resolved (`false`, via PR `#421`), `VF-GM-03` storage API hit (`1`), real `wss://` `inv-terminal-v1` verified, and mobile `390x844` zero overflow.
- **Residual Policy Site Identified (Untouched PR `#424`)**: In the combined build, untouched PR `#424` (`4286807a`) still calls `ajv.compile(...)` inside `try/catch` in `apps/web/src/shared/api/terminalTicket.ts`, emitting **1 caught `script-src` `eval` violation** per browser before falling back to its structural validator. Because `validateTerminalBrowserOutput` is already precompiled in `apps/web/src/contracts/core-schema-validators.generated.js` on this review branch, swapping `terminalTicket.ts` to import it after landing will eliminate that final residual `script-src` violation with zero runtime eval.

---

## 3. Local Regression Gates Run

- `npm run contracts:check`: PASS (41 API response TS types + 2 standalone schema validators with zero runtime eval)
- `npx tsc -b`: PASS (0 errors)
- `npm run lint` (`eslint . --max-warnings 0`): PASS (0 warnings, 0 errors)
- `npm run build`: PASS (`dist/assets/index-CS1zTcNq.js` 1,065.12 kB; 0 `new Function(`, 0 `eval(` across all `dist/assets/*.js`)
- `vitest run` (`csp-static-validators-and-sw.test.ts`, `node-certificate-observation-contract.test.ts`, `app-node-certificate-freshness.test.tsx` with `--no-experimental-webstorage` on local Node 25): 30/30 PASS (including `sw.js` `install` + `fetch` `Cache-Control: no-store` behavior regressions)
- Vite dev server real Chrome verification (`node node_modules/vite/bin/vite.js` -> `/studio`): PASS (`root_len=751`, 0 page errors, 0 console errors), fixing `desktop-browser` `test_studio_browser.py` ESM namespace interop (`import * as __ajvFormatsNs` / `__ajvUcs2LengthNs`)
- Fail-closed zero-browser matrix verification (`python tools/verify_vf_gm_06_browser_matrix_https.py --dist-dir apps/web/dist --browsers webkit`): exit 1 (`executedBrowserCount: 0`, `strictPortalCspAllExecutedBrowsersPassed: false`, `requestedCoverageComplete: false`, `requestedUnavailableBrowsers: ["webkit"]`)
- `pytest tests/test_route_coverage.py`: 41/41 PASS
- `python tools/check_frontend_integrity.py`: PASS (94 files, 0 violations)
- `python tools/check_contract_bindings.py`: PASS

---

## 4. Residual Policy, Browser & Container Gaps Still Outstanding

1. **Residual Policy Site on Unmerged PR `#424`**: `apps/web/src/shared/api/terminalTicket.ts` (`4286807a`) still invokes `ajv.compile(...)` inside `try/catch`; follow-up swap to the already-precompiled `validateTerminalBrowserOutput` is required after merge to reach 0 `script-src` violations on the combined tree.
2. **Browser Engine Gaps**: WebKit/Safari is unavailable on this Windows host; hosted CI (`.github/workflows/desktop-browser.yml`) currently executes Chromium only (no Edge/Firefox/WebKit matrix job).
3. **Real Nginx Container Gap Locally**: Local Docker daemon is stopped on this Windows host, so `tests/integration/test_web_container.py` against the real `deploy/intranet/portal/Dockerfile` Nginx image remains for hosted Linux CI / container-enabled hosts.
4. **Landed / Operator-Only Criteria Still Pending**: Merging PRs `#419`–`#424` and this CSP fix onto `integration/all-agents-unified`, Codex independent review, `W0`–`W5` 5-node live fleet readiness, internal Root CA `portal.sv.lan` / `cp.sv.lan:443` / `idp.sv.lan` deployment, signed CI tarball container rollback on Node 2, and live user-device AC-11/AC-12 acceptance.
