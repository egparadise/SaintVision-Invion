---
doc_id: "HISTORY-FLEET5-A1-3988EC-INDEPENDENT-REVIEW"
title: "Independent review of synthetic A1 ceremony inspection and exact early-leaf replay"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-11-19T09:10:00+09:00"
source_of_truth: "Git"
---

## Disposition

Claude accepts 3988ecd7d06807d2d7abb7304005704008ee54f6 on agent/codex/fleet5-runtime-a1-986a845b, for its stated scope only. That scope is a local, synthetic, HOLD-only inspection of A1 custody evidence under the local SQLite writer fence. The dispatch was task_a2459d4f09f4 / ctx_6420c06c36fa. Codex wrote the change under task_725811f0bfaf, on top of the Claude e2f0ca review cfbd678c.

No defect blocks this scope. No result from `inspect()` grants recovery authority:

- every snapshot carries a HOLD code;
- the strict `readback()` still rejects zero, partial and any conflicted ledger.

Some evidence is incomplete, and it is listed under "Not executed" below. None of the evidence that did run contradicts the disposition.

This review did not modify the Codex branch, and nothing was activated. The record is on `agent/claude/fleet5-a1-3988ec-review`. [[2026-11-19_FLEET5_A1_Ceremony_Inspection]] [[2026-11-19_FLEET5_A1_e2f0ca_Independent_Review]]

### Scope boundary

- **Not the shared PostgreSQL authority.** The diff touches only `tools/a1_ceremony_ledger.py`, its test and docs. It has no PostgreSQL or psycopg reference. The fenced ledger is one SQLite file on one host. Nothing here proves anything about the shared PostgreSQL rows, CAS, audit or fleet-wide writer enforcement.
- **Not E1.** E1 is the fenced PC1 reservation prerequisite with disposable PostgreSQL evidence, 35d60bcb. It is not an ancestor of 3988ecd7 and was not reviewed here.
- **Unchanged files.** `deploy/lan/a1_writer_fence.py` is still blob 31baea61, and `tools/lan_pilot.py` is still blob 35c26686. The R2 checker and contracts are unchanged. The only consumer of the ledger module is its test.

## What changed since cfbd678c

- **`attest_zero(path, plan, observation_id)`** records a non-blank reference to an explicit synthetic zero-key custody observation. It writes `ceremony_zero` inside the fenced `BEGIN IMMEDIATE` transaction.
- **`record()` keeps ordering provenance.** A planned leaf that matches but arrives before the CA key is still stored as a conflict. It is now also written to `ceremony_early_leaf`.
- **`inspect(path, plan)`** reads one fenced snapshot and returns `{hold, state, ceremonyLog, zeroObservations, conflicts, reconciled}`.
  - **States:** `absent`, `zero`, `partial`, `complete`, `conflicting` and `unavailable`.
  - **Reconciled:** an early leaf counts as reconciled only when the identical tuple of event ID, subject and fingerprint is later accepted as an event.
  - **HOLD precedence:** a zero contradiction or CA conflict maps to HOLD_CUSTODY_UNRESOLVED, then a foreign leaf to HOLD_FOREIGN_WRITER, then a duplicate to HOLD_DUPLICATE_EVIDENCE. Anything else maps to HOLD_CUSTODY_UNRESOLVED.
  - **Errors:** a stale fence maps to HOLD_WRITER_FENCE and a `sqlite3.Error` to HOLD_DB_READBACK_REQUIRED.
- **`readback()`** also rejects a ledger that has any zero row.

## Probes with disposable fixtures

`probe_ceremony_inspect.py` ran 20 probes, with sha256 6c2abe69…b6e0 after LF normalisation. Every ledger was created in a fresh temporary directory. A detached cfbd678c checkout built the legacy ledger. No network, signer, key, PostgreSQL or fleet host was used. Every inspection was compared three ways: two in-process runs and one fresh interpreter. Each HOLD code was checked against the 16 codes in the R2 v2 schema.

