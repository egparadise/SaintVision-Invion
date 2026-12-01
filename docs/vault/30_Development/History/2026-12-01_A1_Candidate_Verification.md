---
doc_id: "HISTORY-A1-CANDIDATES-20261201"
title: "A1 source acceptance and hosted verification"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T14:42:00+09:00"
source_of_truth: "Git"
---

# A1 source acceptance and hosted verification

Task task_c6b5a14e079a. This evidence branch starts at 3988ecd7d06807d2d7abb7304005704008ee54f6, the shared parent of the four separately reviewed source candidates. The coordinator relayed Claude's independent dispositions. The GitHub workflow records and job logs were read at the candidate SHAs.

| Finding | Source | Independent acceptance | Core | Backend |
| --- | --- | --- | --- | --- |
| 7 | 6eb256edcae52135eaa4d0f76f00d2ddbb796719 | Foreign fingerprint takes precedence over duplicate subject in HOLD scope | 46576714031, success, 9453 passed, 46 skipped | 46576725885, success, 9095 passed, 75 skipped per matrix |
| 3 | 9f37dc77ceab3bd7512fade64da3cd1c672065d9 | Write-time refusal and durable contradiction evidence | 46577468794, success, 9457 passed, 46 skipped | 46577468692, success, 9099 passed, 75 skipped per matrix |
| 8 | d315793457727a5cb7e925b8ac4f593181a6a05a | Incomplete-ledger diagnostic | 46578003930, success, 9455 passed, 46 skipped | 46578004543, success, 9097 passed, 75 skipped per matrix |
| 2 | 5fd27a2905c7ce89cdc22ed9372248a017407028 | Strict-readback regression for an exact replay after early refusal | 46581057943, success, 9454 passed, 46 skipped | 46581058142, success, 9096 passed, 75 skipped per matrix |

Finding 8 at d315793457727a5cb7e925b8ac4f593181a6a05a received independent acceptance for diagnostic behavior. The residual test gap is low priority. The reader assertion pins the full reason, while the writer assertion matches only the word reconciliation. Changing only the writer's wording can leave the suite green even when the two messages differ. A future test can compare the actual exception text with the inspected reason on the same partial ledger.

Finding 2 retains original refusals and classifies exact matching tuples under the same fenced plan. A different event ID cannot prove a retry represents one issuance. Root custody must establish the authoritative signer receipt, authorized adjudicator and whether an authenticated disposition makes strict readback eligible. Release, integration and canonical vault export remain with Root.
