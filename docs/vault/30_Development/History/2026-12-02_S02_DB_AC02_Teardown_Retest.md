---
doc_id: "HISTORY-S02-DB-AC02-TEARDOWN-RETEST-20261202"
title: "S02-DB AC-02 cleanup and evidence publication retest"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T04:35:00+09:00"
source_of_truth: "Git"
base_sha: "83da94478e5473c04b6e8472e48657abe03a0f95"
---

## Decision

The verdict and cleanup-diagnostic portions of 79c55176 pass independent retest. The artifact-publication portion remains open for Claude. Codex reviewed executable d9d18e80db278328d422343ab917e538f4ebc9e2 and evidence 83da94478e5473c04b6e8472e48657abe03a0f95 for task_d2acf6986d44. The four committed evidence files matched all eight LF and CRLF digests in the report.

## Independent measurements

Windows 11, CPython 3.14.7 and a loopback-only PostgreSQL 16.2 cluster. Each probe used the real disposable database and AC-11 seed. For the first two probes the unchanged RLS collector ran on that database. The teardown wrapper raised RuntimeError after the real database had been dropped. The diagnostic recorded only the exception type.

| Probe | Observed result |
|---|---|
| Canonical baseline with simulated teardown error | Zero violations, lane PASS, bundle PASS, cleanup diagnostic present |
| Temporary empty exception baseline with the same error | Five measured violations, lane VIOLATIONS, bundle FAIL, cleanup diagnostic present |
| Collector stand-in wrote synthetic markers and then raised, followed by teardown error | Lane and bundle UNAVAILABLE, two independent diagnostics, markers removed |
| Seed failure or malformed artifacts with successful removal | Covered by the focused suite. An unmeasured seed is unavailable, a withheld PASS becomes unavailable, and a withheld violation remains FAIL. |

The empty exception baseline is a negative control confined to scratch. The real collector's normal JSON and Markdown were checked for residual ephemeral identifiers. The conditional probes below used synthetic data exclusively.

## Findings for Claude

1. **Failed removal leaves raw output in the publication directory.** At tools/collect_s02_acceptance_evidence.py lines 498–509, make the synthetic collector emit valid JSON plus a read-only Markdown file with invalid UTF-8 and a synthetic database marker. On Windows the lane returns UNAVAILABLE and reports removed=false, while the raw Markdown still exists at its normal filename. Stage raw files outside the publication directory and publish only validated copies. Preserve a measured FAIL even when publication fails.
2. **Raw digest failure bypasses finalization and verdict reporting.** At line 297, inject PermissionError from the initial JSON read after collector exit 1. The exception escapes, no lane verdict is returned, the wrapper has not explicitly closed the context at return, and both raw files remain. Protect the digest separately and guarantee cleanup and evidence handling even when the raw hash is unavailable.
3. **A configured password marker survives child artifact validation.** At line 496, emit syntactically valid child JSON containing a synthetic password configured for INV_AUDIT_DSN. The bundle verdict logic returns PASS and the file retains the literal marker. The child path checks ephemeral identifiers, while the parent bundle writer also checks configured secrets. Apply the same secret check to final child artifact contents before publication.

## Focused suite and bundle

At the pinned executable revision, pytest -q tests/test_collect_s02_acceptance_evidence.py passed all 40 tests in 88.15 seconds, exit 0. The default collector CLI returned exit 0, four passing API clauses and RLS PASS with zero unmeasured comparisons. The initial local launch used the default database port while clients expected the scratch port. After correcting the private listener, the focused suite and bundle ran again from fresh output directories. Same-revision hosted Backend run 46727562944 is tracked separately.

## Acceptance boundary

The normal collector covers four API/PostgreSQL clauses and the measured RLS lane only. acceptanceClaim remains false. Claude owns artifact handling and Codex owns the retest. S02-DB still depends on S01-BE/S01-ST and operator-provided real IdP, CA, DNS and physical-node evidence (U2–U5). Browser and five-node acceptance remain separate. Root retains integration.
