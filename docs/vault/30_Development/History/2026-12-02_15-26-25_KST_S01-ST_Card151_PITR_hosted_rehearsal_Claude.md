---
doc_id: "HISTORY-S01-ST-CARD151-PITR-HOSTED-20261202-CLAUDE"
title: "S01-ST Card 151 PITR runner first end-to-end completion on a disposable hosted runner"
version: "1.0.0"
status: "review"
author: "Claude"
updated: "2026-12-02T15:26:25+09:00"
source_of_truth: "Git"
task_ids: ["S01-ST"]
---

# Scope

Orca task `task_365ba33ff4ba` (S01-ST storage recovery prerequisite, kept separate from preflight input validation). Base: `integration/all-agents-unified` `bdac371d22a32fa208052e2ce7f17a02dee5577f`. Branch `agent/claude/s01-st-pitr-hosted-rehearsal`, draft PR #429. No merge, deployment, live connection, pilot access or operational acceptance.

# Why this path

The storage byte round trip had already been accepted. It passed as `operational` on 2026-09-30 ([[2026-09-30_00-19-37_KST_Card151_사내_Storage_PITR_Codex_구현]]), and the hosted `s01-storage-roundtrip` job runs it. It was not repeated. The highest-priority unverified software recovery path was `deploy/intranet/storage/rehearse-pilot-pitr.sh`, Card 151's MinIO-backed physical PITR. It had never completed anywhere: the live run stopped `BLOCKED_EXTERNAL` (`physical-replication-hba-rejected`), and no CI job runs it.

The coordinator kept local Docker Desktop stopped (it has been down since 2026-11-12 01:29 KST, and starting it would restart this PC's containers). The run therefore uses the GitHub-hosted runner's own Docker daemon. Everything is synthetic: a fresh source PostgreSQL and a fresh MinIO on the runner's pinned digests, the repository `pitr-policy.json` with a scoped PITR user and a versioned bucket, and random per-run credentials that are never printed.

# Runs (preserved failures)

| Run | Head | Result | Cause |
|---|---|---|---|
| 46821803001 | `e34de2b4` | both fail in harness | harness MinIO readiness, no diagnostics (harness) |
| 46822151028 | `0bdd6eda` | both fail in harness | pinned MinIO image runs `minio <args>`; harness `mc` calls (harness) |
| 46822358167 | `f8790685` | negative PASS; pass: **runner exit 1**, bucket empty | **D1**: the runner's three transfer containers `docker run IMAGE /bin/sh ...` became `minio /bin/sh ...` |
| 46822707601 | `f1af7fd7` | digests match; restore FATAL | **D2**: downloaded base backup is 0755; PostgreSQL requires 0700/0750 |
| 46823124539 | `2128956d` | digests match; restore FATAL `pg_notify` | **D3**: S3 keeps no empty directories |
| 46823642467 | `56b36d30` | restore promoted, `before` only; report crash | **D4**: `psql -At` prints the `INSERT 0 1` tag after `RETURNING` |
| 46823843505 | `4e56abf2` | **runner PASS**; harness second restore refused `T...Z` target (harness) | — |
| **46824234924** | **`90ff5ff1`** | **both cases PASS** | — |

D1–D4 are defects in the Card 151 runner, each confirmed by an actual hosted failure of that exact runner revision. The live run never got past the HBA check, so it never reached any of these steps. Fixes are in `deploy/intranet/storage/rehearse-pilot-pitr.sh`, and each has a regression assertion in `tests/test_intranet_storage_bundle.py` (9 passed locally, owner venv Python 3.14):

- D1: `--entrypoint /bin/sh` in both `mc_container` branches; the call sites pass `-ceu` after the image.
- D2: `chmod 700 "$RESTORE"` after the copy.
- D3: a `backups/`/`wal/` directory manifest is recorded before upload. After download the runner requires the downloaded manifest to be byte-equal, and accepts only plain relative entries under `backups/` and `wal/`. It rebuilds those directories and requires an identical tree. The report adds `storage.directoryTreeRebuiltAndMatched`.
- D4: `-qAt` for the two marker inserts.

# Final evidence (run 46824234924, head `90ff5ff1f56bc6197cfdc9b2076d2e5fff051cc6`)

Images resolved to `postgres@sha256:1a6ab3f5…4b54` (server 160015) and `coollabsio/minio@sha256:72b4794d…c629`. Copies are under `Evidence/s01-st-card151-pitr-hosted-20261202/` (LF bytes; sha256 below). The hosted artifacts expire after 30 days.

- `hba-negative`: 11/11 checks. Runner exit 2, `BLOCKED_EXTERNAL`/`physical-replication-hba-rejected`, `sourceMutated=false`, `restoreAttempted=false`, RTO/RPO null, nothing uploaded, source database set unchanged.
- `pass`: 20/20 checks. Runner exit 0/`PASS`: 3 completed WAL segments, RTO 18.363 s (download start to promotion), `excludedAfterTargetSeconds` 1.38486, RPO null by design. The harness checked independently:
  - an admin-identity re-download of the uploaded prefix matched all 1571 backup/WAL digests
  - the uploaded report equals the local one
  - the directory manifest matched (30 directories), and the rebuilt tree is identical
  - the PITR identity cannot delete (object still present) and cannot write outside `pilot/`
  - the harness's own restore of the re-downloaded copy to the reported target time promoted and held only `before`, with no row committed after the target
  - owned containers were removed, the rehearsal database was dropped, and the source database set is unchanged

| File | sha256 (LF) |
|---|---|
| hba-negative-verdict.json | `4f68e50f02257bce22c794348db8412434a4aec3fd4aa11fd3a7b2d1504ad12f` |
| hba-negative-pitr-report.json | `42f3ee4dbdd2d92d61d522066d00cb012c6f31995663dcbac39d6edb68a6002a` |
| pass-verdict.json | `fa39624e7e0b8e4e93428279fe7c4cb8dc2468eb3ec81a41cdfeaad5cd22aa7b` |
| pass-pitr-report.json | `3d60dac1506462a5797df2d2c51ff341d384ac1bf1a76d1d9455d5e392cf7c0e` |
| pass-source-dirs.txt | `69e3b85401de8b20c313ee826adefde07ba3a4f38b30dd990b530db46b1b9c55` |

# Boundaries and remaining gates

This is a disposable software rehearsal with synthetic data. It is not operational PITR acceptance, and it does not change the S01-ST registry state (`blocked`, U1/U5/U6). Still open:

- the pilot source's physical-replication HBA rule and reload (an operator action)
- continuous WAL archiving (`archive_mode=off`)
- RPO under a real failure
- a rerun of the fixed runner against the operational TLS MinIO and pilot source
- off-device or separate-failure-domain media
- the five-node inventory and the storage product decision (U1/U5/U6)

The runner fixes touch Codex-owned Card 151 code: they need Codex review before any landing.

# Next

Codex (Card 151 owner) independently reviews D1–D4 and the harness at PR #429. After the operator applies the HBA rule, Codex reruns the fixed runner against the operational pilot source and MinIO. Claude owns the draft through checks and review fixes.
