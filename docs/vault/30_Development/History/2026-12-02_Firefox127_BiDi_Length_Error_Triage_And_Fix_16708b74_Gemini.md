---
doc_id: "GEMINI-FIREFOX127-BIDI-LENGTH-TRIAGE-16708B74-20261202"
title: "Firefox 127.0 Intermittent 'Permission denied to access property length' Triage & Instrumentation Fix (16708b74)"
version: "1.1.0"
status: "review"
author: "Gemini"
reviewer: "Codex"
updated: "2026-12-02T10:02:00+09:00"
source_of_truth: "Git"
tags: ["firefox", "webdriver-bidi", "triage", "vf-gm-06", "csp", "16708b74", "evidence-correction", "gemini"]
---

# Firefox 127.0 Intermittent `Permission denied to access property "length"` Triage & Fix

> [!IMPORTANT]
> **Scope, Evidence Correction & Isolation Boundary (v1.1.0)**:
> - All triage and verification ran on exact combined product revision `16708b74b00fce8fae168112ba8302de68757088` (tree `b34b2fc86d9a954ad51473593c35e71c54b7d95d`, `apps/web` tree `c4fe28fa9f6a43688b6a8917240bae7c10aa5e87`) and verifier commit `2d114fc892dbdd14343496bd8a2c2b2e616fff37` (`tools/verify_vf_gm_06_browser_matrix_https.py` SHA-256 `73bee2fa1263feb5edcd5b76dd6972cd0c008418fe58213dbf852568d38fe2cd`) on isolated branch `agent/gemini/triage-firefox-length-16708b74`.
> - **v1.1.0 Scoped Evidence Correction**: Incorporates the independent audit (`inv-bidi-1c032096/report.txt` and `bindings.json`, 2026-12-02 KST) without modifying product code, the verifier, or the original historical 4-browser receipt (`docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-16708b74-firefox-sandbox-fix-4browser-evidence.json`):
>   1. Corrects the historical default-realm CSP listener total from erroneous `5/42` to exact all-listed-arm **`5/54`** (`(1+0+0+3+1)/(6+12+12+12+12)`), and reports the raw-JSON-only subset (**`4/48`**) separately.
>   2. Explicitly identifies the **`12`-trial overlap** (`K5_product_WITH_sandbox_preload`) between the `126` diagnostic trials and the `33` historical sandboxed runs (`21` unique post-diagnostic historical runs + `1` independent hash-bound replay = `22` unique post-diagnostic sandboxed runs; `34` total sandboxed observations when including `K5`).
>   3. Distinguishes historical receipts lacking cryptographic bindings/raw files from the new hash-bound independent replay recorded in `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-16708b74-independent-replay-bindings.json`.
> - Shared integration `bdac371d22a32fa208052e2ce7f17a02dee5577f` and all reviewed PR heads (`#418`–`#424`, `#427`) remain untouched; no merge or deployment occurred (`vfGm06Accepted: false`).

---

## 1. Root Cause Established: Browser Instrumentation (Not Product Code or Fixture)

The intermittent Firefox 127.0 `log.entryAdded` error (`Error: Permission denied to access property "length"`, `type: "javascript"`, `frames: []`) arises in **browser instrumentation** (`tools/verify_vf_gm_06_browser_matrix_https.py` calling Firefox 127.0 WebDriver BiDi `script.addPreloadScript` in the **default window realm** without an isolated `sandbox`), **NOT** in product code (`apps/web/src`, `sw.js`, Vite bundle) and **NOT** in the disposable HTTPS/WSS fixture server.

### Decisive Controlled Evidence (126 Diagnostic Trials + 30 Candidate Journeys + 6 Verifier Runs + 1 Independent Hash-Bound Replay = 163 Unique Journeys)

1. **Timing Proof (`S2_NAV_STUDIO`, ~78ms before `domContentLoaded`)**:
   - Full BiDi `script.realmCreated` / `browsingContext.navigationStarted` / `browsingContext.domContentLoaded` / `log.entryAdded` timelines captured `3/12` hits on `5_product_prime_origin_then_preload`.
   - Every hit fired `0ms`–`15ms` after `script.realmCreated` (`origin: "https://127.0.0.1:<port>"`) and `~78ms` **before** `browsingContext.domContentLoaded`, prior to product module script execution.
2. **Zero-JavaScript Minimal HTML Knockout Proof (`K1_minimal_html_WITH_csp_preload`)**:
   - Serving a 3-line pure static HTML page (`<!doctype html><html><head><title>Minimal</title></head><body><h1>Zero JS Page</h1></body></html>`) with zero React, zero `/auth-config.js`, zero `sw.js`, and zero `<script>` tags still reproduced `Error: Permission denied to access property "length"` (`1/12`) when default-realm `script.addPreloadScript` was installed.

