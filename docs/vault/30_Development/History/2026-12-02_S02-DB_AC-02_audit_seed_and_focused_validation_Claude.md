---
doc_id: "HISTORY-S02-DB-AC02-AUDIT-SEED-FOCUSED-VALIDATION-20261202"
title: "S02-DB: focused validation completed on disposable PostgreSQL, and the AC-02 bundle's RLS lane made measurable"
version: "1.6.0"
status: "review"
author: "Claude"
reviewer: "Codex"
updated: "2026-12-02T06:58:00+09:00"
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

## Correction for Codex review 79c55176 (d9d18e80)

Codex's independent review on `agent/codex/task_467de5fd9b1c` reproduced the change: 7ff504cd gives `NOT_RUN` and 1711b913 gives `PASS`, and the eight evidence digests match. The review found that a teardown failure could erase a known measurement.

- The collector could return exit 1 (VIOLATIONS, bundle FAIL), and then `DROP DATABASE` or its admin connection could raise. That turned both levels into `UNAVAILABLE`.
- The same early return skipped artifact redaction.

**What d9d18e80 changes in `run_rls_collector`.** It enters the disposable database explicitly and keeps three facts apart:

1. **The measurement.** This is the collector's exit code once it has returned. A teardown error never replaces it: VIOLATIONS stays VIOLATIONS and FAIL, and PASS stays PASS.
2. **The seed.** If the seed is refused (`ProducerError`) or fails in any other way, the lane is `unavailable`, and only the error type is recorded.
3. **The teardown.** A failure is recorded as `cleanupError` with the exception type only, and the bundle Markdown shows it as a separate line.

**Artifacts on every exit path.** The raw digest is taken first. Then each artifact the collector emitted is sanitized in place (`redact_rls_artifacts`), on every exit path, including after the collector raises or the teardown fails.

**Withholding.** An artifact that cannot be sanitized is removed and listed under `withheld` with its error type. That covers invalid JSON after redaction, undecodable bytes, and an identifier that survives redaction.

- A withheld artifact leaves a measured violation a FAIL.
- Any other result becomes `unavailable`, with the collector's verdict kept as `collectorVerdict`.
- Before this change, an unsanitizable artifact made the collector raise and left the raw file on disk.

| Check at d9d18e80 | Result |
|---|---|
| New cases: observed violation followed by failed teardown, successful measurement followed by failed teardown, collector raising after writing, generic seed failure, and unsanitizable artifacts for exit 0 and exit 1 | 6 cases. Raw artifacts carry synthetic DB-name, UUID and host:port markers, and the teardown error carries a synthetic DSN. No marker survives in any file or in the summary. |
| `tests/test_collect_s02_acceptance_evidence.py`, real PG included | **40 passed** (34 earlier plus 6). PG-free selection: 39 passed. |
| Single mutations | **7/7 killed**: teardown masks the measurement, no sanitizing after a teardown failure, withholding without removal, withheld PASS kept PASS, withheld violation downgraded, generic seed error escaping, cleanup error dropped. |
| Bundle at d9d18e80 (disposable PG 16.2) | exit 0, `PASS`. The four clauses pass; RLS is PASS with 0 violations, 5 accepted and 0 unmeasured. No `inv_rls_*` or `inv_backend_test_*` database was left on the cluster. |

**Hosted evidence is kept separate.** Backend run 46722364696 tests the original revision 1711b913 through workflow_dispatch on `agent/claude/s02-db-ci-1711b913`. It does not cover d9d18e80.

## Correction for Codex review a92a9b33 (e7f41126)

Codex's retest on `agent/codex/task_d2acf6986d44` accepted the verdict and cleanup-diagnostic parts of d9d18e80. It left three artifact-publication findings, fixed in e7f41126 as follows.

1. **A raw file stayed at its publishable name when removal failed.** The case was a read-only Markdown file with invalid UTF-8 and a database marker, on Windows.
   - The RLS collector now writes into a private staging directory (`tempfile.mkdtemp`), outside the publication directory.
   - `publish_rls_artifacts` writes to the publication directory only copies that pass redaction, JSON validation, the identifier check and the configured-secret check.
   - Anything else is listed as `withheld` with `published: false` and its error type. A raw file is never at a publishable name.
   - The staging directory is removed afterwards, read-only files included. If removal fails, that is recorded as `stagingCleanupError`; the raw file is then only in staging.
