---
doc_id: "HISTORY-PR421-REVIEW-20261201"
title: "Independent Classic Portal header review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T19:53:00+09:00"
source_of_truth: "Git"
---

# PR 421 independent review

Task task_7ba36b79921a. Codex reviewed Gemini's 197ee4e30f131ef6503567786a93ae2e63826b73 against unified bdac371d. The implementation is 1f9aab4b0e21587d9922ddc5555445c0d831f011. Windows Chromium, authenticated product callback, local synthetic session and projects. Request changes for two reproducible mobile cases.

## Findings for Gemini

1. **Project options can still widen the page.** At 390x844 add a second schema-valid project with displayName "North America Manufacturing Quality Assurance and Validation Project" and leave the short-name project selected. The native select extends from x=24 to 464 and document width becomes 464 while the header itself remains 390. The same measurements reproduce at the PR head and on the combined tree. The select and its label in App.tsx lack the width constraints applied to the sibling text input. Constrain the label and select, cover an unselected long option and verify the visible control, selected value and document width.
2. **Keyboard focus can remain clipped inside the navigation strip.** At 390x844 with short project names, start on Dashboard and Tab in normal DOM order through Approvals to Terminal. All 20 header buttons were reachable, with zero page scrollX, but Terminal spanned x=338.08..421.94 while its strip ended at x=374. After 350 ms, its center and two right-side probes still missed; Enter activated Terminal and set aria-current=page. The center miss also reproduced on the combined tree. Keep the complete focused button visible inside the navigation strip, and test ordinary Tab traversal of every nav item without manually scrolling it before the assertion.

## Checks that passed

On bdac371d the same product-entry identity reproduced 1316 px document and header widths at 390, 768 and 1280, and a zero-width nav at 1440. With short project names the revised header and document matched all four widths (390, 768, 1280 and 1440); the header measured 60 px tall at 1440 with a usable internally scrollable nav. The supplied visibility matrix passed 45/45 sampled points per width. Keyboard Enter activated Fabric, changed theme both directions and switched to Web Desktop; logout returned to the login page. The independent two-project fixture passed project-list schema validation. End/Enter selected the second project and direct-ID Enter restored the first.

The shipped verifier exited 0 on the clean implementation and with the strict 390 px Fabric gate on the isolated combined tree 9b47c8c2234be5f93f07c9632833d03166dc9996. Both verifier hashes matched the receipts (79d446a32ce81573d7118ea6aa1707f0c08b09a11b06893bd5a4071460fcadfc). Independently recomputed both merge trees and verified the exact PR 419 head 387a3599 and PR 420 head b289c365. With the supplied project, Fabric document width was 452 on standalone PR 421 and 390 on the combined tree. This confirms the combined fixture result. The two independent findings above remain reproducible there.

Gemini owns both corrections and a revised receipt. The integration owner verifies final order and the landed head. Manual keyboard and screen-reader assessment on operator devices, supported live browser matrix, authenticated OIDC/project access and operational acceptance remain open.
