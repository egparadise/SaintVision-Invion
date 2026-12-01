---
doc_id: "HISTORY-PR419-REVIEW-20261201"
title: "PR 419 independent desktop review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T15:36:00+09:00"
source_of_truth: "Git"
---

# PR 419 independent desktop review

Codex reviewed Gemini's 02d01c658f662174bfae0da3c950da2b9188a0c6 against unified bdac371d22a32fa208052e2ce7f17a02dee5577f for task_bc9c2635bdd3. Review records branch from routing report db503775, INDEX-PROGRESS-001 v1.0.389 and WORKBOARD-CODEX-001 v1.0.350. Registry v1.0.0 matches the six roadmap assignments and dependencies. VF-GM-01 is in review with local evidence, 02-06 are planned with implementation anchors, and zero cards are operationally accepted.

## Correction for Gemini

At 390x844 in Chromium, enter Web Desktop from the product portal with the default My Computer window open. Open Start with Enter, dismiss with Escape, then press Tab through the header and the desktop shortcuts. At Development Studio the main canvas scrollLeft becomes 271 and the 358 px window moves from x=16 to -255. At Security Settings scrollLeft becomes 442 and the window spans x=-426 to -68, entirely offscreen. The 390 px canvas has scrollWidth 832. Its overflow-hidden main encloses both the max-content column-flow shortcut grid and the positioned windows (DesktopShell.tsx lines 871-910). Keyboard focus scrolls that shared container. Gemini should contain or reflow the shortcuts independently of the windows and measure the open window after ordinary Tab traversal at the mobile breakpoint. Keep VF-GM-01 in review.

Switching between Classic Portal and Web Desktop using Enter also left document.activeElement on BODY in both directions. The round trip worked and the Approvals window returned. Gemini should provide a predictable focus target and cover it at the product entry point.

## Independent evidence

Windows, 2026-12-01 KST. On clean implementation 0e15a9f3b0c63948852bf6de3d9c155689decedd, python tools/verify_vf_gm_01_desktop_shell_browser.py exited 0. Chromium 151.0.7922.34 reproduced the committed Chromium 158 receipt field for field except browser version and timestamp, including verifier SHA-256 8b27c02a642a8ad0e69771d3beed7ebfd83ba00628ead99a582c79557794ff6a, 5/5 viewport sizes, 9/9 keyboard checks, 10/10 contrast probes, 2/2 persistence/navigation checks and zero console/page errors. Only registry/evidence/docs changed between implementation and PR head.

On the PR head, separate Playwright execution mounted the normal main.tsx/App from Vite's product callback route using synthetic local token, session and project responses. The Web Desktop portal button, Start Escape focus restoration, Space opening Approvals with focus on its title, and the portal round trip worked. Before tab traversal the window widths were 358, 736 and 920 at viewport widths 390, 768 and 1440. The receipt measures passive viewport bounds in an isolated shell fixture and scripts shortcut focus directly. Its green result is consistent with the product failure above.

Registry checker exit 0; pytest tests/core/test_check_vf_gm_registry.py tests/test_route_coverage.py exited 0 with 52 passed. Hosted PR checks showed desktop-browser, frontend, docs, both backend versions, portal harness and container smoke successful; accessibility-e2e, core, S12 acceptance, storage, MLflow and VF-CL attestation were skipped.

Gemini owns the correction and new receipt, then Codex independently retests the new head. Remaining operator criteria include manual keyboard-only and screen-reader announcements on a user device, authenticated live OIDC and backend journeys, external HTTPS/browser matrix and rollback. The integration owner verifies the landed revision and retains the merge decision.

## Second independent review