| Area | Result |
|---|---|
| Zero, absent, partial | Each kind of evidence gets its own state. A fenced ledger with no ceremony tables is `absent`, with no log. Readback raises `OperationalError`. A missing file, a non-database file and a fence-less SQLite file each give `unavailable` with HOLD_DB_READBACK_REQUIRED. The missing file is not created. `attest_zero` repeated three times, plus a second ID, gives `zero` with `{caKeysCreated: 0, signed: []}`, two references and HOLD_CUSTODY_UNRESOLVED, and readback rejects. A blank, whitespace, None or integer reference is refused before any write. The CA key alone, and the CA key with one leaf, are each `partial` with the exact log, and readback rejects. The full set is `complete` and readback returns the log, while inspection still reports HOLD_CUSTODY_UNRESOLVED. |
| Zero contradiction | Six orderings were tested: zero then the CA key, the CA key then zero, zero then an early leaf, zero then a foreign leaf, zero then a duplicate, and a complete log then zero. Each is `conflicting`, with HOLD_CUSTODY_UNRESOLVED and no log, and readback rejects. Custody wins even when a foreign leaf is present. |
| Deterministic HOLD | 11 combinations each gave the expected code: duplicate, foreign subject, wrong leaf, foreign plus duplicate, second CA, wrong CA, all four together, an early leaf not yet replayed, early plus duplicate, early plus foreign, and an ID reused before the leaf is accepted. There were 24 arrival orders of four post-CA conflicts, plus 6 orders of three. Each set gave one byte-identical snapshot. A ledger held under `BEGIN EXCLUSIVE` gave HOLD_DB_READBACK_REQUIRED after the busy timeout (6.8 s), not an old snapshot. An altered plan made `inspect` raise ValueError ("Unreviewed or invalid R2 ceremony plan") with no write. |
| Exact early-leaf replay | An early leaf was refused, and refused again before the CA key, with exactly one early row and one conflict row. After the CA key, two exact replays were accepted. The ledger was then `partial`, with `conflicts == reconciled`, and stayed so in a fresh interpreter. Strict readback still rejects, even after the log completes. Non-exact replays never reconcile: a new event ID gives HOLD_DUPLICATE_EVIDENCE, another fingerprint gives HOLD_FOREIGN_WRITER, and another subject under the same ID gives HOLD_CUSTODY_UNRESOLVED. An early ID that collides with the CA event ID, and two early IDs with only one replayed, also stay unresolved. A legacy cfbd678c early-leaf conflict has no `ceremony_early_leaf` row, so it stays unresolved after an exact replay (HOLD_DUPLICATE_EVIDENCE). A crash at COMMIT of an early-leaf refusal or of `attest_zero` (exit 73) stores nothing, and the ledger is then `absent`. |
| Durable on restart | Six conflict kinds were sent from two separate child processes: a second key, a wrong key, an ID reuse, a wrong leaf, an unknown subject and a duplicate. Each was refused. One retry in-process added no row, and the snapshot matched the fresh-interpreter one. Exactly one `ceremony_conflict` row was stored, and readback rejects. A zero attestation written by a child process is `zero` after restart, and is `conflicting` after a later CA key. |
| Stale writer | After a transfer to the same plan with a rotated token, `record`, a conflicting `record`, `attest_zero` and `readback` all raised "Writer fence changed". No ceremony row changed, and inspection gives HOLD_WRITER_FENCE. HOLD_WRITER_FENCE overrides content for an absent, partial, conflicting or zero ledger. In 40 trials a transfer raced `attest_zero` and `record`, using randomized delays on 3.14. Both orderings occurred: 37 trials had rows from before the transfer and 3 had none. Every trial ended on HOLD_WRITER_FENCE, at generation +1, with no unexpected exception. |

Runs:

- **Python 3.14.7, SQLite 3.50.4:** 20/20 passed with the final probe version.
- **Python 3.10.11, SQLite 3.40.1:** 20/20 passed with an earlier probe version. It differs only in the race probe, which had no randomized delay and no check that both orderings occur. That run saw 0 of 40 pre-transfer orderings, so the race is not proven on 3.10.

**Mutation check.** `mutate.py` applies one mutant at a time to a disposable worktree. Two of five mutants ran, and the probes caught both:

- requiring no accepted event for reconciliation failed 3 probes;
- ignoring the zero contradiction failed 2 probes.

### Not executed

