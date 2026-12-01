---
doc_id: "HISTORY-A1-INCOMPLETE-LEDGER-20261201"
title: "A1 incomplete ledger inspection diagnostic"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T13:43:00+09:00"
source_of_truth: "Git"
---

# A1 incomplete ledger inspection diagnostic

Codex task task_c6b5a14e079a, branch agent/codex/a1-legacy-inspection-20261201. Base 3988ecd7d06807d2d7abb7304005704008ee54f6, the parent shared by the separate finding 7 and finding 3 branches. Inputs are INDEX-PROGRESS-001 v1.0.555, WORKBOARD-CODEX-001 v1.0.512, review 1f458b46 and its completion ea452526 finding 8.

The existing write contract requires independent reconciliation when an event or conflict table is missing from an otherwise populated ledger. Inspection can identify that condition in the fenced schema snapshot. It now returns unavailable, HOLD_CUSTODY_UNRESOLVED, no log, and a reason matching the writer's diagnostic. The HOLD code is in the existing R2 enum. A missing database still yields HOLD_DB_READBACK_REQUIRED. An empty fenced ledger remains absent and a stale fence takes precedence.

The two one-table cases exercise the reason, HOLD, state, empty evidence fields, byte-identical database after inspection, writer refusal, strict-readback failure and precedence of a subsequent fence transfer. The missing-file case also checks that inspection never creates the database.

Next owner is Claude for independent re-review. Evidence sufficient to clear a custody HOLD and authenticated authorization to do so require a separate decision. Root retains custody, integration and canonical vault export. Activation stays on HOLD.

Windows, 2026-12-01 KST. Python 3.10 ran the ledger and writer fence suites with 18 passed, zero skips, exit 0. The Python 3.14.7 seven-suite A1 regression run, including R2, serving anchors, route coverage, LAN leaf rotation and intranet PKI, passed 520 tests, zero skips, exit 0.
