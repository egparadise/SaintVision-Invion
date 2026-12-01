---
doc_id: "HISTORY-A1-STRICT-REPLAY-20261201"
title: "A1 strict readback after exact replay"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T14:10:00+09:00"
source_of_truth: "Git"
---

# A1 strict readback after exact replay

Codex task task_c6b5a14e079a. The separate branch agent/codex/a1-strict-readback-regression-20261201 starts at 3988ecd7d06807d2d7abb7304005704008ee54f6. Inputs are INDEX-PROGRESS-001 v1.0.555, WORKBOARD-CODEX-001 v1.0.512, review 1f458b46 finding 2 and review completion ea452526 finding 9.

An early planned leaf is refused before the CA key is recorded. Its identical event ID, subject and fingerprint are then replayed under the same fenced plan. After all remaining planned leaves are observed, inspection reports complete, shows exactly that tuple in conflicts and reconciled, and returns the planned log under HOLD_CUSTODY_UNRESOLVED. Strict readback refuses the snapshot because its original conflict remains durable.

On Windows the ledger and writer-fence tests passed 17/17 with zero skips on both Python 3.10 and 3.14.7, exit 0. An isolated in-memory control removed only the strict readback conflict check. The new case then failed on the missing refusal, exit 1 as expected. Runtime source, custody and release policy are unchanged.

Independent re-review is next. Clearing a HOLD requires an authoritative signer receipt and an owner decision about adjudication and release. Exact tuple agreement in inspection alone grants neither.
