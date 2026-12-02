---
doc_id: "GEMINI-FIREFOX127-BIDI-LENGTH-TRIAGE-16708B74-20261202"
title: "Firefox 127.0 Intermittent 'Permission denied to access property length' Triage & Instrumentation Fix (16708b74)"
version: "1.0.0"
status: "review"
author: "Gemini"
reviewer: "Codex"
updated: "2026-12-02T09:55:00+09:00"
source_of_truth: "Git"
tags: ["firefox", "webdriver-bidi", "triage", "vf-gm-06", "csp", "16708b74", "gemini"]
---

# Firefox 127.0 Intermittent `Permission denied to access property "length"` Triage & Fix

> [!IMPORTANT]
> **Scope & Isolation Boundary**: All triage and verification ran on exact combined revision `16708b74b00fce8fae168112ba8302de68757088` (tree `b34b2fc86d9a954ad51473593c35e71c54b7d95d`, extracted from `final-combined.bundle`) in an isolated branch `agent/gemini/triage-firefox-length-16708b74`. No reviewed PR heads (`#418`–`#424`, `#427`) or `integration/all-agents-unified` were modified, and no merge or deployment occurred. Normal browser protections and strict `deploy/intranet/portal/security-headers.conf` CSP remained fully enforced throughout.

---

## 1. Root Cause Established: Browser Instrumentation (Not Product Code or Fixture)

The intermittent Firefox 127.0 `log.entryAdded` error (`Error: Permission denied to access property "length"`, `type: "javascript"`, `frames: []`) arises in **browser instrumentation** (`tools/verify_vf_gm_06_browser_matrix_https.py` calling Firefox 127.0 WebDriver BiDi `script.addPreloadScript` in the **default window realm** without an isolated `sandbox`), **NOT** in product code (`apps/web/src`, `sw.js`, Vite bundle) and **NOT** in the disposable HTTPS/WSS fixture server.

### Decisive Controlled Evidence (126 Diagnostic Trials + 36 Post-Fix Verification Runs)
1. **Timing Proof (`S2_NAV_STUDIO`, 78ms before `domContentLoaded`)**:
   - Full BiDi `script.realmCreated` / `browsingContext.navigationStarted` / `browsingContext.domContentLoaded` / `log.entryAdded` timelines captured 3/12 hits on the primed-origin arm (`5_product_prime_origin_then_preload`).
   - Every hit fired at `0ms`–`15ms` after `script.realmCreated` (`origin: "https://127.0.0.1:<port>"`) and **`~78ms` BEFORE `browsingContext.domContentLoaded`**, before any product module script executed.
2. **Zero-JavaScript Minimal HTML Knockout Proof (`K1_minimal_html_WITH_csp_preload`)**:
   - Serving a 3-line pure static HTML page (`<!doctype html><html><head><title>Minimal</title></head><body><h1>Zero JS Page</h1></body></html>`) with **zero React, zero `/auth-config.js`, zero `sw.js`, and zero `<script>` tags** still reproduced `Error: Permission denied to access property "length"` (`1/12`) when default-realm `script.addPreloadScript` was installed.
3. **Bounded Repeated Counts Across Controlled Arms**:

| Experimental Arm | Description | Trials | `Permission denied ... "length"` Hits |
|---|---|---:|---:|
| `A_baseline_full` | Exact `16708b74` full journey, default-realm preload | 6 | **1** (`S2_NAV_STUDIO`) |
| `1_minimal_html_WITH_preload` | Minimal zero-JS HTML from `about:blank`, default-realm preload | 12 | 0 |
| `3_product_WITH_preload` | `16708b74` from `about:blank`, default-realm preload | 12 | 0 |
| `5_product_prime_origin_then_preload` | `16708b74` primed origin -> `/studio`, default-realm preload | 12 | **3** (all at `realmCreated`, pre-DCL) |
| `K1_minimal_html_WITH_csp_preload` | **Minimal zero-JS HTML** primed origin -> `/studio`, default-realm preload | 12 | **1** (proves non-product origin) |
| `2_minimal_html_NO_preload` + `4_product_NO_preload` + `K2` + `K3` + `no_preload_native_log` | All arms **without** `script.addPreloadScript` | 63 | **0** |
| `K4_product_WITH_empty_noop_preload` | Empty `() => {}` default-realm preload | 12 | 0 |
| `K5_product_WITH_sandbox_preload` | Primed-origin stress arm with `sandbox: "vf_csp_probe"` | 12 | **0** |
| `sandbox_preload` full journeys | Full end-to-end `16708b74` product journeys with `sandbox: "vf_csp_probe"` | 15 | **0** |

