---
doc_id: "HISTORY-IN6-PRODUCER-ROLE-STATUS-REPAIR"
title: "IN-6 restore-manifest producer: membership role and account status taken from agreeing evidence"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-01T13:50:00+09:00"
source_of_truth: "Git"
---

## Outcome

Claude repaired the IN-6 pre-incident manifest producer, `operations/visible-claude-db-acceptance/baseline/build_manifest.py`, for the two defects Kimi reported. The emitted `memberships[0].role_code` and `accounts[0].status` are now taken from the cited evidence. Both cited sources (S01 and S13) must state the same non-empty string, or the build stops. Before the repair the manifest hard-coded `"owner"` and `"active"`, and the provenance read S01 alone.

The repaired producer rebuilds the committed pre-incident manifest and provenance byte for byte. The real sources agree on the values the literals had, so the expectation the acceptance SQL checks does not change.

Dispatch: task_a42368a042a0 / ctx_843a2deeef3e. The repair is on `agent/claude/in6-producer-role-status-repair`, whose parent is ea452526. [[2026-12-01_FLEET5_A1_3988ec_Review_Completion]]

## Ownership and fence

- **Owner.** Claude wrote the producer on 2026-11-18 and owns it. Kimi's reports name Claude as the next owner, and the 11-25 supervision record still listed the repair and an independent replay as outstanding.
- **Producer revision.** The producer had not changed since 2026-11-19. Its sha256 is `8053cef6…0774`, the same value that Kimi's role and status receipts pin. It targets the source API 96afd799 (schema 0068) and reads evidence at the cutoff 44af9eff.
- **Fence.** The earlier producer handoffs were refused as `consumer_fenced`. That fence belongs to the settled worker inbox ctx_b8fab4507843 in the historical run run_e57ecd84a7bc. This work runs under a new dispatch. The historical run and its inbox were not touched.

## Trace

| Field | Before | After |
|---|---|---|
| `memberships[0].role_code` | Manifest literal `"owner"` (line 204). Provenance read only S01 `projectMember.role_code` but cited S01 and S13 (line 164). | `recorded(S01 projectMember.role_code, S13 roleCode)` feeds both the manifest and the provenance. |
| `accounts[0].status` | Manifest literal `"active"` (line 197). Provenance read only S01 `businessUser.status` but cited S01 and S13 (line 156). | `recorded(S01 businessUser.status, S13 userStatus)` feeds both. |

`recorded()` calls the existing `same()`, so a disagreement stops the build with "sources disagree". A value that is missing, null, empty, blank or not a string stops it with "value not recorded".

The shape of S13 was confirmed from the key names only, by reading the committed pre-incident `permission.json` at 44af9eff. The file states `roleCode` and `userStatus` at its top level. Kimi's synthetic fixtures modelled S13 as `projectMember.role_code` and `businessUser.status`. That difference matters for the regressions below. No identity value was printed or recorded.

## Checks

All inputs were synthetic. The only exception is `--check`, which reads the producer's own pinned git evidence at 44af9eff. The restored clone, live hosts, private receipts and operator evidence were not read.

| Check | Original `8053cef6…` | Repaired `8d27f999…` |
|---|---|---|
| `build_manifest.py <repo> --check` against the committed manifest and provenance (py 3.10.11) | PASS, exit 0 | PASS, exit 0 |
| `test_role_status_provenance.py`, 17 synthetic cases, py 3.10.11 | 3/17, exit 1 | 17/17, exit 0 |
| The same, py 3.14.7 | 3/17, exit 1 | 17/17, exit 0 |
| `acceptance.test.mjs` (node 24.10.0, PGlite 0.3.14) on a package copy with the repaired producer | — | 40/40, exit 0 |
| Kimi role R2 runner, unchanged, in a mirrored scratch tree | FAIL 2 (null, disagreeing). This reproduces receipt b9cbe8d9…. | Crashes on the control case. See residual 1. |
| Kimi account-status R1 runner, unchanged, mirrored | FAIL 2 (null, conflicting). This reproduces receipt c2e17c2c…. | Refuses to run, because the producer hash is pinned. See residual 1. |
| Kimi agreed-status runner, unchanged, mirrored | FAIL: the manifest is `active`, the input is `suspended` | Crashes on the control case. See residual 1. |

The 17 cases are:

- the control (owner/active);
- for the role: missing in both sources, missing in S13 only, null, empty, blank, not a string, disagreeing in S01, disagreeing in S13, and agreed on `maintainer`;
- for the status: missing in both, missing in S13 only, null, empty, conflicting (`suspended` vs `active`), and agreed on `suspended`;
- both fields agreed on non-control values.

Every agreed case must emit the input value in the manifest and the provenance. The rest of the manifest must equal the control output. On the original, only the control and the two cases where both sources are missing passed; those fail with a KeyError on S01.

The test imports Kimi's R2 fixture generator unchanged for the unrelated prerequisites. It then rebuilds S13 in the shape of the real evidence.

## Residuals

1. **Kimi's runners cannot evaluate this repair unchanged (Kimi, or the independent reviewer).**
   - The R2 and agreed-status fixtures give S13 no `roleCode`. The repaired producer therefore sees `('owner', None)` on the control case and stops.
   - The R2 runner catches only KeyError, ValueError and AssertionError, not SystemExit, so it exits instead of recording the case.
   - The status R1 runner aborts whenever the producer hash differs from `8053cef6…`, which happens with any repair.
   - The pre-fix receipts stay valid. For a post-fix replay, the fixture must use the real S13 keys, and the producer pin must be replaced by the reviewed SHA.
2. **The operations copy is not replaced.** `operations/` is not tracked in git, and the Kimi receipts pin the hash of the current copy. Replacing `operations/…/baseline/build_manifest.py` with `Evidence/in6-producer-role-status-repair/build_manifest.py` waits for an independent review of this branch. The manifest and provenance bytes are unchanged, so the README and the acceptance SQL need no change.
3. **The same defect class exists for the project status (LOW, outside this dispatch).** `projects[0].status` in the manifest is the literal `"active"`, and its provenance reads S01 only, while S13 records `projectStatus`. The real sources agree today. The same `recorded()` pattern would close it.
4. **Live restore and operator acceptance stay separate.** This repair changes no live database, clone, host or receipt. `production_readiness` stays NOT_EVALUATED. The operator-owned acceptance run against the restored clone, and IN-2 (naming the deployed database), are unchanged.

## Next owner

- **Independent reviewer (Kimi, or Codex as assigned):** replay residual 1 against `8d27f999…` with fixtures in the real S13 shape, and verify the control, missing, null, disagreeing and agreed behaviour.
- **Claude:** after acceptance, replace the operations copy and record the new producer hash. Optionally, close residual 3.
- **Root / operator:** live restore acceptance remains separate and unchanged.

## Evidence

`Evidence/in6-producer-role-status-repair/`:

- `build_manifest.py`: the repaired producer, sha256 8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce.
- `build_manifest.patch`: a unified diff against the original 8053cef62e179a05fcdbf6aadb5e875592a84d69cfa51ada8aea83dbe0706774.
- `test_role_status_provenance.py`: the synthetic regression (argv: producer, Kimi R2 runner, fresh result file).
- `regression-{orig,fixed}-py3.{10,14}.json`: the four receipts.
- `kimi-runner-replay.txt`: the unchanged Kimi runners against both producers.
- `acceptance-fixed.txt`: the node/PGlite run.
