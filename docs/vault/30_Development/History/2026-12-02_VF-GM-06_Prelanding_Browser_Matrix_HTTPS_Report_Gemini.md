---
doc_id: "VF-GM06-PRELANDING-BROWSER-MATRIX-20261202"
title: "VF-GM-06 Pre-Landing Multi-Browser Matrix & Local HTTPS/WSS Verification Report (Gemini)"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Codex"
updated: "2026-12-02T08:25:00+09:00"
source_of_truth: "Git"
tags: ["vf-gm-06", "pre-landing", "browser-matrix", "https", "wss", "csp", "rollback", "gemini"]
---

# VF-GM-06 Pre-Landing Multi-Browser Matrix & Local HTTPS/WSS Verification Report

> [!IMPORTANT]
> **Honesty Boundary**: This report covers the **reusable pre-landing portion** of `VF-GM-06` executed against a disposable local combination of `integration/all-agents-unified` (`bdac371d22a32fa208052e2ce7f17a02dee5577f`) plus the six reviewed frontend PR heads (`#419`–`#424`) using disposable loopback TLS 1.2/1.3 certificates and disposable contract fixture services (`mockContractOnly: true`, `realUserOrHardwareAcceptance: false`, **`vfGm06Accepted: false`**). None of the six reviewed PR heads were modified, no live deployment occurred, and `VF-GM-06` remains **NOT operationally accepted**.

---

## 1. Audited Acceptance Criteria & Existing Runner Baseline

### 1.1 Canonical `VF-GM-06` & `S12-FE` Scope Audited
- `VF-GM-06` (PR `#419` `387a3599` VF-GM task registry, `57.81퍼센트 이후 단일 가상 컴퓨터 보강 로드맵.md`): External HTTPS, browser matrix, rollback, and real-browser acceptance report (`dependsOn: VF-GM-01..VF-GM-05`, `roadmapDependency: W0~W4`).
- `S12-FE` (`2026-09-28_S12-FE_내부망HTTPS_웹배포_운영인수_시나리오_매트릭스_Gemini.md`): TLS 1.2/1.3 negotiation, HTTP->HTTPS 301 redirect, HSTS/security headers, cache isolation (`/assets/*` immutable, `/auth-config.js` & `/callback` `no-store`), `IntranetDeploymentView` (`내부망 배포 (S12)`) & `ReleaseCandidateView` (`배포 후보 (S11)`) product-entry rendering, and operator/live-host boundaries.

### 1.2 Existing Runners & Coverage Gaps Identified Prior to This Run
| Existing Runner | Transport | Browsers Run | Observed Gap |
|---|---|---|---|
| `.github/workflows/desktop-browser.yml` | HTTP Vite (`test_desktop_browser.py`, `test_approval_browser.py`, `test_studio_browser.py`) + HTTPS Nginx container (`test_web_container.py`) | Chromium only (`playwright install chromium`) | No Edge, Firefox, or WebKit matrix; `test_web_container.py` only opens unauthenticated `/studio` login screen over `apps/web/security-headers.conf` (no CSP) |
| `tools/verify_vf_gm_01..05_*.py` (PRs `#419`, `#420`, `#422`, `#423`, `#424`) | Plain HTTP Vite preview + Playwright route stubs | Single Chromium executable (`chrome.exe`) only | Never exercised Edge or Gecko (Firefox), never exercised single-origin TLS HTTPS + real `wss://`, never opened S11 `ReleaseCandidateView` or S12 `IntranetDeploymentView` |
| `apps/web/tests/browser-matrix-acceptance.test.tsx` | happy-dom unit test | None (DOM emulation) | Not real browser engines, not TLS/Nginx/WSS |
| `apps/web/package.json` & `docs/vault/` | N/A | N/A | No formal `browserslist` declaration or single canonical supported-browser version matrix table |

---

## 2. Reusable Pre-Landing Verifier & Combined Bundle Under Test

