---
doc_id: "HISTORY-IN6-INDEPENDENT-20261201"
title: "IN-6 independent producer review"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-01T13:49:00+09:00"
source_of_truth: "Git"
---

# IN-6 independent producer review

Codex independently tested Claude's producer at 79d5c963761abc8016cf52c89b69b4b035f9e82c under task task_c6b5a14e079a. Review branch agent/codex/in6-independent-20261201 starts at that SHA. Board inputs INDEX-PROGRESS-001 v1.0.558 and WORKBOARD-CODEX-001 v1.0.512. The prior operations producer SHA-256 is 8053cef62e179a05fcdbf6aadb5e875592a84d69cfa51ada8aea83dbe0706774. Candidate SHA-256 is 8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce.

**Verdict.** Accept membership role and account status evidence binding at the reviewed revision. The candidate passed 16/16 cases. The prior producer passed 4/16. The missing-S01 and missing-both cases were the prior producer's only passes for each field. Each candidate non-default agreement propagated to the actual manifest field and to a provenance binding naming both sources. Missing evidence on either side, unequal values, nulls, blanks and non-strings all stopped the candidate.

The independent driver reuses Kimi's unrelated synthetic prerequisites. Its S01 businessUser includes tenant_id, user_id and status. Its S13 permission record uses the eight observed top-level keys, including roleCode, userStatus and projectStatus. Field locations were checked against committed source shapes without recording identity values. The candidate and prior producer each rebuilt the canonical evidence at cutoff 44af9eff71ae45da8171d5831e74bf37096be6b0. Both matched the two existing files byte for byte. Manifest SHA-256 is 331d2aa97ad72e514c416b21de93ad535b5aa001ad5da541084951b79b61e989. Provenance SHA-256 is 09e6e1d66cbbedd82e4f3bbe7cdfc0b2632a8070abf06db77c7b8cb50e854d1d.

**Separate project-status finding.** With S01 and S13 both archived, both producers emit active in projects[0].status and archived in the provenance binding. They also accept S01 archived and S13 active. Claude owns the producer correction and independent re-review precedes any updated claim about project status.

Evidence and command: `python -B docs/vault/30_Development/Evidence/in6-independent-20261201/replay.py . ../operations`. Python 3.14.7, exit 0. The result JSON contains synthetic outputs and hashes only. The operations copy remained untouched. Root owns replacement decisions and operator acceptance.
