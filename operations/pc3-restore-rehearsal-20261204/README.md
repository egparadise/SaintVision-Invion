# PC3 restoration sequence rehearsal on synthetic inputs (2026-12-04)

- **Author:** Claude, Orca task_d8ee2d90dc99 / ctx_ae1bfb32aee1.
- **Input:** the PC3 recovery decision packet, `.work/pc3-recovery-decision-task_f2a00d4b5c58.md`, and its references under `operations/cp-db-readiness-20261119`.
- **Base:** 96afd799. This is the commit api96 was built from, and it carries the deployed verifier, `tools/make_oidc_trust_bundle.py` and `deploy/intranet/reissue-oidc-trust-bundle.sh`.
- **Scope:** rehearsal only.
  - No PC3, Main or SSH access, and no Docker engine. The harness PATH cannot reach one; a test asserts this.
  - No key, credential or production file was read.
  - No production cutover.
  - All TLS material, realm keys and bundles are generated per test and discarded.

## What is rehearsed

`tests/core/test_pc3_restore_rehearsal.py` drives the real programs under bash.

**Stand-ins:** `docker`, `ss`, `curl`, `pgrep`, `timeout`, `free`, `df`, `sleep` and `date +%s` are replaced by `fakeops.py`, which works on a JSON state file and logs every call.

**Readiness:** `/readyz` follows the deployed `ready()` order at 96afd799, `inv/app.py:353-364`:
1. The trust bundle is checked by the unmodified `inv.identity.AccessTokens._keys()`, against a synthetic bundle.
2. Only then the database: the serving container must run and `127.0.0.1:15461` must listen.

**Sequence:**
1. **Trusted bundle reissue.**
   - `deploy/intranet/reissue-oidc-trust-bundle.sh` runs against a disposable HTTPS JWKS endpoint on 127.0.0.1 with its own synthetic anchor.
   - The single-file bind is modelled by a hard link, because both pin the inode.
2. **C1:** `original/c1-serving-copy.sh` makes a fresh serving copy, byte-identical to the program sent on 11-19.
3. **C0/C2–C4:**
   - `original/c2-c4-serve.sh` is byte-identical to the 11-19 program.
   - `r2/c2-c4-serve.sh` is the fixed version.
   - Covered: the serving container, the C3 readiness poll, the C4 read-only receipt, and the abort rollback.

**Originals:** the SHA-256 values equal the 11-19 evidence SHA256SUMS, and a test asserts them:
- `c1-serving-copy.sh`: `dd85781c…81fe`
- `c2-c4-serve.sh`: `33e0b98f…86aa`

## Results

| Criterion | Rehearsed outcome |
|---|---|
| **C1 happy path** | Fresh copy manifest equals `3296b135…`, sysid matches, clean shutdown. Baseline and dry-run are unchanged. No listener, no attach. All helpers run with `--network none`, and the baseline is mounted read-only. |
| **C1 refusals** | Each case aborts with no volume written: baseline manifest mismatch, existing serving container, 15461 occupied, missing image, baseline container running, sysid mismatch, unclean shutdown. |
| **Readiness: trust first, then database** | A valid bundle without the DB gives 503. An expired bundle with the DB up gives 503. The verifier accepts expiry at +24 h and at +7 d − 5 s, and refuses −1 s and +7 d + 60 s. |
| **Expired bundle (11-19 state)** | Both original and r2 reproduce `READYZ_NOT_200 503`. Rollback removes only the serving container, frees 15461 and keeps the volume clean-shut-down. Production StartedAt is unchanged. |
| **Postgres not ready in 60 s** | Abort and rollback. |
| **Full sequence** | Expired bundle gives a C3 abort. Then the in-place reissue is visible through the pinned view, then a fresh C1, then r2 C2–C4: `readyz=200`, `c4-exit=0`, `C2_C4_DONE`. |
| **Bundle rollback** | `cat public-jwks.json.prev > public-jwks.json` restores the old bytes on the same inode, and the verifier refuses again. |
| **Reissue refusal** | A wrong TLS anchor gives `refused`. The live bundle and its inode are untouched, and no temporary file or `.prev` is left behind. |