- **Reusable Verifier Added**: `tools/verify_vf_gm_06_browser_matrix_https.py` (supports `--dist-dir`, `--output`, `--browsers`, and dual header profiles: `deploy/intranet/portal/security-headers.conf` strict CSP probe + `apps/web/security-headers.conf` baseline matrix).
- **Evidence Receipt**: `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-prelanding-browser-matrix-evidence.json`
- **Combined Local Frontend Build Verified (`npx tsc -b && npm run build`, exit 0, 0 errors)**:
  - Base: `integration/all-agents-unified` @ `bdac371d22a32fa208052e2ce7f17a02dee5577f`
  - PR `#419` (`VF-GM-01`): `387a359995e86176ffaf7e4fdc2b90914906b414` (untouched)
  - PR `#420` (`VF-GM-02`): `b289c365c2e230d7fc88be56ad0b7a45abb40561` (untouched)
  - PR `#421` (Portal Header): `3eaa058013344cd60e3345c9110c07f49e374280` (untouched)
  - PR `#422` (`VF-GM-03`): `30569cab1dde6aeaab4eec7e8679de580a8d85d9` (untouched)
  - PR `#423` (`VF-GM-04`): `e60d3d7e8cf47966882f35fd43554242b2e9286e` (untouched)
  - PR `#424` (`VF-GM-05`): `4286807aeac730655ee204cb91ef1f946f40d233` (untouched)

---

## 3. Measured Transport & Multi-Browser Results

### 3.1 Direct TLS / HTTP Transport Parity (Disposable Loopback Server)
- **HTTP `/healthz`**: `200 OK` (`OK`)
- **HTTP -> HTTPS Redirect**: `GET /studio` returned `301 Moved Permanently` -> `https://127.0.0.1:<port>/studio`
- **TLS Handshake**: Negotiated `TLSv1.3` (`TLS_AES_256_GCM_SHA384`) with ephemeral ECDSA P-256 cert (`SAN=localhost,127.0.0.1`, `CA:FALSE`, `EKU=serverAuth`)
- **Fail-Closed Unknown CA**: Default system CA store rejected the ephemeral cert (`SSLCertVerificationError: self signed certificate`)
- **Cache & Error Preservation**:
  - `/index.html`: `200`, `Cache-Control: no-cache, no-store, must-revalidate`, HSTS + `nosniff` + `DENY`
  - `/auth-config.js`: `200`, `Cache-Control: no-cache, no-store, must-revalidate`
  - `/callback`: `200`, `Cache-Control: no-store`
  - `/assets/index-*.js`: `200`, `Cache-Control: public, immutable`
  - `/nonexistent-bundle.js`: `404 Not Found` (not SPA fallback `index.html`)
  - `/v1/fixture/error-404` & `/v1/fixture/error-503`: RFC 9457 `ProblemDetails` status codes (`404 FIXTURE-404`, `503 not_ready`) preserved

### 3.2 Browser Matrix Execution Table (4 Executed Real Browsers Across Blink + Gecko; 1 Engine Unavailable)

