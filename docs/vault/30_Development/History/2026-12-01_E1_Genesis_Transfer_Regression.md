---
doc_id: "HISTORY-E1-K3-K4-20261201"
title: "E1 genesis and transfer guard regression"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T12:29:00+09:00"
source_of_truth: "Git"
---

# E1 genesis and transfer guard regression

Codex task task_c6b5a14e079a began at 12:24 KST on integration/all-agents-unified at bdac371d22a32fa208052e2ce7f17a02dee5577f, after PRs 415 and 414. Branch agent/codex/task_c6b5a14e079a. Inputs were INDEX-PROGRESS-001 v1.0.389, WORKBOARD-CODEX-001 v1.0.350, agent-delivery v1.1.0, core-reliability v1.0.0 and independent review 10f36846. The prior run identified K3 and K4 as local Codex follow-ups. A1/G4 retain operator custody and admission ownership.

The E1 PostgreSQL suite now supplies a principal with a matching tenant for the generation 1 and 7 genesis refusal cases. It also exercises the table trigger as a same-tenant writer with update permission and a different session login from the outgoing holder. It checks the refusal, original holder and generation, and empty transfer journal. The authenticated-tenant comparison is redundant under the current composite foreign key and outgoing-login check, as the prior independent reviewer recorded.

Windows, Python 3.14.7, disposable PostgreSQL 18.6 on loopback. The command `python -m pytest -q tests/core/test_e1_reservation.py tests/test_db_integrity_static.py tests/core/test_serving_anchors.py tests/test_route_coverage.py` passed all 78 cases, zero skips, exit 0. The test created and dropped a private database and the disposable cluster stopped. An initial Python 3.10 run failed during collection on StrEnum and the global Python 3.14 lacked pytest. The successful run used the project's existing Python 3.14 virtual environment.

Claude independently ran 78 tests at 31590d49 and accepted K3. K4 required distinct operation IDs for the competing transfers. Both contenders now present different IDs and the same expected holder and generation. The loser must receive the exact stale-holder exception. The sole journal ID must identify the successful contender, and the replay test reuses that persisted ID.

Next card is independent re-review of K4 against the revised delivery. Authenticated A1 bootstrap, production writer privileges, and fleet admission remain under the existing operator HOLD.