### 1.1 Audited Per-Arm Trial Table (Deduplicated, Verified Against Raw Cells)

| Study Phase | Experimental Arm | Category | Trials | `length` Hits | Raw Artifact Provenance |
|---|---|---|---:|---:|---|
| Diagnostic (`A`, 6) | `A_baseline_full` | Default-realm CSP preload | 6 | **1** | Reported in History only (standalone JSON not persisted) |
| Diagnostic (`nav`, 60) | `1_minimal_html_WITH_preload` | Default-realm CSP preload | 12 | 0 | Raw `firefox_nav_isolation.json` |
| Diagnostic (`nav`, 60) | `2_minimal_html_NO_preload` | No-preload control | 12 | 0 | Raw `firefox_nav_isolation.json` |
| Diagnostic (`nav`, 60) | `3_product_WITH_preload` | Default-realm CSP preload | 12 | 0 | Raw `firefox_nav_isolation.json` |
| Diagnostic (`nav`, 60) | `4_product_NO_preload` | No-preload control | 12 | 0 | Raw `firefox_nav_isolation.json` |
| Diagnostic (`nav`, 60) | `5_product_prime_origin_then_preload` | Default-realm CSP preload | 12 | **3** | Raw `firefox_nav_isolation.json` |
| Diagnostic (`knockout`, 60) | `K1_minimal_html_WITH_csp_preload` | Default-realm CSP preload (zero-JS HTML) | 12 | **1** | Raw `firefox_knockout.json` |
| Diagnostic (`knockout`, 60) | `K2_minimal_html_NO_preload` | No-preload control | 12 | 0 | Raw `firefox_knockout.json` |
| Diagnostic (`knockout`, 60) | `K3_product_NO_preload` | No-preload control | 12 | 0 | Raw `firefox_knockout.json` |
| Diagnostic (`knockout`, 60) | `K4_product_WITH_empty_noop_preload` | Empty default-realm preload | 12 | 0 | Raw `firefox_knockout.json` |
| Diagnostic (`knockout`, 60) | `K5_product_WITH_sandbox_preload` | Sandboxed preload (**part of 126 diagnostic**) | 12 | **0** | Raw `firefox_knockout.json` |
| Candidate (`fix`, 30) | `no_preload_native_log` | No-preload control (full journey) | 15 | 0 | Raw `firefox_fix_verification.json` |
| Candidate (`fix`, 30) | `sandbox_preload` | Sandboxed preload (full journey) | 15 | **0** | Raw `firefox_fix_verification.json` |
| Verifier (6) | 5 consecutive Firefox-only repeats | Sandboxed preload (`--browsers firefox`) | 5 | **0** | Reported only (temp per-repeat JSONs removed pre-commit) |
| Verifier (6) | 4-browser matrix Firefox leg | Sandboxed preload (`--require-vf-gm-03-api`) | 1 | **0** | Committed historical receipt (preserved unmodified; no hash bindings) |
| Independent Replay (1) | Clean Firefox 127 product journey | Sandboxed preload (unmodified `2d114fc8`) | 1 | **0** | **Hash-bound** `inv-bidi-1c032096/bindings.json` + `firefox.json` |

### 1.2 Audited Category Totals & Explicit Overlap Accounting

- **All listed default-realm CSP listener arms (5 arms)**: `(1 + 0 + 0 + 3 + 1) / (6 + 12 + 12 + 12 + 12)` = **`5/54` (~9.26%)** *(corrects prior erroneous `5/42` claim that omitted one 12-trial arm)*.
  - **Raw-JSON-backed subset only (4 arms in `firefox_nav_isolation.json` + `firefox_knockout.json`, excluding `A_baseline_full`)**: `(0 + 0 + 3 + 1) / (12 + 12 + 12 + 12)` = **`4/48` (~8.33%)**, including `1/12` on zero-JS minimal HTML.
- **Empty default-realm preload control (`K4`)**: **`0/12`** (reported separately).
- **All no-preload controls (5 arms)**: `(0 + 0 + 0 + 0 + 0) / (12 + 12 + 12 + 12 + 15)` = **`0/63`**.
- **Sandboxed preload runs & exact overlap with the 126 diagnostic trials**:
  - The **`126` diagnostic trials** (`6 + 60 + 60`) **already include the `12` `K5_product_WITH_sandbox_preload` trials**; do **not** add `126 + 33` as independent samples.
  - **Historical published sandboxed total (including the `12` `K5` diagnostic trials)**: `12 (K5) + 15 (candidate full journeys) + 5 (reported repeats) + 1 (4-browser Firefox leg)` = **`0/33`**.
  - **Historical non-overlapping post-diagnostic sandboxed runs (excluding `K5`)**: `15 + 5 + 1` = **`0/21`**.
  - **With the independent hash-bound replay (`inv-bidi-1c032096/firefox.json`)**: **`0/22`** unique post-diagnostic sandboxed runs (**`0/34`** total sandboxed observations including `K5`).
