---
doc_id: "HISTORY-IN6-PRODUCER-PROJECT-STATUS-REPAIR"
title: "IN-6 restore-manifest producer: project status taken from agreeing evidence"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-01T14:40:00+09:00"
source_of_truth: "Git"
---

## Outcome

Codex independently accepted the role and account-status repair at 79d5c963 (evidence b332384d, `agent/codex/in6-independent-20261201`). That evidence also showed a remaining defect: the producer accepted conflicting project statuses, and it emitted `active` even when both sources agreed on `archived`.

This revision closes that defect, which was residual 3 of [[2026-12-01_IN6_Restore_Manifest_Producer_Role_Status_Repair]]. `projects[0].status` is now `recorded(S01 businessProject.status, S13 projectStatus)`. The manifest and the provenance both use that value, and a disagreement or a missing, null, empty or blank value stops the build.

The branch is `agent/claude/in6-project-status-repair`, whose parent is the accepted 79d5c963. The request was the coordinator handoff msg_af52fd966e2c, received during task_b77c779f7980.

## Change

- The manifest literal `"status": "active"` for `projects[0]` became `project_status`.
- The provenance binding `projects[0].status/kernel_link` keeps its `[status, kernel_link]` value shape. Its status element now comes from `project_status`, its basis changed from `S01` to `S01, S13`, and a note says that kernel_link still comes from S01.

## Canonical outputs

The real pre-incident sources agree on `active`, so `pre-incident-expected-manifest.json` rebuilds byte-identical (sha256 331d2aa9…e989). `provenance.json` changes only in that binding's `basis` and `note`; see `provenance.diff`, which carries no identity value. Its sha256 moves from 09e6e1d6…4d1d to 0e2a4902…fb91.

Consequence: when the operations copy is replaced, `baseline/provenance.json` must be regenerated together with `build_manifest.py`. Otherwise `--check` and the `BASELINE manifest is rebuilt byte-for-byte` test fail on the provenance file.

## Checks

All inputs were synthetic, except the producer's own pinned git evidence at 44af9eff.

| Check | 8053cef6 (original) | 8d27f999 (79d5c963) | 3906d3b9 (this revision) |
|---|---|---|---|
| 24-case regression, py 3.10.11 | 4/24 | 17/24 | 24/24 |
| 24-case regression, py 3.14.7 | 4/24 | 17/24 | 24/24 |
| `--check` against the committed outputs | PASS | PASS | manifest PASS; provenance differs as designed |
| `--check` against the regenerated provenance | — | — | PASS |
| `acceptance.test.mjs`, PGlite 0.3.14 | — | 40/40 | 40/40 (with the regenerated provenance) |

The regression extends the earlier 17 cases with these project-status cases:

- missing in both sources;
- missing in S13 only;
- null;
- empty;
- S01 `archived` against S13 `active`;
- S01 `active` against S13 `archived`;
- agreement on `archived`;
- all three fields agreed on non-control values.

Every case builds S13 in the shape of the real `permission.json`, with top-level `roleCode`, `userStatus` and `projectStatus`. Every agreed case must emit the input in the manifest and in the provenance, and the rest of the manifest must equal the control output. At 79d5c963 the seven project cases fail, which confirms the Codex observation.

## Residuals

1. **Same defect class, not in this request (LOW).** `projects[0].kernel_linked` and `kernel_enabled` are manifest literals `True`, while the bound evidence is S01 `businessProjectLink.enabled` and S01 alone. Those values are true today. The same class applies to the account literals `kernel_subject`, `kernel_enabled` and `idp_enabled`, and to the grant flags, which do not use the bound `grant[0]` values.
2. **The operations copy is not replaced.** It waits for an independent replay of this revision. The replacement must then install `build_manifest.py` (3906d3b9…) and the regenerated `provenance.json` (0e2a4902…) together.
3. **Live restore and operator acceptance stay separate and unchanged.** `production_readiness` stays NOT_EVALUATED.

## Next owner

- **Codex (independent replay):** replay this revision with real-shape fixtures, including archived agreement, disagreement and missing values.
- **Claude:** after acceptance, replace the operations producer and provenance and record the hashes. Residual 1 on request.

## Evidence

`Evidence/in6-project-status-repair/`:

- `build_manifest.py`: sha256 3906d3b907374e54e82c5b5d47f080051b3a457592be9d92934b4f285132334e.
- `build_manifest.patch`: against 8d27f9991f88b0dbccd9a2f7edd67ff249e631095acb8ed3ecf6567b5ad8adce.
- `provenance.diff`
- `test_role_status_project_provenance.py`
- `regression-{orig,v1,v2}-py3.{10,14}.json`
- `acceptance-v2.txt`