| Browser / Engine | Measured Version | Driver & TLS Pinning | Strict Portal CSP Probe (`deploy/intranet/portal/security-headers.conf`) | Baseline HTTPS+WSS Full Matrix (`apps/web/security-headers.conf`) | Mobile `390x844` Fit | Contrast (Dark / Light) |
|---|---|---|---|---|---|---|
| **Google Chrome** (Blink) | `158.0.8127.37` | Playwright Chromium + SPKI pin (`--ignore-certificate-errors-spki-list`) | **FAIL — WHITE-SCREEN** (`rootHtmlLength=0`, 2 `script-src` `eval` violations, uncaught `EvalError`) | **PASS** (PKCE `S256`, S11 rollback, S12 `GET /v1/release-manifests`+detail, `VF-GM-01..05`, real `wss://` `inv-terminal-v1`, 0 page/console errors) | `390/390` (0px overflow) | `18.59:1` / `17.06:1` |
| **Microsoft Edge** (Blink) | `158.0.4370.45` | Playwright Chromium + SPKI pin | **FAIL — WHITE-SCREEN** (`rootHtmlLength=0`, 2 `script-src` `eval` violations, uncaught `EvalError`) | **PASS** (PKCE `S256`, S11 rollback, S12 manifests, `VF-GM-01..05`, real `wss://` `inv-terminal-v1`, 0 page/console errors) | `390/390` (0px overflow) | `18.59:1` / `17.06:1` |
| **Playwright Chromium** (Blink) | `151.0.7922.34` | Playwright Chromium (`chromium-1234`) + SPKI pin | **FAIL — WHITE-SCREEN** (`rootHtmlLength=0`, 2 `script-src` `eval` violations, uncaught `EvalError`) | **PASS** (PKCE `S256`, S11 rollback, S12 manifests, `VF-GM-01..05`, real `wss://` `inv-terminal-v1`, 0 page/console errors) | `390/390` (0px overflow) | `18.59:1` / `17.06:1` |
| **Mozilla Firefox** (Gecko) | `Firefox/127.0` (`rv:127.0`) | Native W3C WebDriver BiDi (`acceptInsecureCerts` loopback; unknown-CA checked separately) | **FAIL — WHITE-SCREEN** (`rootHtmlLength=0`, 2 `script-src` `eval` violations, `EvalError: call to Function() blocked by CSP`) | **PASS** (PKCE `S256`, S11 rollback, S12 manifests, `VF-GM-01..05`, real `wss://` `inv-terminal-v1`, 0 log errors) | `390/390` (0px overflow) | N/A (contrast checked on Blink) |
| **WebKit / Safari** (WebKit) | **NOT INSTALLED** | Unavailable on Windows host | **UNEXECUTED** | **UNEXECUTED** | **UNEXECUTED** | **UNEXECUTED** |

---

## 4. Real Gaps & Defects Observed Empirically

1. **CRITICAL — Production Portal White-Screen Under `deploy/intranet/portal/security-headers.conf` Strict CSP (All 4 Browsers)**:
   - Every executed browser (`Chrome 158`, `Edge 158`, `Chromium 151`, `Firefox 127`) suffered an immediate boot white-screen (`#root` length `0`, login heading never rendered) when `deploy/intranet/portal/security-headers.conf` (`script-src 'self'; style-src 'self';`) was enforced.
   - Root cause measured in `assets/index-*.js` (2 `script-src` `eval` violations):
     - `apps/web/src/shared/api/nodeCertificateObservation.ts` (already landed on `integration/all-agents-unified` @ `bdac371d` and present in PR `#420`) calls `ajv.compile(...)` at **module top level without `try/catch`**. Ajv dynamically evaluates generated validator code via `new Function()`, which CSP `script-src 'self'` blocks with an uncaught `EvalError`, aborting module initialization before React mounts.
     - `apps/web/src/shared/api/terminalTicket.ts` (PR `#424`) also calls `ajv.compile(...)` at module load inside `try/catch`, which logs a CSP violation before falling back to its structural validator.
   - **Why prior CI missed this**: `apps/web/security-headers.conf` (used by `tests/integration/test_web_container.py`) does not declare a `Content-Security-Policy` header at all, and Vite dev/preview runners run without `deploy/intranet/portal/security-headers.conf`.
   - **Follow-up risk**: Once runtime `Ajv` codegen is replaced with precompiled standalone validators (or `ajv-cli compile`) so the bundle boots under `script-src 'self'`, `style-src 'self'` (without `'unsafe-inline'`) must also be re-measured against React inline `style={{...}}` attributes across `DesktopShell` and Portal views.
2. **Service Worker (`apps/web/public/sw.js`) `/vite.svg` 404 & Rollback Cache Conflict**:
   - On HTTPS origins, `sw.js` registers and runs `cache.addAll(['/', '/index.html', '/manifest.json', '/vite.svg'])`, which fails with `404` on `/vite.svg` (missing from `apps/web/public/`) leaving an empty `saintvision-portal-v1.0.0` entry in `CacheStorage`.
   - Once `/vite.svg` is fixed or removed, caching `/index.html` under a static `saintvision-portal-v1.0.0` cache key conflicts with `deploy/intranet/portal/nginx.conf`'s `Cache-Control: no-cache, no-store, must-revalidate` on `/index.html` and risks serving stale HTML during container rollback.
