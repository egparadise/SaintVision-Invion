---
doc_id: "HISTORY-S01-ST-CARD151-PITR-HOSTED-20261202-CLAUDE"
title: "S01-ST Card 151 PITR runner first end-to-end completion on a disposable hosted runner"
version: "1.2.0"
status: "review"
author: "Claude"
updated: "2026-12-02T17:13:09+09:00"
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

# 2026-12-02 16:16 KST — Codex evidence review fixes (task `task_7ef60ab1153e`)

Codex reviewed head `0419eebf` and accepted the four runner fixes. It routed four harness and evidence findings back to Claude. All four are addressed. The exact revision for independent review is **`bc09f801d3fdb5b636819bc4342761b2ff7643fd`**.

1. **Provenance.** The runner takes `SV_PITR_SOURCE_KIND`, which defaults to `lan-pilot` and also accepts `disposable-ci`. It is validated before any side effect (unit test: exit 2, no work dir) and written into both the PASS and the BLOCKED_EXTERNAL reports. The harness declares `disposable-ci` and checks `report-source-kind-disposable`. A real node's default report is unchanged.
2. **Inventory before zero uploads.** The bucket listing records its exit code and stderr. `bucket-inventory-succeeded` is its own check, and `nothing-uploaded` requires a successful inventory. In the pass case, `inventory-lists-uploaded-report` requires the inventory to list the report.
3. **Absent vs null.** `report_field` prints `<absent>` for a missing key or an unreadable report. `rto-explicit-null` and `rpo-explicit-null` therefore require the key to be present. A unit test runs the helper program taken from the harness against null, absent, nested and missing-file inputs. The pass case checks `rto-measured-number`.
4. **Outer teardown.** Harness containers carry repo-classified labels: owner `claude-ci`, task `s01-st-pitr-harness`, run `<tag>`. Teardown removes each container with `docker rm -f -v` and records every exit code in `teardown.tsv`. A separate workflow step, `verify-outer-teardown.sh`, runs after the harness process. It inventories the daemon for:
   - containers labelled with the harness tag
   - containers labelled with the runner run id
   - volumes created since a baseline taken before the first container
   - the scratch directory
   - the harness removal record

   Pulled images are explicitly out of scope on a disposable runner.

**Controls.** Each control is a hosted fault injection. `assert_expectation.py` (unit-tested, 8 cases) decides every job from the evidence: the failed set (harness plus `outer:`) must equal the expected set exactly.

| Control | Expected failed set |
|---|---|
| `inventory-failure` (list a missing bucket) | `bucket-inventory-succeeded`, `nothing-uploaded` |
| `metric-key-absent` (drop `measuredRtoSeconds` from the evidence copy) | `rto-explicit-null` |
| `teardown-leak` (teardown skips the source container) | `outer:no-harness-containers`, `outer:no-new-volumes` |

**D5, a fifth runner defect found by the outer check.** Hosted run 46830840190 at `0e576a9f` covered all five jobs. Every job's harness removals exited 0, yet each job left exactly one extra new anonymous volume; the leak control left two. Runner containers started with `--rm` take their volumes with them, and the restore container bind-mounts its data directory. That leaves the `pg_receivewal` receiver: it runs the postgres image (`VOLUME /var/lib/postgresql/data`) detached without a data mount, and `remove_owned` used `docker rm -f` without `-v`. Real-node rehearsals therefore leaked one anonymous volume each run. This attribution is by elimination. The intervention confirmed it: after `docker rm -f -v` in `remove_owned` (regression test added), the next run had zero new volumes.