## Defects found (reproducible here) and fixes on this branch

1. **`reissue-oidc-trust-bundle.sh` replaces the bundle with `mv -f`.** (Already noted in the 11-19 trace, now reproduced.)
   - **Effect:** a new inode, so a single-file bind keeps the expired bundle and `/readyz` stays 503 until the container is recreated. It also forces mode 644.
   - **Fix:** an existing regular file is rewritten in place (same inode, owner and mode). The previous bytes are kept in `<bundle>.prev`, and the old bundle is restored on a failed write or a byte mismatch. A new file is still created with `mv`.
2. **C2–C4 never gates the C4 receipt.**
   - **Effect:** a failed `psql` (exit 2) or a receipt from a foreign cluster (another sysid) still ends in `C2_C4_DONE`, with exit 0 and the container left serving.
   - **Fix (r2):** a non-zero exit, a ctx line without read-only, the expected sysid and the expected database, or a missing `ctx_end|on` aborts and rolls back.
3. **C2–C4 hard-codes the 11-19 serving volume.**
   - **Effect:** after a fresh C1 copy (packet option a), the original serves the retained divergent volume `…49a87d74` instead.
   - **Fix (r2):** `SV_SERVING_VOLUME` is required, and the volume must carry `saintvision.purpose=cp-db-serving`.
4. **A failed `docker run -d` leaves a created container.**
   - **Effect:** the original sets `STARTED=1` only after the run succeeds. A run that fails after creating the container (for example a port bind error) is never removed, and the next C0 refuses with `SERVING_NAME_EXISTS`.
   - **Fix (r2):** `STARTED=1` is set before the run. C0 has already proved the name absent.
5. **The abort path loses the PostgreSQL log.** (Recorded on 11-19, recommendation 4.)
   - **Fix (r2):** `docker logs --timestamps --tail 200` and the production readback are captured before removal.

**Not reproduced:** the 11-19 stderr `comm: … not in sorted order` warnings did not reproduce with C, C.UTF-8 or en_US.UTF-8 on synthetic listener sets. r2 sets `LC_ALL=C` as hardening only.

**Noted, not changed:** `make_oidc_trust_bundle.py` defaults to the maximum 7-day TTL. The verifier accepts only `expiresAt <= now + 7 d`, so a bundle built at the maximum on a host whose clock is ahead of the API host is refused until the skew elapses. The prepared procedure already uses `--ttl-seconds 86400`, which avoids this.

## Not covered (needs owners, not software)

- Custody of the original TLS key and DB login, provenance acceptance, and the approved destination store.
- The real IdP on PC3 and the trusted TLS fetch against anchor `BDA68B63…`.
- The real `docker run` behaviour and timings on PC3.
- Mapping the 5 s abort loop to tables.
- Node CA and leaf replacement.
- Five-node binding samples.

## Independent review follow-up: r3 (2026-12-04)