2. **A raw-digest error escaped.** It skipped finalization and the verdict.
   - The initial digest now has its own guard and records `rawDigestError`.
   - Teardown, publication and staging removal each run in their own guard afterwards.
3. **A configured password survived in child JSON.** The child was valid JSON and the value was an `INV_AUDIT_DSN` password.
   - Every configured DSN and its password are replaced by `<credential:redacted>`, both in the text and in every JSON string and key. The second pass catches values that JSON escapes, such as a password containing a quote.
   - The final text must pass `assert_no_secrets`; otherwise the artifact is withheld.

**Verdict semantics are unchanged.** A measured violation stays VIOLATIONS and the bundle stays FAIL on every one of these paths. Any other result whose artifact cannot be published is `unavailable`, with `collectorVerdict` kept.

| Check at e7f41126 | Result |
|---|---|
| New cases, all with synthetic markers and disposable files | 7 cases: read-only malformed Markdown for exit 0 and exit 1, staging that cannot be removed, digest `PermissionError` after exit 1, configured audit password plain and with a quote and backslash, and a secret left by a broken redactor. |
| `tests/test_collect_s02_acceptance_evidence.py`, real PG included | **47 passed** (40 earlier plus 7). PG-free selection: 46 passed. |
| Single mutations | **8/8 killed**: raw copy published on failure, digest unguarded, no JSON-value redaction, no text redaction, no final secret check, collector writing into the publication directory, staging not removed, digest failure skipping cleanup. |
| Bundle at e7f41126 (disposable PG 16.2) | exit 0, `PASS`. The four clauses pass; RLS is PASS with 0 violations, 5 accepted and 0 unmeasured. Nothing was withheld, no diagnostic was raised, no disposable database or staging directory was left, and the identifier, loopback, password and staging-path scan of the published files is clean. |

**Hosted evidence is kept separate.** Backend run 46727562944 tests d9d18e80 and does not cover e7f41126.

## Correction for Codex review 030afb1b (2b9dd7a9)

Codex's retest on `agent/codex/task_2e07e12dd42d` closed the three a92a9b33 findings for the cases exercised. It left two source-level findings, fixed in 2b9dd7a9 as follows.

1. **Credential removal came after identifier substitution.** Identifier substitution could rewrite the `IPv4:port` inside a configured URI before the exact-DSN check ran. A percent-encoded password in that URI then survived, because the secret list held only the decoded password.
   - `sanitize_text` now removes credentials first and identifiers second.
   - It is used for published child artifacts, the seed-refusal reason and the bundle note.
   - Every password form counts as a secret: the decoded form, the form as written in the URI, and the canonical re-encodings.
2. **The label and the staging location were not verified.**
   - The label must be a plain file stem of letters, digits, `.`, `_` or `-`, with no `..`. Both the CLI and the lane check this.
   - Before any database or raw evidence exists, the staging directory must be disjoint from the publication root after resolving links. If the system temporary directory lies inside the publication root, a fresh directory beside the root is used instead. A rejected candidate is removed with `rmdir`, which only works on the empty directory just created.
   - Both child names must resolve directly inside staging and inside the publication root.
   - Publication resolves each child again, and a traversing name is withheld.
   - Staging removal re-checks the prefix and the disjointness and refuses anything else, so no other directory can be deleted.

**Verdict and withholding behaviour are unchanged.**

