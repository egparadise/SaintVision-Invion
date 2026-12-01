---
doc_id: "HISTORY-S02-DB-AC02-AUDIT-SEED-FOCUSED-VALIDATION-20261202"
title: "S02-DB: focused validation completed on disposable PostgreSQL, and the AC-02 bundle's RLS lane made measurable"
version: "1.0.0"
status: "review"
author: "Claude"
reviewer: "Codex"
updated: "2026-12-02T04:10:00+09:00"
source_of_truth: "Git"
base_sha: "7ff504cd"
---

## Outcome

Gemini named S02-DB as a Claude-owned dependency of S02-FE. Dispatch task_67af671065e7 asked for the next eligible DB step on a review branch, or the exact blocker.

**Registry state.** The registry is v1.0.1, identical on every current branch at ad0132b3.

- `S02-DB` is owned by Claude, reviewed by Codex, and is `blocked`. It depends on `S01-FE` (done), `S01-DB` (done), and `S01-BE` and `S01-ST`, which are owned by Codex and are `blocked`.
- Those two wait for the user and live-environment inputs U2–U5: a real IdP issuer and JWKS, a real CA, DNS, and physical Node mTLS and heartbeat. [[2026-10-28_13-20-11_KST_작업상태_선행조건_정본화_Codex]]
- In the registry, `S02-FE` depends only on the four S01 cards. The S02-DB dependency is `S03-FE`'s.
- So S02-DB cannot be promoted, and this work does not change the registry.

**The step that was eligible.** It was Claude's own open validation item from the 2026-10-28 review slice: the focused Node output and chunk suite was `not run / environment blocked` because of a compiled-wheel ABI mismatch. [[2026-10-28_13-16-21_KST_S02-DB_review_slice_Claude]] That suite now runs in a dependency-complete CPython 3.14.7 environment. The S02 real-PostgreSQL files ran against a disposable PostgreSQL 16.2 cluster.

**A real gap, now fixed.** That run showed that the AC-02 evidence bundle could never measure its RLS lane:

- The bundle ran `collect_rls_evidence.py --disposable`, whose database has no audit rows.
- So the `inv_cancel_bridge_owner` / `public.audit_events` identity comparison covered zero rows. The collector correctly reports that as UNMEASURED (card 225), which made every bundle `NOT_RUN`.

## What changed (1711b913, branch `agent/claude/s02-db-focused-validation`)

The reason card 225 left the shared fixture empty was the undecided `inv_audit_reader` exceptions. [[2026-10-02_13-11-22_KST_Card225_RLS_E4_measurable_Claude]] That reason is gone: card 268 and migration `0067_audit_reader_revoke` retired the reader and revoked its access. [[2026-10-03_17-58-55_KST_Card268_audit_reader_disposition_removal_Codex]]

`tools/collect_s02_acceptance_evidence.py` now composes the existing pieces in this order:

1. the RLS collector's own `disposable_database` (migrated, two tenants with a project each, dropped on exit);
2. the AC-11 producer's `seed_audit_rows`, which writes two rows per tenant through the product's audit writers as `inv_app`, proves a cross-tenant write is refused by the policy, and has the owner count the rows (card 236); [[2026-10-02_20-41-14_KST_Card236_RLS_audit_seed_Claude]]
3. the unchanged collector CLI on that database.

**Failure handling.** A refused seed or an unavailable database makes the RLS lane `unavailable`, and the bundle then cannot pass. A refusal message passes through the bundle's placeholder redaction.

**Seed record.** The bundle records the seed's table, role, tenant count, rows per tenant and whether the cross-tenant write was refused.

**Unchanged.** `tools/collect_rls_evidence.py`, `tools/rls-boundary-baseline.json` and `tools/run_ac11_security_threat_reports.py` are unchanged. Their blobs still equal the AC-11 `RLS_FILES` pins (bd14e3d7, a6b86004). No privilege, role, baseline entry or product code changed.

## Checks

These ran on a disposable PostgreSQL 16.2 cluster, which matches the `postgres:16` used by CI. It used portable binaries in the session scratchpad, was bound to loopback, and used the superuser and database names from `backend.yml`. CPython was 3.14.7 with the core and test requirements installed. Docker was not started, so no LAN pilot container was touched.

| Check | Result |
|---|---|
| `tests/core/test_node_output.py` + `tests/core/test_node_chunk.py` + `tests/test_units.py`, unchanged | **32 passed**: the 10-28 environment block is closed. |
| `tests/test_migrations.py`, `tests/test_database.py`, `tests/test_audit_events_isolation.py`, `tests/test_collect_rls_evidence.py` (real PG) | 27, 22, 18 and 33 passed |
| `tests/test_api.py`; `tests/test_run_ac11_security_threat_reports.py` (real PG) | 33 passed; 32 passed |
| `tests/test_collect_s02_acceptance_evidence.py` at 1711b913 (real PG included) | **34 passed** (31 existing plus 3 new) |
| Bundle at 7ff504cd (before) | exit 3, `NOT_RUN`. The four AC-02 clauses pass; RLS is UNMEASURED with 1 unmeasured pair. |
| Bundle at 1711b913 (after) | exit 0, **`PASS`**. The four clauses pass; RLS is PASS with 0 violations, 5 accepted and 0 unmeasured. `acceptanceClaim` is false. |
| Single mutations against the new tests | **4/4 killed**: seed skipped, refused seed ignored, measurement before seed, and the bare `--disposable` path restored. |

**Tests added.**

- The seed runs on the same disposable database before the measurement, and the CLI gets `--dsn` and `--tenant`, never `--disposable`.
- A refused seed is unavailable and is never measured.
- A database failure records only the error type.
- The real-PG case now asserts the seed and the owner-verified identity over two rows.

**Environment artifact, not a defect.** The first real-PG collector run refused to write. The cause was that `provenance.interpreter` contained the session UUID from the scratch venv path. The re-run used a UUID-free junction to the same venv.

## Not claimed

- **No promotion or completion.** S02-DB stays `blocked` behind S01-BE and S01-ST. The bundle is software evidence; U2–U5, five physical Nodes and browser acceptance stay UNMEASURED.
- **No hosted run yet.** The hosted Backend lane has not run 1711b913 yet. No PR was opened and nothing was merged.
- **Two remaining limits in the disposable database.**
  - Most other tenant-scoped tables are still empty in that database; card 236 §6 request 3 records this.
  - The audit seed fills only `public.audit_events`.

## Next owner

- **Codex (S02-DB reviewer):** independent review of 1711b913, and same-SHA hosted Backend evidence if the coordinator opens a PR.
- **Codex and the user:** the S01-BE/S01-ST inputs U2–U5, which are the actual blocker for S02-DB and the S02 lane.
- **Claude:** answer review findings on this branch.

## Evidence

- `Evidence/s02-db-acceptance/s02-acceptance-7ff504cdec45-20261201T184843Z{,-rls}.{json,md}` (before)
- `Evidence/s02-db-acceptance/s02-acceptance-1711b913398b-20261201T185649Z{,-rls}.{json,md}` (after)
- `Evidence/s02-db-focused-validation-20261202/run-summary.txt`