- **Deduplicated grand total**: `126` diagnostic + `30` candidate journeys + `6` historical verifier runs + `1` independent replay = **`163` unique browser journeys** (plus `3` separate positive CSP mutation control runs: `2` in candidate study + `1` hash-bound in independent replay).

---

## 2. Responsible Instrumentation Fix & Positive CSP Detection Proof

Commit `2d114fc892dbdd14343496bd8a2c2b2e616fff37` updated `_run_firefox_bidi_async` in `tools/verify_vf_gm_06_browser_matrix_https.py` (SHA-256 `73bee2fa1263feb5edcd5b76dd6972cd0c008418fe58213dbf852568d38fe2cd`) without altering any product code (`apps/web`, `packages`, `contracts`, `deploy` unchanged):
- Injects the `securitypolicyviolation` listener via `script.addPreloadScript` into isolated BiDi `"sandbox": "vf_csp_probe"` rather than the page's default window realm.
- Collects both pre-login `/studio` violations and post-login Portal/Web Desktop violations from `sandbox="vf_csp_probe"`, while keeping default page-realm app execution and strict `len(runtime_errors) == 0` enforcement intact.
- **Positive CSP Mutation Controls**:
  - Candidate study (`firefox_fix_verification.json`): `sandbox: "vf_csp_probe"` captured `2/2` inline violations (`style-src-elem` + `script-src-elem`) plus `2/2` native Gecko CSP logs, whereas `no_preload_native_log` missed both (`0/2`).
  - **Independent Hash-Bound Positive Control (`inv-bidi-1c032096/positive.json`, SHA-256 `eb0b6af8246036f446332949d2edd7267821defe98ecb0a1e714f56f664c2e12`)**: Injecting one inert inline `<script>` and one inline `<style>` into a disposable copy of the exact `16708b74` build caused the unmodified `2d114fc8` verifier to exit **`1`**, capturing **`2` `script-src-elem` and `2` `style-src-elem` events** across pre-/post-login documents plus **`4` native Gecko blocking logs**.

---

## 3. Historical Provenance vs. Hash-Bound Independent Replay

| Evidence Artifact | Provenance Level | Exact Bindings & Observed Result |
|---|---|---|
| `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-16708b74-firefox-sandbox-fix-4browser-evidence.json` *(preserved unmodified)* | **Historical receipt (missing cryptographic bindings)** | Records local `distDir` path and 4/4 strict-CSP pass (`Chrome 158.0.8127.37`, `Edge 158.0.4370.45`, `Chromium 151.0.7922.34`, `Firefox/127.0`), 0 script/style violations, 0 errors; lacks embedded verifier SHA-256, Git SHA, and built-file hashes. |
| `docs/vault/30_Development/Evidence/vf-gm-06/vf-gm-06-16708b74-independent-replay-bindings.json` *(new companion from `inv-bidi-1c032096/bindings.json`)* | **Hash-bound independent replay** | Cryptographically ties verifier commit `2d114fc8` (tree `981cc04b`, SHA-256 `73bee2fa...`), product commit `16708b74` (`apps/web` tree `c4fe28fa`), deployment CSP SHA-256 `1365881a...`, all 14 built `dist/` file SHA-256 digests (`assets/index-DZXdWX46.js` `69dac7a4...`), clean Firefox 127 replay receipt (`firefox.json` SHA-256 `8cfb8b27...`, PASS, 0 script/style violations, 0 native errors), and positive mutation receipt (`positive.json` SHA-256 `eb0b6af8...`, exit `1`). |

---

## 4. Residual Uncertainty & Outstanding Gates

1. **Statistical & Upstream Bound**: `0/34` total sandboxed observations (`0/22` unique post-diagnostic runs) across heterogeneous trials cannot prove a zero race rate or identify the unemitted internal Gecko 127.0 frame (`frames: []`).
2. **TLS Scope**: Firefox uses `acceptInsecureCerts` for disposable loopback TLS only while a separate default-trust client verifies unknown-CA rejection; this does not substitute for operator Root CA provisioning.
3. **Hosted CI & Operational Acceptance Pending**: Exact-head hosted run query returned only `Portal Login Journey Harness` run `46783028647`. Hosted composed-source CI, explicit hosted Firefox acceptance, WebKit/Safari coverage (unavailable on Windows host), shared integration merge (`bdac371d` unchanged), and live operator device/TLS/deployment/5-node fleet acceptance remain outstanding.