3. **Engine & Runner Environment Gaps**:
   - **WebKit / Safari**: Unavailable on Windows without Playwright WebKit binary or macOS runner.
   - **Playwright Juggler Firefox**: Not installed in local `%LOCALAPPDATA%\ms-playwright` (Firefox `127.0` was driven via native W3C WebDriver BiDi without external installs).
   - **Docker Daemon Offline Locally**: Local `tests/integration/test_web_container.py` (real Nginx container) cannot run on this host while Docker Desktop is stopped.
   - **Hosted CI Browser Matrix**: `.github/workflows/desktop-browser.yml` currently runs Chromium only.
4. **Formal Supported-Browser Contract & Client Simulation Boundaries**:
   - No `browserslist` entry in `apps/web/package.json` or single canonical supported-browser version table in `docs/vault/`.
   - `ReleaseCandidateView` (`S11`) rollback and `IntranetDeploymentView` (`S12`) operator sign-off remain honest client-side simulations while backend deployment/sign-off mutation APIs remain unexposed (`GET /v1/release-manifests` + detail are live read-only observation endpoints).

---

## 5. Exact Outstanding Criteria Before `VF-GM-06` Can Be Marked Accepted

### 5.1 Landed-Tree & CI Prerequisites (Code / Integration Scope)
1. **Land reviewed frontend PRs `#419`–`#424`** onto `integration/all-agents-unified` (currently unmerged).
2. **Fix strict-CSP boot blocker**: Eliminate runtime `new Function()` (`ajv.compile`) from browser bundles (`nodeCertificateObservation.ts` and `terminalTicket.ts`) using build-time precompiled validators, reconcile `style-src 'self'` vs React inline styles, and fix `apps/web/public/sw.js` (`/vite.svg` 404 & `/index.html` rollback cache policy).
3. **Re-run `tools/verify_vf_gm_06_browser_matrix_https.py` on the landed head** and confirm `strictPortalCspBlockingBrowsers == []` across Blink + Gecko + WebKit.
4. **Hosted CI Multi-Browser & Real Nginx Container Gate**: Extend `.github/workflows/desktop-browser.yml` beyond Chromium-only (Chromium/Edge + Firefox + WebKit) and run `tests/integration/test_web_container.py` against `deploy/intranet/portal/nginx.conf` + `deploy/intranet/portal/security-headers.conf` on the landed commit.
5. **Define formal supported-browser matrix** (`apps/web/package.json` `browserslist` + canonical governance table) and complete **Codex independent review**.

### 5.2 Operator-Only / Live-Infrastructure Prerequisites (External / Physical Scope)
1. **Roadmap prerequisites `W0` (`VF-CX-01`) through `W5` (`VF-CX-05`)**: Close live control-plane/auth/storage/model/5-node physical fleet readiness (ADR-100 topology: CP-host Node 1 + 4 independent Ubuntu workers).
2. **Internal PKI & Live Intranet HTTPS Topology**: Provision internal Root CA leaf certificate (`SAN=portal.sv.lan`, `CA:FALSE`, `EKU=serverAuth`, non-self-signed) and DNS/hosts routing for `portal.sv.lan`, `cp.sv.lan:443`, and `idp.sv.lan`.
3. **Signed CI Portal Release Tarball & Real Container Rollback on Node 2**: Build portal image in hosted CI, record tarball SHA-256 and `PORTAL_IMAGE_ID` (`sha256:64hex`) in release evidence, execute `deploy/intranet/portal/portal-load-release.sh` and `portal-up.sh` preflight canary + real container rollback (`RC.2 -> RC.1`) on Node 2, and verify zero downtime / zero secret leak.
4. **Live End-User Browser & Accessibility Acceptance**: Real end-user devices over `https://portal.sv.lan` across Chrome, Edge, Firefox, and Safari/WebKit, plus manual screen-reader/keyboard WCAG 2.1 AA acceptance (`AC-11`) and 2-distinct-operator server-recorded acceptance (`AC-12`).