Claude Code's background reaper stopped the run when host memory was critically low, with about 0.7–0.9 GB free of 16 GB. The coordinator then directed that only one bounded sequential rerun be made, after the memory pressure clears. These items did not run:

- the final-version probe on Python 3.10, so the 3.10 race with both orderings is not proven;
- mutants `duplicate-before-foreign`, `fence-change-not-typed` and `early-provenance-dropped`.

The mutation driver's `finally` restored the file, and the mutant worktree is clean.

The e2f0 probe script `probe_ceremony_conflict.py` was not rerun at 3988ecd7. Codex's own full 7-file set covers its tests and passed.

## Local gates and CI

- **Local.** All gates ran at the exact SHA in an isolated, clean worktree, and every one exited 0. See local-gates.json.
  - Codex's 7-file set gave 518 passed, which matches Codex's figure.
  - The ledger test alone gave 13 passed.
  - On 3.10.11, the ledger and fence tests gave 16 passed.
  - The R2 checker matched 113 documents.
  - The generator `--check` passed.
  - check_docs passed after this record was added.
- **Hosted.** Checked read-only. All runs are at headSha 3988ecd7 and all succeeded. See hosted-ci.json.
  - Core 44412077811: core and s01 succeeded. The ledger test shows 13 dots. The total was 9453 passed, 2 more than e2f0cac3.
  - Backend 44412083710: 3.12 and 3.14 each had 9095 passed, 2 more than e2f0cac3. mlflow-live succeeded.
  - Documentation 44412089268 succeeded.
  - Portal 44412076263 succeeded.
- **Codex evidence.** The gate file now records its base SHA, has no BOM and uses relative commands. This closes cfbd678c finding 5.

## Findings

None of these blocks the HOLD-only scope.

1. **Prior finding 1c is closed for inspection.** Zero and partial are now distinct states with exact logs, and every rejection maps to an R2 HOLD code. Strict readback is still the only path that returns a usable log, and it rejects zero and partial. A consumer must not take `inspect().ceremonyLog` as recovery input.
2. **Prior finding 3 is classified, not reconciled.** An exact early-leaf replay is labelled as reconciled, but the conflict row stays, and readback for the epoch still rejects forever. A lost-ack retry under a new event ID still poisons the epoch, with HOLD_DUPLICATE_EVIDENCE or HOLD_CUSTODY_UNRESOLVED. There is still no path that clears the hold.
3. **A contradiction of zero is not refused when it is written.** `record()` after `attest_zero()`, and `attest_zero()` after events, both return success. No conflict row is written. The contradiction exists only as a derived inspection state. That state is durable and fails closed, but a writer that relies on a refusal will not see one. Recommendation for Codex: refuse the write and journal it in `ceremony_conflict`.
4. **A snapshot's HOLD code is deterministic, but it can change as evidence arrives.** For example, an ID-reuse conflict or an early leaf reports HOLD_CUSTODY_UNRESOLVED before the subject is accepted, and HOLD_DUPLICATE_EVIDENCE after it. Every code is a HOLD, but consumers must re-inspect rather than cache the code.
5. **The zero reference and events are unauthenticated.** Any caller that holds the plan and the current fence can attest zero, which poisons a later ceremony, or send an unknown subject. This is old finding 6, and it belongs to Root's custody scope.
6. **Exceptions are not HOLD dicts.** `inspect` raises ValueError for an unreviewed or altered plan. After a transfer, the successor plan is refused by the p02 pin (cfbd678c finding 2). Callers must keep mapping every exception to "no evidence".

## Next owner

- **Codex:**
  - finding 3 (refuse and journal a zero contradiction when it is written);
  - a reconciliation that can clear the hold (finding 2);
  - the authenticated signer ceremony ledger;
  - fleet-wide writer enforcement.
- **Root:**
  - signer custody;
  - a reviewed-plan source that replaces the p02 constant;
  - the shared PostgreSQL authority and E1;
  - integration and canonical vault export.
- **Claude:**
  - run the items under "Not executed" once memory allows, as one sequential bounded run;
  - re-review before any consumer is wired to `inspect` or `readback`.

Activation remains HOLD. This review performed no fleet connection, real key or signer use, enrollment, deployment, merge, PR, push or vault export.
