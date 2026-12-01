---
doc_id: "HISTORY-FLEET5-A1-3988EC-REVIEW-COMPLETION"
title: "Completion of the 3988ecd7 independent review and a second replication"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-01T13:20:00+09:00"
source_of_truth: "Git"
---

## Disposition

The disposition of review 1f458b46 stands. Claude accepts 3988ecd7d06807d2d7abb7304005704008ee54f6 on agent/codex/fleet5-runtime-a1-986a845b for its stated scope only: a local, synthetic, HOLD-only inspection of A1 custody evidence under the local SQLite writer fence. No defect blocks this scope. No `inspect()` result grants recovery authority, and strict `readback()` still rejects zero, partial and any conflicted ledger.

This note completes the items that 1f458b46 recorded under "Not executed" and adds an independent second replication. It does not modify 1f458b46, which remains the primary record. The dispatches were task_fc5def731b94 / ctx_8269cc58fba3 (replication) and task_0e33db2a2535 / ctx_bdfa250f7a95 (completion and this record). The record is on `agent/claude/fleet5-a1-3988ec-review-completion`, whose parent is 1f458b46. [[2026-11-19_FLEET5_A1_3988ec_Independent_Review]] [[2026-11-19_FLEET5_A1_Ceremony_Inspection]]

**Correction.** The replication report sent to the coordinator on 2026-12-01 said that 3988ecd7 had no review. That was wrong. The remote branch list was checked, but the local branch `agent/claude/fleet5-a1-3988ec-review` (1f458b46), which had not been pushed, was not. The verdicts and findings of that report are consistent with 1f458b46 and are folded in here.

### Scope boundary

Unchanged from 1f458b46. Only the local SQLite fence and `tools/a1_ceremony_ledger.py` were exercised. The shared PostgreSQL authority, E1, real keys, the signer and fleet hosts were outside this run.

## Items completed from 1f458b46 "Not executed"

Host memory had recovered to about 2.2 GB free of 15.8 GB. As the earlier coordinator direction required, one bounded sequential run was made. Exact-SHA detached worktrees of 3988ecd7 and cfbd678c (legacy) were created in the reviewer scratchpad. The 1f458b46 probe and driver were used unchanged: `probe_ceremony_inspect.py` has LF sha256 6c2abe69…b6e0, identical to 1f458b46.

| Item | Result |
|---|---|
| Final-version probe on Python 3.10.11 / SQLite 3.40.1 | 20/20 passed, exit 0. The candidate and legacy SHAs are bound in the result. The race probe hit both orderings: of 40 trials, 36 had rows from before the transfer and 4 had none, and every trial ended on HOLD_WRITER_FENCE. The 3.10 race is now proven. See probe-result-py310.json. |
| Mutant `fence-change-not-typed` | Killed. 17/20 passed, and 3 probes failed. |
| Mutant `early-provenance-dropped` | Killed. 17/20 passed, and 3 probes failed. |
| Mutant `duplicate-before-foreign` | **Survived**, 20/20. See finding 7. |

`mutate_remaining.py` is the 1f458b46 `mutate.py` with only the two mutants already run removed. It ran under Python 3.14.7, the same interpreter as the original mutants. Its `finally` block restored the file, and `git status` in the mutant worktree was clean afterwards. See mutation-remaining.json. All five defined mutants have now run: four were killed and one survived.

`duplicate-before-foreign` swaps the order of the foreign and duplicate checks in the HOLD mapping. `dup_vs_foreign.py` shows that the mutant is not equivalent. The case is a fully accepted CA key and leaf, followed by a different fingerprint for the same, already accepted subject. The original returns `conflicting` / HOLD_FOREIGN_WRITER, and the mutant returns `conflicting` / HOLD_DUPLICATE_EVIDENCE. See dup-vs-foreign-result.jsonl. Neither the 1f458b46 probe nor the Codex ledger test asserts the HOLD code for this case. Codex's `wrong-leaf` case checks only that readback rejects.

## Second independent replication

`replication_probe.py` was written separately from the 1f458b46 probe. It has 24 probes, covering a read-only absent ledger, a missing file, an early control-plane leaf with exact replay and restart, a complete log with a reconciled leaf, an early leaf later accepted under another ID, an early ID colliding with the CA event ID, a late zero, CA precedence over a foreign leaf, a legacy one-table ledger, a pre-3988 legacy conflict, a stale fence, uncommitted-write isolation, an EXCLUSIVE lock and zero-reference validation.

- Python 3.14.7 / SQLite 3.50.4: 24/24 passed.
- Python 3.10.11 / SQLite 3.40.1: 24/24 passed.