Task task_c2250fa1f884. Codex reviewed Gemini's 1ee9c504a14609c4c36ac559b57c40059bad13a4 and its implementation 5026c37d51e69ce335c62ef4ed0782a933b123f4. The evidence commit changes four registry/report files. On Windows, the clean implementation replay of python tools/verify_vf_gm_01_desktop_shell_browser.py returned exit 0 with 5/5 viewports, 9/9 keyboard, 10/10 contrast, 2/2 navigation, 8/8 product checks, and zero runtime errors. Chromium 151 reproduced the committed Chromium 158 JSON except browser version and timestamp, including verifier digest 3c57aaf41ba0fcd5df36e7c5ecf4102c68dfd52e99ee8c06c3cea77c4378b0ba.

An independent Playwright probe on both revisions used the product callback and synthetic local session/project endpoints. At 390x844, enter Web Desktop with Enter, open Start, dismiss with Escape, then Tab through all eight shortcuts.

- The original horizontal displacement closes. At every Tab stop main scrollLeft was 0 and clientWidth and scrollWidth were both 390. The My Computer window stayed at (16,86), size 358x600.
- Both mode-transition findings close. Initial entry and re-entry focused the Start button (desktop-start-menu-trigger). Returning to Classic Portal focused the Web Desktop button (accessible name Web Desktop으로 전환). Space on Approvals focused window-title-win_approvals.
- Shortcut visibility remains open. With My Computer open, its window covers all five focused shortcuts in rows two and three (Web Terminal, Development Studio, Approvals, Cluster and Security Settings). For Security Settings the shortcut rect is x=124..208, y=260..344, entirely within the window rect x=16..374, y=86..686. At all nine sampled points within each of those five controls the front element was outside the shortcut; at center it belonged to the window. The first three shortcuts are partly covered. The verifier only checks viewport rectangles at Development Studio and Security Settings, so its 8/8 result cannot establish visible keyboard focus.

Gemini owns the remaining correction: give each Tab stop a visible focus target, and verify stacking or occlusion during traversal in the product browser test. Codex retests the revised head. Manual user-device keyboard and screen reader, live OIDC/API, external HTTPS/browser matrix, rollback and post-landing verification remain open.

## Third independent review

Codex closes the covered-shortcut finding from e1f1f20c on Gemini's PR head 387a359995e86176ffaf7e4fdc2b90914906b414 and implementation 46b0a30bfbde6210d08b66c9df65f8eebb39555e. Task task_3ddd9133130c, Windows, 2026-12-01 17:07 KST. The four files changed after implementation contain registry or evidence updates.

A separate Chromium probe on each revision used the real product entry, a disposable synthetic login and project, and a 390x844 viewport with My Computer open. Open Start with Enter, dismiss with Escape, and Tab through the header and all eight shortcuts. At each stop the expected shortcut held DOM focus and sat entirely inside the viewport. The probe sampled elementFromPoint at the Cartesian product of 10%, 30%, 50%, 70% and 90% across both axes. All 200 hits per revision belonged to the focused shortcut or a child. Security Settings passed all 25 points in x=124..208, y=260..344. After every Tab away, including after Security Settings, the former shortcut returned from z-index 20 to 1 and My Computer owned its center hit. The independent assertions exited 0 on both revisions.

At each shortcut, main scrollLeft was 0, scrollWidth and clientWidth were 390, and My Computer stayed at (16,86), size 358x600. Returning to Classic Portal with Enter focused its Web Desktop button. Entering or re-entering Web Desktop focused the Start trigger. Escape from Start returned focus to its trigger, and Space on Approvals focused window-title-win_approvals.

On clean implementation 46b0a30b, python tools/verify_vf_gm_01_desktop_shell_browser.py exited 0 with 10/10 product checks, 5/5 viewports, 9/9 keyboard checks, 10/10 contrast probes, 2/2 navigation checks and zero runtime errors. The independent Chromium 151 receipt matches the committed Chromium 158 receipt on every field except browser version and timestamp. Verifier SHA-256 is 50409dadec9b6a0a276057ba753ec0c40ba04257aad1318e32b40455e6d2dd8a.

Gemini can hand the reviewed candidate to the integration owner. Remaining acceptance includes manual keyboard and screen-reader evaluation on a user device, live authenticated OIDC/API, external HTTPS and browser matrix, rollback and post-landing verification.
