---
doc_id: "HISTORY-A1-PRECEDENCE-20261201"
title: "A1 inspection precedence regression"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T13:29:00+09:00"
source_of_truth: "Git"
---

# A1 inspection precedence regression

Task task_c6b5a14e079a, A1 follow-up requested by Root. Start 13:27 KST on agent/codex/a1-finding7-20261201, derived from the verified A1 source 3988ecd7d06807d2d7abb7304005704008ee54f6. Read INDEX-PROGRESS-001 v1.0.555, WORKBOARD-CODEX-001 v1.0.512, agent-delivery v1.1.0 and core-reliability v1.0.0. Review inputs were 1f458b46 and ea452526. The precedence contract is in [[2026-11-19_FLEET5_A1_Ceremony_Inspection]].

Finding 7 concerns a leaf subject whose planned fingerprint was already recorded. A second observation with the wrong fingerprint must report HOLD_FOREIGN_WRITER. The existing complete-ledger scenarios now assert the inspection state, exact HOLD and absent ceremony log for that case, a same-fingerprint duplicate, an unknown subject and a second key.

Windows, Python 3.14.7. Running `python -m pytest -q tests/core/test_a1_ceremony_ledger.py tests/core/test_a1_writer_fence.py` passed 16 cases with zero skips, exit 0. In an isolated process, reversing the two diagnostic branches in memory caused the wrong-leaf case to fail on HOLD_DUPLICATE_EVIDENCE versus HOLD_FOREIGN_WRITER, exit 1 as expected. The source implementation retains the original precedence.

Python 3.10 independently ran the same 16 cases, exit 0. The previous A1 seven-file regression suite ran on Python 3.14 with 518 passed, zero skips, exit 0. Documentation, ontology, contract bindings, frontend integrity, duplication ratchet and response freshness checks exited 0. The shared vault preview reported 54 pending exports and zero conflicts.

Next owner is Claude for independent re-review. Findings 1 and 9 concern inspection versus strict readback. Findings 2 and 3 concern durable reconciliation and zero-event contradictions. Findings 4 and 6 concern consumer handling of changing diagnostics and exceptions. Finding 5 and authenticated evidence remain with Root custody. Finding 8 concerns the legacy one-table readback label. Root retains integration and canonical vault export. Activation remains HOLD.
