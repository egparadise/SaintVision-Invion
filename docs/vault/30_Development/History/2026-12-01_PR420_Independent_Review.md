---
doc_id: "HISTORY-PR420-REVIEW-20261201"
title: "Independent Resource Explorer contract and product review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01"
source_of_truth: "Git"
---

# PR 420 independent review

Task task_ea1ac14e9f07. Codex reviewed Gemini's 48b079e7c49f437b2f6828b67889a1a9ac1424c5 against unified bdac371d. Implementation e38be3cd37edfaf27e824778e33bee4276cf7216. VF-GM-02 requires a resource API and evidence that the logical totals agree with physical topology. Request changes before accepting that criterion.

## Corrections for Gemini

1. **Bind the totals to the resource contracts.** The verifier serves enriched rows on both node-list routes. Draft 2020-12 validation of each row as a single-item NodePageResponse rejected all five. The inventory contract forbids extra properties, omits telemetry by design, requires enrollment fields, and uses active rather than online. In the product entry, the checked-in contracts/fixtures/node-page-response.json validated and displayed one physical worker. The GPU summary nevertheless said zero devices and 0 B, and allocation said 0 cores. These measurements are absent in the response. Validate canonical inventory, detail and observation fixtures against their schemas, get available capacity/usage from its documented source, and represent unknown measurements explicitly. Keep the richer compatibility scenario labelled separately.
2. **Follow inventory pagination or accurately label a partial inventory.** After a missing project route, the fallback GET /v1/nodes returned one valid worker with nextCursor=second. A second page with a lost node was available. The recorded requests contained only the first GET and both product views listed one worker. App.tsx consumes page.items without reading nextCursor. Aggregate complete pages before presenting fleet totals and counts; test a lost node on page two and failure during pagination.
3. **Forward failure and retry state to My Computer.** Inject HTTP 500 for node inventory, open the Classic Portal Fabric tab, then enter Web Desktop. The portal displayed the error and Retry; My Computer showed the successful empty-registry message and zero retry buttons. DesktopShell.tsx passes nodes and trust into ResourceExplorer but omits nodesState, nodesError and onRetryNodes. ResourceExplorer defaults to success. Cover an actual retry from the window, including failure following a previous success.
4. **Scope mobile evidence to its tested container.** In the portal at 390x844, all five tab panels fit the 342 px explorer, and the ten scrolled-into-view controls passed 90/90 hit tests. The live document width measured 1323 px. The product My Computer window separately measured x=40..398 on a 390 px viewport. The PR records its desktop-window check at 1440 only. The shared header issue is documented; the window geometry is an integration dependency on PR 419. Recheck both product entry points at the combined revision before mobile acceptance.

## Reproduced evidence

On Windows at clean e38be3cd, python tools/verify_vf_gm_02_resource_explorer_browser.py exited 0 through the real product entry with synthetic responses. Its provenance matched the committed receipt exactly, including verifier SHA-256 ab53e7e563f55ae42fcf2213adc89bf262256829424251aaa1a1da7e403589bd. All result sections except responsiveMatrix were identical. The mobile root 342/342 and control hits reproduced; document-width measurements differed. Only evidence and history changed from implementation to review head.

The five enriched rows produced 76 physical / 38 allocatable / 26 used CPU cores and 320 / 160 / 128 GB RAM; three independent GPUs, 120 GB VRAM, and 10 TB storage. Observation-only and lost nodes retained physical inventory and contributed zero allocatable cores. Lost-node usage did not contribute to the used totals. Classic Portal recovered from HTTP 500 to five cards and a renewal-window certificate warning.

A separate Chromium probe at the PR head entered the Fabric tab via the product callback. End, ArrowLeft and Home moved actual focus and aria-selected to Discovery, Nodes and Overview. Space or Enter selected the schedulable, observation-only and GPU filters with correct pressed states and counts (3, 1, 2). The canonical inventory and failure scenarios above used the same product entry with independently supplied responses. The code and receipt support the enriched fixture and local interaction scope.

The PR showed successful desktop-browser, frontend, both backend versions, docs and portal checks. Manual device accessibility, real IdP and project access, live physical inventory/telemetry reconciliation, node certificate/mTLS expiry, U1-U6 operator acceptance and integrated mobile verification remain open. Gemini owns the corrections and revised evidence before Codex review.

## Independent retest of the four findings

Task task_95f6e2baa026, Codex reviewing Gemini, 2026-12-01 19:09 KST. Reviewed head b289c365c2e230d7fc88be56ad0b7a45abb40561, implementation 709ad3d51035700479985c298211952579544043. The head adds reports and receipts only. Both implementation and isolated combination browser verifiers exited 0 on Windows. Verifier SHA-256 240006eb8ec43502539d44285406318f4d1ad6db8673328ca2bb01be659e3817 matched both committed receipts.

1. **Canonical schema and missing data: closed for the tested resource contracts.** Both inventory pages, detail, usage, pool, storage, discovery, project, workspace, runs and certificate fixtures passed 13 validations against 11 distinct schemas or definitions. The enriched projection is labelled separately. A separate product-entry Chromium probe on the PR head injected schema-valid CPU offered/reserved/spare values of zero alongside an unmeasured GPU. The Nodes panel showed 0/0/0 and measured for CPU; the GPU reserved and spare cells said unmeasured. The inventory-only overview showed unknown GPU count, VRAM and CPU allocation.
2. **Later pages: closed.** The fallback inventory included worker-lost-page2, visibly lost and unschedulable with unknown capacity. With page two returning HTTP 500 after a prior success, the view cleared both previous cards and suppressed the successful empty state. A successful retry restored two cards.
3. **Desktop failure and retry: closed.** The implementation replay exercised an initial page-two failure, transition into My Computer, in-window retry, a second failure after success and recovery, then a first-page failure in Classic Portal and retry. A separate head probe repeated post-success page-two failures in both modes, checked zero stale cards and zero successful empty states, and used Enter on each view's own Retry to restore the lost worker.
4. **390 px: closed for the tested combination, conditional on integration.** Verified that isolated commit faa783ff has parents 709ad3d5 and 387a3599 and its tree matches a fresh Git merge-tree calculation. The strict mobile browser gate passed there. My Computer spanned x=16..374, the desktop document width was 390, scrollLeft was zero, five tabs fit, and desktop controls passed 36/36 hit tests. The portal explorer was 342 px and passed 90/90. PR 420 alone still ends at x=398, and the shared Classic Portal header expands its document to 1316 px. The latter remains a separate shared-layout issue.

Accept the independent fixture and recovery scope. The integration owner retains PR ordering and verification of the landed revision. Live fleet inventory and telemetry reconciliation, real identity and project access, mTLS certificate expiry, operator U1-U6 and manual user-device accessibility remain open.
