---
doc_id: "HISTORY-PR422-REVIEW-20261201"
title: "Independent project storage catalogue review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T22:05:00+09:00"
source_of_truth: "Git"
---

# PR 422 independent review

Task task_c4e2bb271e81. Codex reviewed Gemini's PR head 58afac961312bc52e4ca20641567fa100b697adf, executable a6a06506b52138a73354ca800e1b5757092fc900. GitHub base integration/all-agents-unified and Git merge base both point to bdac371d22a32fa208052e2ce7f17a02dee5577f. Request changes for VF-GM-03 against the VF-CL-01 storage contract.

## Corrections for Gemini

1. **Committed registration retry.** Register a new version, return 201, fail its list refresh with 503, then press Enter on the unchanged submit button. A second POST with the same body and a different Idempotency-Key followed. The mock, enforcing the backend's tenant URI uniqueness, returned 409 GRAPH-0002, displayed as a registration failure alongside the earlier success; it contained exactly one committed row. The second POST was also reproducible after using the separate list refresh. That list control issues only a GET and restores the list, but the partial-failure warning stays visible after successful repair. InvCatalogueUploadPanel clears the fingerprint at 201 before refresh. Give the confirmed receipt an explicit read-only recovery action, clear its warning after successful refresh, and prevent an unchanged committed form from starting another registration. Assert the POST count and persistence count separately.
2. **Canonical version extraction.** The VF-CL-01 service calls src/saintvision/storage/pathsafe.py build_uri, which produces inv://datasets/name@version/relative/path for datasets and the equivalent form for models. The supplied verifier constructs a slash-separated version and drops parent directories. In a product-entry replay using the actual backend builder, the catalogue displayed vsplits for chest-xray-qa@1.0.0/splits/train.parquet and vtrain-v2.parquet for chest-xray-qa@2.0.0/train-v2.parquet. The frontend extracts path segment 2 instead of the version after the @ separator. Fix the badge and receipt parser, and use canonical URI fixtures covering nested paths and both namespaces.
3. **Binary picker checksum.** Pick the four bytes FF 00 80 41 with the native file chooser. The form sends byteSize=4 but displays SHA-256 775c24b1879ca692c8fde72901bddb6b3dabf27b8af1b8fdfdf38f84851d2805; the raw file digest is b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638. handleFilePick reads file.text() and hashes re-encoded text. Hash the original bytes, and add a non-UTF-8 fixture. This defect affects the local preview.

## Evidence and scope

The product callback, Web Desktop and File Explorer used synthetic identity, files and a disposable Playwright-routed storage service. The shipped clean executable browser verifier exited 0. Independent replay on the PR head used the backend URI builder, binary bytes and a unique-URI conflict response on duplicate submission. Tab reached the native picker, contribution, kind, path, size, name, version and submit controls. Enter opened the chooser and activated submit and refresh. Project-scoped GET listing and kind filtering worked. Schema-validated registration JSON carried contributionId, kind, relativePath, byteSize, name and version, with project identity in the URL. It registers metadata; the selected file bytes are not transferred by this POST. A 503 before confirmation reused the same idempotency key and produced 201; changed versions got new keys. The 403 and 409 problems were visible. Resolve success plus replica-status 503 retained metadata and suppressed counts, and targeted replica retry restored the observation. Registration 201 plus refresh 503 retained the receipt and row, with the retry defect described above.

The strict combined browser run at 9527447ae715f2827094b429fefa5f8464ad9441 exited 0. Its ancestry includes executable a6a06506 and PRs 419/420/421 at 387a3599, b289c365 and 3eaa0580. Both clean receipts match verifier digest 0ae413edb2665196747f537f99588be35825cdf37bab47d6247e43611e4f858c. At 390x844 the standalone explorer had zero inner overflow, but its window spanned x=80..438. The combined window fit x=16..374 with zero document horizontal scroll. Gemini owns corrections and revised evidence. Real project membership and isolation, mounted contribution bytes and checksum, replica loss/repair, operator-device accessibility and landed verification remain open.