**Final hosted run [46831093134](https://github.com/egparadise/SaintVision-Invion/actions/runs/46831093134) at `bc09f801`: 5/5 jobs MET.**

- `hba-negative/none`: harness PASS 14/14, outer CLEAN 6/6, `source.kind=disposable-ci`, RTO and RPO explicitly null.
- `pass/none`: harness PASS 24/24, outer CLEAN 6/6, `source.kind=disposable-ci`, RTO 3.417 s, RPO explicitly null. This includes the admin re-download digests, the directory tree, the independent target-time restore holding only `before`, and the PITR identity denials.
- Each control tripped exactly its expected set; the outer teardown was CLEAN for the two non-leak controls.

Local: `tests/test_intranet_storage_bundle.py` 23 passed, with `tests/test_cleanup_owned_docker_label_inventory.py` passing too (owner venv, Python 3.14).

| File (Evidence/s01-st-card151-pitr-hosted-20261202/) | sha256 (LF) |
|---|---|
| r2-bc09f801/hba-negative-inventory-failure-expectation.json | `02ee02adcd7d361696f251b716d0f3b3513c025c3f669da25162efac72758341` |
| r2-bc09f801/hba-negative-inventory-failure-outer-teardown.json | `334e09e89aac383a1f205920b8f08e2cf55f46749fdb1c8e29b5288826f51b1c` |
| r2-bc09f801/hba-negative-inventory-failure-verdict.json | `0dd7869affb0b9b37c29401ada28af84cf8ca1de514209a8341b23573efeeb63` |
| r2-bc09f801/hba-negative-metric-key-absent-expectation.json | `ad5b67840bd819f7e9cf1d2ed1b4fc618747a4ceb12c5d528c170a6b33539170` |
| r2-bc09f801/hba-negative-metric-key-absent-outer-teardown.json | `f1ee1ec22115eceb4654363ac1929a96ee7136f72cc1059414b35c62b43cd54d` |
| r2-bc09f801/hba-negative-metric-key-absent-verdict.json | `a86153139b51bdbde37202d4f74b225fb4391c007a48ac6924ff7aa84749fd6e` |
| r2-bc09f801/hba-negative-none-expectation.json | `eac48239de2484f3327b90d4b4cfd5e52a699f8e6ab77c381b8c4f5ce073f28e` |
| r2-bc09f801/hba-negative-none-outer-teardown.json | `afd9b7db537bca505e96e977eee67da2ccd8befba931836ec24962db6c4bfb5c` |
| r2-bc09f801/hba-negative-none-pitr-report.json | `0ffb6e0abfc66cc71901f02d3a2c67fff356d0cb834245ba1019f10c4cb88188` |
| r2-bc09f801/hba-negative-none-verdict.json | `caa3abdb80aea1651eace9a40bb029c6c706ae714204ff99ea7c139ee6c1c0e8` |
| r2-bc09f801/hba-negative-teardown-leak-expectation.json | `e5153375144f3b10d6e2bf3b06cb809ede17f3a05a1e7105d6fd237d48180148` |
| r2-bc09f801/hba-negative-teardown-leak-outer-teardown.json | `a34e80fa40ffd31df920dfb4aacd764325a412957c253df94b4d4940527ba673` |
| r2-bc09f801/hba-negative-teardown-leak-verdict.json | `8e166cf31eb26d3cdfb7d8d169094512cc6fc7c66355710cc44154b741be2953` |
| r2-bc09f801/pass-none-expectation.json | `eac48239de2484f3327b90d4b4cfd5e52a699f8e6ab77c381b8c4f5ce073f28e` |
| r2-bc09f801/pass-none-outer-teardown.json | `f926a4342d6414d76c4680bdae90f53244a19061314f8cd699fc95abf97c037a` |
| r2-bc09f801/pass-none-pitr-report.json | `1d618c50115155c68ff855c31f24e420cb88ca612c110b0b296291b4d12831f4` |
| r2-bc09f801/pass-none-verdict.json | `da7d320fef6e6c451b4ad88774410583b7fa73f80004caeae96ea1d76ff27610` |

Integration note: the S01-only candidate `f4dbad3b` does not contain this PITR delta. The delta stays separate on PR #429, pending independent disposition.

Next: Codex independently reviews `bc09f801`, covering D5, the harness and the controls. Boundaries are unchanged: this is not operational acceptance, and the open gates listed above still apply.

# 2026-12-02 17:13 KST — Volume inventory exit status (task `task_e6e19497b8e3`)

Codex review found that `docker volume ls -q | sort` reported sort's exit status. A failed baseline or final volume inventory therefore looked like a valid empty one. The exact revision for independent review is **`3f14e1c87fb430ae70c911372e00da80e4d6bf6e`**.

- **Baseline:** the harness writes `docker volume ls`'s own exit status to `volumes-before.exit`, keeps stderr, and sorts in a separate step.
- **Final:** `verify-outer-teardown.sh` records `volumes-after.exit` the same way.
- **Separate checks:** the outer step now reports `container-inventory-succeeded`, `baseline-volume-inventory-succeeded` and `final-volume-inventory-succeeded` individually. `no-new-volumes`, and therefore `CLEAN`, is withheld unless both volume inventories succeeded. A missing baseline exit file also counts as a failure.
- **Valid empty inventory preserved:** exit 0 with no output stays `CLEAN`. On the hosted runner both real cases had 0 volumes before, 0 after, 0 new, and were `CLEAN`.

**New controls.** Both make `docker volume ls` fail with an invalid filter (daemon: `invalid filter`, exit 1).

| Control | Expected failed set |
|---|---|
| `baseline-inventory-failure` | `outer:baseline-volume-inventory-succeeded`, `outer:no-new-volumes` |
| `final-inventory-failure` | `outer:final-volume-inventory-succeeded`, `outer:no-new-volumes` |

**Unit tests.** `verify-outer-teardown.sh` runs against a fake `docker` in eight cases: valid empty, unchanged non-empty, new volume, failed baseline, missing baseline exit, failed final with empty output (the case the pipeline hid), the final control, and leftover containers. A static test forbids any `docker volume ls ... |` pipeline. Locally, `tests/test_intranet_storage_bundle.py` and `tests/test_cleanup_owned_docker_label_inventory.py` pass 33/33 (owner venv, Python 3.14).

**Hosted run [46839064995](https://github.com/egparadise/SaintVision-Invion/actions/runs/46839064995) at `3f14e1c8`: 7/7 jobs MET.**

- Both real cases are harness PASS (14/14 and 24/24) with outer CLEAN 8/8.
- Each of the five controls tripped exactly its expected set. The two new controls recorded exit 1 for the failed phase and exit 0 for the other.

| File (Evidence/s01-st-card151-pitr-hosted-20261202/) | sha256 (LF) |
|---|---|
| r3-3f14e1c8/hba-negative-baseline-inventory-failure-expectation.json | `59896db2eb6a063e839e1caf46fed2ad534806c9a340956d64f3f7ee5a62aa7d` |
| r3-3f14e1c8/hba-negative-baseline-inventory-failure-outer-teardown.json | `2a17fef8a4a29fbda2067ab9421693f34753f18cd4efea99bd9b3fb81e277d7b` |
| r3-3f14e1c8/hba-negative-baseline-inventory-failure-volumes-after.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |
| r3-3f14e1c8/hba-negative-baseline-inventory-failure-volumes-before.exit | `4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865` |
| r3-3f14e1c8/hba-negative-final-inventory-failure-expectation.json | `3b7952b096e98f7b7dccb0e71711190325b0810f9cc49b72e0a11e565d9cd105` |
| r3-3f14e1c8/hba-negative-final-inventory-failure-outer-teardown.json | `696a55c20b5dc36f90429af0678dc4a93b8f5eb3da9ea1e256f92daa3d573b21` |
| r3-3f14e1c8/hba-negative-final-inventory-failure-volumes-after.exit | `4355a46b19d348dc2f57c046f8ef63d4538ebb936000f3c9ee954a27460dd865` |
| r3-3f14e1c8/hba-negative-final-inventory-failure-volumes-before.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |
| r3-3f14e1c8/hba-negative-inventory-failure-expectation.json | `02ee02adcd7d361696f251b716d0f3b3513c025c3f669da25162efac72758341` |
| r3-3f14e1c8/hba-negative-metric-key-absent-expectation.json | `ad5b67840bd819f7e9cf1d2ed1b4fc618747a4ceb12c5d528c170a6b33539170` |
| r3-3f14e1c8/hba-negative-none-expectation.json | `eac48239de2484f3327b90d4b4cfd5e52a699f8e6ab77c381b8c4f5ce073f28e` |
| r3-3f14e1c8/hba-negative-none-outer-teardown.json | `1ff9f1b6e66ab3266f5e13071f997f3a0dc823316d3c36091454ee60fc5b777e` |
| r3-3f14e1c8/hba-negative-none-volumes-after.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |
| r3-3f14e1c8/hba-negative-none-volumes-before.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |
| r3-3f14e1c8/hba-negative-teardown-leak-expectation.json | `e5153375144f3b10d6e2bf3b06cb809ede17f3a05a1e7105d6fd237d48180148` |
| r3-3f14e1c8/pass-none-expectation.json | `eac48239de2484f3327b90d4b4cfd5e52a699f8e6ab77c381b8c4f5ce073f28e` |
| r3-3f14e1c8/pass-none-outer-teardown.json | `6a74ec14fb0a57db6221dc2e7f3d8f5b6f7fedba60faea0c5125d46bb4b418b1` |
| r3-3f14e1c8/pass-none-verdict.json | `98da1f5c9fbdb36f31b7ff7ac5048e0a1ac8bf484b1dc32150334140c514fcd5` |
| r3-3f14e1c8/pass-none-volumes-after.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |
| r3-3f14e1c8/pass-none-volumes-before.exit | `9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa` |

Next: Codex independently reviews `3f14e1c8`. The PITR delta stays separate from the S01-only candidate `f4dbad3b`.
