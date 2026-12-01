---
doc_id: "HISTORY-A1-ZERO-CONTRADICTION-20261201"
title: "A1 contradictory zero observation write contract"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T13:38:00+09:00"
source_of_truth: "Git"
---

# A1 contradictory zero observation write contract

Task task_c6b5a14e079a, Codex. Branch agent/codex/a1-zero-contradiction-20261201 starts at the verified A1 source 3988ecd7d06807d2d7abb7304005704008ee54f6, independently of the finding 7 test branch. Start 13:35 KST. Inputs are review 1f458b46 finding 3, completion ea452526, INDEX-PROGRESS-001 v1.0.555, WORKBOARD-CODEX-001 v1.0.512 and [[2026-11-19_FLEET5_A1_Ceremony_Inspection]].

A synthetic zero-key observation and a positive event for the same plan contradict each other. The existing fenced SQLite write transaction serializes their arrival. When zero arrives first, a subsequent event is journaled as a conflict and the caller receives a refusal after commit. When an event arrives first, the zero reference is retained as observed evidence, the accepted event tuples are copied to the conflict journal, and the caller receives a refusal after commit. Previously refused events already reside in that journal. The zero reference records what was reported, including a contradictory report. Inspection of either ordering yields conflicting, HOLD_CUSTODY_UNRESOLVED and no ceremony log. Strict readback rejects it.

Replaying the conflicting operation returns the refusal and preserves one copy of each tuple and observation reference. Existing events and conflicts remain available. Writers on old event/conflict ledgers can create the existing zero-reference table in their transaction. This change supplies no signer, custody adjudication, recovery authorization or hold-clearing operation.

Regression cases cover zero before key and leaf, complete and refused-only evidence before zero, repeated operations, simultaneous arrivals and a journal write failure that rolls back the zero reference. Next owner is Claude for independent review. Root retains signer custody, release policy, integration and canonical vault export.

Windows local evidence, 2026-12-01 KST. Python 3.10 ran the ledger and writer fence suites, 20 passed with zero skips, exit 0. Python 3.14.7 ran those two plus the R2 authority contract, serving anchors, route coverage, LAN leaf rotation and intranet PKI suites, 522 passed with zero skips, exit 0.
