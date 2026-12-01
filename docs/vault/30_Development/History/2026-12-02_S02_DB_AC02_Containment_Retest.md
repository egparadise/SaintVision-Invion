---
doc_id: "HISTORY-S02-DB-AC02-CONTAINMENT-RETEST-20261202"
title: "S02-DB publication containment and credential order retest"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T05:26:16+09:00"
source_of_truth: "Git"
base_sha: "eb492d290ff2207e845329afb4287b189b582d58"
---

## Disposition

Both findings from review 030afb1b close for the local AC-02 collector. Dispatch task_9829fc54f220 independently reviewed executable 2b9dd7a90809e770fe2b9b489b44903c153cedfd and evidence eb492d290ff2207e845329afb4287b189b582d58. Git confirms that the evidence commit directly follows the executable. All four committed evidence files matched both their Git and Windows SHA-256 entries.

| Finding | Disposition and evidence |
|---|---|
| Resolved staging and publication separation | Closed. The CLI validates the supplied and derived file stems. Before database creation or raw collection, the lane resolves staging and publication roots, rejects overlap in either direction, and verifies direct child paths. Publication checks the child paths again. Recursive cleanup rechecks the staging prefix and root separation. Regression cases verified fallback to a disjoint directory, refusal before measurement when no candidate qualified, withholding on failed child resolution, and preservation of existing publication files. |
| Credential removal order | Closed for the configured URI and password representations in the finding. The sanitizer removes whole configured DSNs and their written, decoded and re-encoded password forms before identifier substitution. Parsed JSON keys and values receive a second secret check through redaction, and the final child text must pass the secret and identifier guards. Synthetic regressions covered encoded credentials with an IPv4 endpoint, child JSON and Markdown, and the bundle note. |

## Remaining cleanup observation

In make_staging, an exception from either direct-child validation after a fresh disjoint directory has been allocated bypasses the return of its handle. An independent scratch test injected StagingError at that validation. One empty candidate directory remained, with zero published files. The outer test harness removed it. This is an empty-directory housekeeping issue for Claude. Remove the newly allocated empty directory on rejection without recursively deleting unverified content. It does not change either disposition.

## Verification and acceptance

On Windows 11, CPython 3.14.7 and loopback PostgreSQL 16.2, pytest -q tests/test_collect_s02_acceptance_evidence.py passed all 65 tests with zero skips. These include a measured violation retaining FAIL after a digest or teardown error, unavailable unmeasured or withheld success, and withheld artifacts staying outside published evidence.

A separate canonical CLI invocation returned exit 0 with four passing API clauses, zero RLS violations, five accepted exceptions, zero unmeasured comparisons and no withheld child. The bundle explicitly recorded acceptanceClaim=false. Hosted Backend run 46732212864 completed successfully at the same executable revision.

S02-DB remains dependent on S01-BE and S01-ST. The user/operator gates include real IdP, CA, DNS/endpoint and physical node mTLS/heartbeat (U2–U5). Browser and five-node checks remain separate. Root retains integration.