The review of 6ac79a4b (`.work/pc3-independent-task_8bfa044b8a03/report.md`) put the procedure on **HOLD**. It found four defects. `tests/core/test_pc3_restore_review_findings.py` reproduces each one on the reviewed code (6ac79a4b's reissue script and r2) and then shows it fixed.

| Finding | Fix |
|---|---|
| **Interrupted in-place publish leaves the pinned reader torn** | `reissue-oidc-trust-bundle.sh` now keeps a publish journal (`<bundle>.publish`) that records the previous and new digests next to the verified `<bundle>.prev`. TERM, INT or HUP during the write restores the previous bundle and verifies it. SIGKILL or power loss leaves the journal, and **every start settles it first**, rolling forward if the write had completed and back otherwise. `--recover` runs only that step, for boot. If the previous bytes cannot be proven, the run exits 3 and writes nothing. A publish completes only when the file re-read from disk has the new digest and passes the verifier's validation. When `SV_OIDC_READER_SHA256_CMD` is set, the reader must report the new digest too. A reader that re-reads during the write sees a partial file, which the verifier refuses (fail closed). `flock` serialises publishers where it exists. |
| **C4 accepts a foreign epoch** | `r3/c2-c4-serve.sh` requires exactly one row each for ctx (sysid and database), alembic (schema), epoch and inv_tenant, plus at most one public_tenant row, each equal to the designation. Missing, duplicate or conflicting rows abort and roll back. |
| **Serving copy not bound to its source** | All identity comes from **one designation file** pinned by `SV_DESIGNATION_SHA256`: serving volume, source, epoch, tenant, database, sysid, checkpoint, manifest and schema. Before the container starts, r3 checks the volume's purpose, source and epoch labels, its file manifest, and its pg_control sysid, checkpoint and clean shutdown. The retained copy shares the label and sysid with a fresh copy, but its manifest and checkpoint differ, so it is refused unless Root designates it with its own receipt. |
| **Cleanup can remove a foreign container** | Each run carries `saintvision.attempt=<id>`. Inspection and cleanup use only the immutable container ID from `docker run -d`, after its attempt label is confirmed. After a failed run, cleanup uses only the single container carrying that attempt label. A failed create with no proven ID leaves any container under the serving name untouched, and its ID is reported. |

The review's harness note (Git Bash utilities missing from the inherited Windows PATH) is fixed in `_reissue`. Live cutover remains on hold. Root and the custodians still own the designation contents and the cutover authorization.

## Retest follow-up: r4 (2026-12-04)

The retest of 018d4c80 (`.work/pc3-independent-task_ef7a7c2757b6/report.md`) kept the HOLD for two reasons.

| Finding | Fix |
|---|---|
| **Vanished host path.** The new-file/symlink branch published a new host file and returned 0 while the pinned reader still served the old inode. | `SV_OIDC_READER_SHA256_CMD` is now **required**. Publish, recovery and verification all report success only when both the host file and the actual reader show the expected digest. When the host path was missing or was a symlink, the new file is written but the run exits 4 with `REMOUNT_REQUIRED`, naming the host digest and the reader's digest. The reader keeps its last usable bundle. Once the reader is recreated or remounted on the host file, `--verify` confirms it (exit 0) or reports `REMOUNT_REQUIRED` again (exit 4). The intranet systemd unit declares its reader: the control plane reads the host file directly. |
| **Designation read twice.** r3 hashed the file by path and reopened it to parse. | `r4/c2-c4-serve.sh` reads the designation **once**, in one Python process that hashes and parses the same bytes. Every expected value, including the C4 expectations, comes from that snapshot, and the path is never opened again. A replacement before the read fails the pin. A replacement after the read cannot change what the attempt serves or expects. |

Journal recovery and attempt-owned cleanup are unchanged, and their regressions run against r4. `tests/core/test_pc3_restore_review_findings.py` reproduces both retest findings on the reviewed code (018d4c80's reissue script and r3) and covers the fixes. The symlink case is skipped where the host cannot create symlinks, which includes this Windows host without the privilege.

## Retest follow-up: reader exit status (2026-12-04)

At dcf60c07 a reader command that printed the matching digest and then exited 23 made both publish and `--verify` report success. That happened because the digest was parsed from a pipeline whose exit status was dropped.

The script now runs the reader once, keeps its exit status, and checks it **before** parsing stdout. A non-zero exit, or output that does not name exactly one distinct digest, counts as not verified in publish, `--recover` and `--verify`. The `REMOUNT_REQUIRED` message names the failure, for example "a failed reader command (exit 23)".

When a failing reader cannot confirm the restore of the previous bundle, the journal is kept, and a later `--recover` with a working reader settles it.

Coverage:
- The same matching output with exit 23 is reproduced on dcf60c07 and refused now, in publish, verify, recovery and the vanished-path case.
- Exit 0 controls succeed in publish and verify.
- The r4 designation snapshot is unchanged.