---

## 2. Responsible Instrumentation Fix & Positive CSP Detection Proof

Updated `_run_firefox_bidi_async` in `tools/verify_vf_gm_06_browser_matrix_https.py`:
- Passes `"sandbox": "vf_csp_probe"` to `script.addPreloadScript` and stores `securitypolicyviolation` records on `globalThis.__cspViolations` inside that isolated BiDi sandbox instead of injecting into the application's default window realm.
- Reads pre-login `/studio` violations before OIDC redirect and post-login Portal/Web Desktop violations at the end from `sandbox="vf_csp_probe"` (zero error suppression; `len(runtime_errors) == 0` remains strictly enforced).
- **Positive CSP Detection Proof**: Tested against a page with intentional inline `<style>` and inline `<script>` violations under strict `deploy/intranet/portal/security-headers.conf` CSP:
  - `sandbox: "vf_csp_probe"` captured **2/2** violations (`style-src-elem` `inline` + `script-src-elem` `inline`) plus **2/2** native Gecko `Content-Security-Policy` logs.
  - By contrast, removing `script.addPreloadScript` entirely (`no_preload_native_log`) missed both inline boot violations (`0/2`), confirming the isolated sandbox approach is strictly required to preserve genuine CSP detection.

---

## 3. Post-Fix Verification on Exact Revision `16708b74`

- **5 Consecutive Firefox-Only Repeats** (`python tools/verify_vf_gm_06_browser_matrix_https.py --dist-dir apps/web/dist --require-vf-gm-03-api --browsers firefox`): **5/5 PASS (exit 0)**, 0 `logErrors`, 0 `script-src`, 0 `style-src`.
- **Combined Post-Fix Firefox Sandbox Run Count**: **0/33** (`0/12` primed-origin stress + `0/15` full journeys + `0/5` Firefox-only verifier repeats + `0/1` 4-browser matrix).
- **Full 4-Browser Strict-CSP Matrix** (`--require-vf-gm-03-api`): **4/4 PASS (exit 0)** — `Chrome 158.0.8127.37`, `Edge 158.0.4370.45`, `Playwright Chromium 151.0.7922.34`, `Firefox/127.0` (0 `script-src`, 0 `style-src`, 0 HTTP 4xx/5xx, 0 page/console/log errors, real TLS `wss://` `inv-terminal-v1`, mobile `390x844` zero overflow).
  - Evidence receipt: `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-16708b74-firefox-sandbox-fix-4browser-evidence.json`

---

## 4. Residual Uncertainty

1. **Statistical Bound on Low-Rate Race**: `0/33` post-fix runs (95% rule-of-three upper bound ~9% per run) strongly contrasts with `5/42` (~12%, and `3/12` = 25% under primed-origin stress) under default-realm preload, and the exact upstream Gecko 127.0 WebDriver BiDi C++/JS internal frame is not emitted in BiDi `stackTrace` (`frames: []`). Upgrading Firefox beyond 127.0 or using Playwright's Juggler Firefox build in Linux CI would further eliminate Firefox 127 BiDi-specific edge cases.
2. **Engine & Environment Limits**: WebKit/Safari remains unavailable on this Windows host, hosted CI remains Chromium-only, and all runs used disposable loopback TLS and synthetic contract fixtures (`vfGm06Accepted: false`).