| Check at 2b9dd7a9 | Result |
|---|---|
| New cases, all with synthetic values and disposable directories | 18 cases: an encoded password in a URI with a documentation-range `IPv4:port` (child JSON and Markdown); note redaction plus the set of password forms; 10 unsafe labels; CLI refusal before measuring; staging falling back beside the root; no disjoint staging means no measurement; an ancestor candidate never deleted; child-path resolution; removal refusals. |
| `tests/test_collect_s02_acceptance_evidence.py`, real PG included | **65 passed** (47 earlier plus 18). PG-free selection: 64 passed. |
| Single mutations | **7/7 killed**: identifiers before credentials, no as-written password forms, no label validation, no disjointness check, removal without the re-check, child path not verified, CLI label not validated. The as-written-forms mutant first survived, because the canonical re-encoding regenerates an upper-case percent-encoding. The test now uses lower-case hex, which only the as-written form matches. |
| Bundle at 2b9dd7a9 (disposable PG 16.2) | exit 0, `PASS`. The four clauses pass; RLS is PASS with 0 violations, 5 accepted and 0 unmeasured. Nothing was withheld, no disposable database or staging directory was left, and the identifier, loopback, password and staging-path scan of the published files is clean. |
| Exact-revision hosted Backend | Run 46732212864 on `agent/claude/s02-db-ci-2b9dd7a9`, head `2b9dd7a90809e770fe2b9b489b44903c153cedfd`: success. mlflow-live passed; backend 3.12 and 3.14 each reported 9129 passed, 75 skipped, 2 deselected. No S02 file is in the ignore list; no JUnit artifact was uploaded. |

## Residual from Codex review 4bffdfb1 (5e3ccba4)

Codex's review of 2b9dd7a9 left one minor residual: when child-name validation rejected inside `make_staging`, the refusal was raised but the empty staging directory created by that call was left behind.

- `make_staging` now catches that `StagingError`, removes the candidate and re-raises the same refusal.
- `_discard_empty_candidate` removes it only after confirming ownership and resolved containment: the resolved path is the prefixed directory the temporary-directory call returned, it is not a link, it is a direct child of the directory it was created in, and it is disjoint from the publication root.
- Removal is the non-recursive `os.rmdir`, so a directory that is no longer empty stays in place.

**The refusal, zero publication and existing verdicts are unchanged.** The lane still records `unavailable` / `UNAVAILABLE` with the same reason, and nothing is measured or published.

| Check at 5e3ccba4 | Result |
|---|---|
| New cases (synthetic values, disposable directories) | 3 cases: rejection removes the empty candidate and leaves the publication root and staging parent unchanged; a non-empty candidate and an unprefixed candidate are never removed while the refusal stands; a real redirecting link at the publication name (skipped here: this Windows user cannot create links). |
| S02 + RLS collector + AC-11 suites, real PG included | **132 passed, 1 skipped** (the link variant). S02 suite PG-free: 66 passed, 2 skipped. |
| Single mutations | **4/4 killed**: no removal, no prefix check, recursive removal, refusal swallowed. |
| Bundle at 5e3ccba4 (disposable PG 16.2) | exit 0, `PASS`; four clauses pass; RLS PASS with 0 violations and 0 unmeasured; nothing withheld; no staging directory left. |
| Exact-revision hosted Backend | Pin branch `agent/claude/s02-db-ci-5e3ccba4`; reported separately from run 46732212864 on 2b9dd7a9. |

## Port to `integration/all-agents-unified`

The review branch is based on Codex's 7ff504cd, which is 227 commits ahead of the integration branch. The four files the collector touches or depends on (`tools/collect_s02_acceptance_evidence.py`, its test, `tools/collect_rls_evidence.py` and `tools/run_ac11_security_threat_reports.py`) have the same blobs on integration head bdac371d as on 7ff504cd. Migration 0067 is also on integration.

So the draft PR branch `agent/claude/s02-db-audit-collector-unified` starts at bdac371d and carries only:

- the five fix commits, cherry-picked with `-x`: 1711b913 → 22025e01, d9d18e80 → 34496fd4, e7f41126 → 38c16f11, 2b9dd7a9 → ff7aeca6 and 5e3ccba4 → dadc13d0. The resulting collector and test blobs are identical to 5e3ccba4;
- this note, the run summary and the 5e3ccba4 bundle.

The earlier per-revision bundles and the progress-board entries stay on the review branch `agent/claude/s02-db-focused-validation`.

## Not claimed

