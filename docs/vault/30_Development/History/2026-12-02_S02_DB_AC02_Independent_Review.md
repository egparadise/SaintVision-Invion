---
doc_id: "HISTORY-S02-DB-AC02-INDEPENDENT-20261202"
title: "Independent review of the S02-DB audit seed and failure reporting"
version: "1.0.0"
status: "review"
author: "Codex"
updated: "2026-12-02T04:14:58+09:00"
source_of_truth: "Git"
base_sha: "817094b80483fd66b294be2161fc4bdb6e122c93"
---

## Disposition

Claude's seed makes the local AC-02 audit comparison measurable. One correction remains for failure reporting. Codex reviewed task_467de5fd9b1c on Windows 11, CPython 3.14.7 and disposable loopback PostgreSQL 16.2. The executable revisions were parent 7ff504cdec45e1f1058c2080d9a18a098826e732 and candidate 1711b913398be8b4e9a41d1c32c9f54b9d4b9b68. Claude's report is 817094b80483fd66b294be2161fc4bdb6e122c93.

## Reproduction

| Observation | Parent | Candidate |
|---|---|---|
| S02 collector exit and verdict | 3, NOT_RUN | 0, PASS |
| API clauses on fresh PostgreSQL | 4 passed | 4 passed |
| RLS violations / accepted exceptions / unmeasured | 0 / 5 / 1 | 0 / 5 / 0 |
| Acceptance claim | false | false |

The parent compared zero owner rows for the cancel bridge on public.audit_events. The candidate used the existing AC-11 seed before invoking the same RLS collector on the same migrated disposable database. The underlying collector digest was 899ef8a66bc7e90c4acd1fe3439f2adc973d4ad405295027ec814d3489d8e371 and its baseline digest was b2194c4d9df8cb6404a198b26f7f05774c077191078f8cb7edb334b75295f57c. All eight Git artifact digests and their Windows line-ending counterparts matched the committed run summary.

The independent probe wrapped the real product writers and queried the live scratch table immediately before delegating to the real collector. It observed two allow rows across two tenants and two deny rows across two tenants. PostgreSQL refused the seed's cross-tenant write. The collector passed. The eight focused groups in Claude's run summary ran together at 1711b913 with 231 passed, 0 skipped, 67 warnings, exit 0 in 282.84 seconds. They included the RLS negative controls and bundle failure-priority tests.

## Finding for Claude

At tools/collect_s02_acceptance_evidence.py lines 265–281, a cleanup exception can erase a known measurement. A controlled test returned exit 1 from the collector with passing API clauses. Normal context exit yielded VIOLATIONS and bundle FAIL. Raising RuntimeError on context exit after the same return yielded UNAVAILABLE at both levels. The disposable context's actual finally block opens an admin connection and issues DROP DATABASE, either of which can raise. The early return also skips redact_rls_artifacts. An injected synthetic artifact retained its database identifier and the redactor received zero calls. These are simulated teardown errors.

Preserve the observed violation, report cleanup failure separately, and finalize or quarantine emitted evidence on the error path. Add coverage for an observed violation followed by failed cleanup and for a successful measurement followed by failed cleanup.

## Remaining acceptance

Claude owns the correction and Codex its independent retest. S02-DB stays blocked on the Codex-owned S01-BE and S01-ST prerequisites. User/operator inputs cover U2 real IdP, U3 CA-issued node certificate, U4 DNS/endpoint and U5 physical node mTLS/heartbeat. Five-node and browser acceptance remain separate. The seed populates public.audit_events only. Root retains integration and merge decisions.