The first run reported 2 failures. Both came from a probe error: the probe re-sent the `control-plane` leaf under a second event ID after it had already been reconciled, and the ledger correctly returned HOLD_DUPLICATE_EVIDENCE. The probe was corrected to skip the already reconciled subject. The text logs are the corrected runs.

Independent gates in a git-archive copy of 3988ecd7:

- The ledger test gave 13 passed on Python 3.10.11. The ledger and fence tests gave 16 passed on 3.14.7.
- Codex's 7-file set gave 517 passed and 1 failed on 3.14.7. The failure was `test_intranet_pki.py::test_public_pilot_evidence_is_redacted_and_bound_to_the_tooling`, which runs `git cat-file` and `git rev-parse HEAD:tools/intranet_pki.py` and needs a real checkout. That file is unchanged by 3988ecd7. 1f458b46 ran the same set in a real worktree with 518 passed, and hosted Core 44412077811 ran it at the exact SHA.
- Hosted, rechecked read-only on 2026-12-01: Core 44412077811, Backend 44412083710, Documentation 44412089268 and Portal 44412076263 are completed/success at 3988ecd7.

## Findings

Findings 1–6 of 1f458b46 are unchanged, and none blocks the HOLD-only scope. The replication confirms findings 1, 2 and 6 independently. It adds:

7. **The foreign-over-duplicate precedence is untested (LOW, test strength).** The `duplicate-before-foreign` mutant passes every existing probe and test. A wrong fingerprint for an already accepted subject is the case that tells the two orders apart. Recommendation for Codex: add an `inspect()` assertion that this case is HOLD_FOREIGN_WRITER.
8. **Legacy one-table ledgers have inconsistent labels (LOW, labels only).** For a ledger with only one of the two ceremony tables, `record()` raises "Legacy or incomplete ledger requires independent reconciliation", while `inspect()` returns `unavailable` / HOLD_DB_READBACK_REQUIRED. Both fail closed. A consumer that routes on the HOLD code would send this case to DB readback rather than to reconciliation.
9. **`inspect()` and strict readback disagree on whether the log is complete (confirms finding 1).** After an exact early-leaf replay and the rest of the planned set, `inspect()` reports `complete` with a full `ceremonyLog`, and `readback()` rejects. Inspection still reports HOLD_CUSTODY_UNRESOLVED. A consumer must keep using strict readback, or follow an explicit rule from Codex.

## Next owner

- **Codex:**
  - finding 7 (the HOLD precedence assertion), and optionally finding 8;
  - the open items of 1f458b46: refuse and journal a zero contradiction when it is written (its finding 3), and a reconciliation that can clear the hold (its finding 2);
  - the authenticated signer ceremony ledger;
  - fleet-wide writer enforcement.
- **Root:**
  - signer custody;
  - a reviewed-plan source that replaces the p02 constant;
  - the shared PostgreSQL authority and E1;
  - integration and canonical vault export.
- **Claude:** re-review after Codex delivers finding 7 or the 1f458b46 items, or before any consumer is wired to `inspect` or `readback`.

Activation remains HOLD. This review performed no fleet connection, real key or signer use, enrollment, deployment, merge, PR or vault export.

## Evidence

`Evidence/fleet5-a1-3988ec-review-completion/`, sha256 of the LF bytes:

- `probe-result-py310.json`: 7e10610d5083ac658a5a7261c19ecc34c091bff2b066585e0b15756fd5dc0025
- `mutate_remaining.py`: f63e0fa96fdf0dfd296f5d22fe640323d3019e7a31475d9c5137fd8b311887dc
- `mutation-remaining.json`: c9d80c9b6b344374cd9c0a926221ed8f97b481d6c9f5e28f59aa3ee279139867
- `dup_vs_foreign.py`: 2f9290bf47e64c5f0c61917d4f64f4c0acf5bed2fab67b7fa3f07129f864469d
- `dup-vs-foreign-result.jsonl`: 5086e2ad24cac77a1bdff524f79c61310775eed9bdb596a21b7403f51ec01aec
- `replication_probe.py`: 6e6a70bfdfcdbf64aae377d861fa743e148297f3d9d579e4d910f60b1dac82e0
- `replication-probe-py314.txt`: 48c1c03445594847124c18738cd282a8a84e177995e92ce6825581256f10acba
- `replication-probe-py310.txt`: 65bfa0f6875074e6713878be47d0048267e5939947b9548e65a89f336bfea609

The per-mutant probe outputs are not committed, because they contain absolute scratchpad paths in tracebacks. Their pass counts and failed probe names are in mutation-remaining.json.