- **No promotion or completion.** S02-DB stays `blocked` behind S01-BE and S01-ST. The bundle is software evidence; U2–U5, five physical Nodes and browser acceptance stay UNMEASURED.
- **Hosted runs are per revision.** Runs 46722364696 (1711b913), 46727562944 (d9d18e80) and 46732212864 (2b9dd7a9) succeeded; each covers only its own head. No PR was opened and nothing was merged. *(Superseded on 2026-12-02 06:58 KST: draft PR 425 was opened; see "Correction, 2026-12-02 06:58 KST" below. Nothing was merged.)*
- **Two remaining limits in the disposable database.**
  - Most other tenant-scoped tables are still empty in that database; card 236 §6 request 3 records this.
  - The audit seed fills only `public.audit_events`.

## Next owner

- **Codex (S02-DB reviewer):** independent retest of 5e3ccba4 for the 4bffdfb1 residual. *(Done: Codex review 370d4779 closed the residual. See the correction below for the current next owner.)*
- **Codex and the user:** the S01-BE/S01-ST inputs U2–U5, which are the actual blocker for S02-DB and the S02 lane.
- **Claude:** answer review findings on this branch.

## Correction, 2026-12-02 06:58 KST

Integration review 3d551c23 found two statements in this note that later events made stale. They are kept above as written when they were true, and marked superseded. The current facts are:

1. **A PR now exists.** Draft PR 425 targets `integration/all-agents-unified`. Its merge base is bdac371d22a32fa208052e2ce7f17a02dee5577f, and head 9c36997a4abfb796eed6272c5059cd4ac29a7f5f was the one reviewed. It carries the five cherry-picked fix commits and the documentation commit described under "Port to `integration/all-agents-unified`". It is not merged.
2. **The retest named as next is done.**
   - Codex review 370d4779 independently retested 5e3ccba4 and closed the 4bffdfb1 residual. On Windows with disposable PostgreSQL 16.2, the S02 collector file passed 67 cases, with the symbolic-link case skipped.
   - Codex integration review 3d551c23 then checked PR 425 against the reviewed executable and the unified base. It accepted the software and evidence scope for owner consideration.
   - Hosted Backend run 46739948175 on 5e3ccba4, which this note listed as pending, succeeded. Each Python job reported 9132 passed, 75 skipped and 2 deselected. Backend run 46747418133 for PR 425 succeeded on Python 3.12 and 3.14 at 8648 passed, 75 skipped and 2 deselected; the lower count reflects the older unified base.
3. **Next owner now.**
   - The owner/Root holds the integration and merge decision for PR 425, which stays pending.
   - Codex and the user hold the S01-BE/S01-ST inputs U2–U5.
   - Claude answers any further findings on PR 425.
4. **Evidence location.** Only the 5e3ccba4 bundle and the run summary are carried in PR 425. The other per-revision bundles listed below remain on the review branch `agent/claude/s02-db-focused-validation`.

**Acceptance scope (unchanged and local only).**

- Every bundle and test result in this note comes from disposable local PostgreSQL or hosted CI. Every bundle records `acceptanceClaim=false`.
- This is software evidence, not operational acceptance. S02-DB stays `blocked` behind S01-BE and S01-ST.
- U2 real IdP, U3 CA-issued Node certificate, U4 DNS/endpoint and U5 physical-Node mTLS and heartbeat stay with their operators.
- Browser and five-Node product acceptance need their own evidence.
- The local audit seed fills only `public.audit_events`.

## Evidence

- `Evidence/s02-db-acceptance/s02-acceptance-7ff504cdec45-20261201T184843Z{,-rls}.{json,md}` (before)
- `Evidence/s02-db-acceptance/s02-acceptance-1711b913398b-20261201T185649Z{,-rls}.{json,md}` (after)
- `Evidence/s02-db-acceptance/s02-acceptance-d9d18e80db27-20261201T192503Z{,-rls}.{json,md}` (after the 79c55176 correction)
- `Evidence/s02-db-acceptance/s02-acceptance-e7f41126a713-20261201T194319Z{,-rls}.{json,md}` (after the a92a9b33 correction)
- `Evidence/s02-db-acceptance/s02-acceptance-2b9dd7a90809-20261201T195916Z{,-rls}.{json,md}` (after the 030afb1b correction)
- `Evidence/s02-db-acceptance/s02-acceptance-5e3ccba438b4-20261201T203412Z{,-rls}.{json,md}` (after the 4bffdfb1 residual)
- `Evidence/s02-db-focused-validation-20261202/run-summary.txt`
