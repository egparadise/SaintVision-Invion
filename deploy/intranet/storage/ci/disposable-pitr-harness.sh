#!/bin/sh
# Run the unmodified Card 151 runner (../rehearse-pilot-pitr.sh) end to end on a
# DISPOSABLE GitHub-hosted runner and check its result independently.
#
# Everything here is synthetic: a fresh source PostgreSQL on the pinned image,
# a fresh MinIO on the pinned image with the repository's pitr-policy.json and a
# scoped PITR user, and random per-run credentials that are never printed. No
# deployment credential, pilot host, LAN address or operator config is read.
#
# CASE=hba-negative  source has no replication rule; the runner must stop with
#                    BLOCKED_EXTERNAL/physical-replication-hba-rejected before it
#                    mutates the source.
# CASE=pass          source has an explicit loopback replication rule; the runner
#                    must PASS, and this harness then re-downloads the uploaded
#                    prefix with a separate admin identity, compares every backup
#                    and WAL digest, restores that copy itself to the reported
#                    target time, and reads the markers back.
#
# Usage: CASE=pass SV_CODE_SHA=<40-hex> OUT=<dir> sh disposable-pitr-harness.sh
# Exit 0 only when the case's expectation holds; the evidence directory is
# written in every outcome (verdict.json carries each check).
set -eu

CASE="${CASE:?CASE is required}"
OUT="${OUT:?OUT is required}"
CODE_SHA="${SV_CODE_SHA:?SV_CODE_SHA is required}"
case "$CASE" in pass|hba-negative) ;; *) echo "unknown CASE" >&2; exit 2 ;; esac
HERE="$(cd "$(dirname "$0")" && pwd)"
BUNDLE="$(cd "$HERE/.." && pwd)"
ROOT="$(cd "$BUNDLE/../../.." && pwd)"
RUNNER="$BUNDLE/rehearse-pilot-pitr.sh"
SCRATCH="${RUNNER_TEMP:-/tmp}/sv-pitr-$CASE-$$"
CFG="$SCRATCH/config"
WORK="$SCRATCH/work"
VERIFY="$SCRATCH/verify"
SRC=sv-ci-pitr-source-$$
MINIO=sv-ci-pitr-minio-$$
VERIFY_PG=sv-ci-pitr-verify-$$
mkdir -p "$OUT" "$CFG" "$WORK" "$VERIFY"
chmod 700 "$SCRATCH" "$CFG" "$WORK" "$VERIFY"
log() { printf '[harness %s %s] %s\n' "$CASE" "$(date -u +%H:%M:%S)" "$*" | tee -a "$OUT/harness.log" >&2; }

POSTGRES_IMAGE="$(sed -n "s/^POSTGRES_IMAGE='\(.*\)'$/\1/p" "$RUNNER")"
MINIO_IMAGE="$(sed -n "s/^MINIO_IMAGE='\(.*\)'$/\1/p" "$RUNNER")"
[ -n "$POSTGRES_IMAGE" ] && [ -n "$MINIO_IMAGE" ] || { log "pinned images not found in runner"; exit 2; }

teardown() {
  rc=$?
  set +e
  if [ "$rc" -ne 0 ]; then
    # Preserve service diagnostics for a failed run (synthetic data only).
    docker logs "$SRC" > "$OUT/diag-source.log" 2>&1
    docker logs "$MINIO" > "$OUT/diag-minio.log" 2>&1
    docker ps -a --format '{{.Names}} {{.Status}}' > "$OUT/diag-containers.txt" 2>&1
  fi
  docker rm -f "$SRC" "$MINIO" "$VERIFY_PG" >/dev/null 2>&1
  # Restored data and downloaded copies are owned by this user; nothing else is removed.
  rm -r "$SCRATCH" 2>/dev/null
  exit "$rc"
}
trap teardown EXIT HUP INT TERM

rand() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
PGU=sv_ci_pitr_source
PGP="$(rand)"
MROOT="svciroot$(rand | cut -c1-8)"
MROOTP="$(rand)"
PK="svcipitr$(rand | cut -c1-10)"
PS="$(rand)"
umask 077
printf 'POSTGRES_USER=%s\nPOSTGRES_PASSWORD=%s\n' "$PGU" "$PGP" > "$CFG/pilot-postgres.env"
printf 'PITR_KEY=%s\nPITR_SECRET=%s\n' "$PK" "$PS" > "$CFG/pitr-service-user.env"
cp "$ROOT/tools/pitr_archive_retention.py" "$CFG/pitr_archive_retention.py"
printf 'MC_HOST_local=http://%s:%s@127.0.0.1:9000\n' "$MROOT" "$MROOTP" > "$SCRATCH/admin.env"
umask 022

docker pull -q "$POSTGRES_IMAGE" >/dev/null
docker pull -q "$MINIO_IMAGE" >/dev/null
docker image inspect --format '{{json .RepoDigests}}' "$POSTGRES_IMAGE" > "$OUT/postgres-image.json"
docker image inspect --format '{{json .RepoDigests}}' "$MINIO_IMAGE" > "$OUT/minio-image.json"
docker image inspect --format '{{json .Config.Entrypoint}}' "$MINIO_IMAGE" > "$OUT/minio-image-entrypoint.json"

# --- synthetic source ------------------------------------------------------
docker run -d --name "$SRC" --network host --env-file "$CFG/pilot-postgres.env" \
  "$POSTGRES_IMAGE" postgres -p 55440 -c listen_addresses=127.0.0.1 >/dev/null
src_sql() { docker exec -u postgres "$SRC" psql -v ON_ERROR_STOP=1 -h /var/run/postgresql -p 55440 -U "$PGU" -d postgres -At -c "$1"; }
ready=0
for _ in $(seq 1 90); do
  # The entrypoint runs a temporary socket-only server first; wait for TCP.
  if docker exec "$SRC" pg_isready -q -h 127.0.0.1 -p 55440 -U "$PGU" 2>/dev/null; then ready=$((ready + 1)); else ready=0; fi
  [ "$ready" -ge 3 ] && break
  sleep 1
done
[ "$ready" -ge 3 ] || { docker logs "$SRC" > "$OUT/source.log" 2>&1; log "source did not start"; exit 1; }
docker exec "$SRC" sh -c 'sed -i "/replication/d" "$PGDATA/pg_hba.conf"'
if [ "$CASE" = pass ]; then
  # The operator-managed prerequisite Card 151 found missing on the pilot.
  docker exec "$SRC" sh -c 'printf "host replication %s 127.0.0.1/32 scram-sha-256\n" "$POSTGRES_USER" >> "$PGDATA/pg_hba.conf"'
fi
src_sql 'SELECT pg_reload_conf()' >/dev/null
docker exec "$SRC" sh -c 'grep -v "^#" "$PGDATA/pg_hba.conf" | grep -v "^[[:space:]]*$"' > "$OUT/source-hba.txt"
src_sql "SELECT name||'='||setting FROM pg_settings WHERE name IN ('archive_mode','wal_level','max_wal_senders','server_version_num') ORDER BY 1" > "$OUT/source-settings.txt"
src_sql "SELECT datname FROM pg_database ORDER BY 1" > "$OUT/source-databases-before.txt"
log "source ready: $(tr '\n' ' ' < "$OUT/source-settings.txt")"

# --- synthetic MinIO with the repository PITR policy ----------------------
docker run -d --name "$MINIO" --network host \
  -e "MINIO_ROOT_USER=$MROOT" -e "MINIO_ROOT_PASSWORD=$MROOTP" \
  "$MINIO_IMAGE" server /data --address 127.0.0.1:9000 --console-address 127.0.0.1:9001 >/dev/null
# The pinned MinIO image's ENTRYPOINT is `minio`; client calls must override it.
mc_admin() {
  docker run --rm --network host --user "$(id -u):$(id -g)" --env-file "$SCRATCH/admin.env" \
    -e HOME=/tmp -v "$BUNDLE:/bundle:ro" -v "$VERIFY:/verify" --entrypoint /usr/bin/mc "$MINIO_IMAGE" "$@"
}
mc_pitr() {
  docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$CFG/pitr-service-user.env:/run/secrets/pitr.env:ro" --entrypoint /bin/sh "$MINIO_IMAGE" -ceu \
    '. /run/secrets/pitr.env; export MC_HOST_pitr="http://${PITR_KEY}:${PITR_SECRET}@127.0.0.1:9000"; exec /usr/bin/mc "$@"' shell "$@"
}
live=false
for _ in $(seq 1 60); do
  if curl --fail --silent http://127.0.0.1:9000/minio/health/live >/dev/null 2>&1; then live=true; break; fi
  sleep 1
done
[ "$live" = true ] || { log "minio did not become live"; exit 1; }
mc_admin ready local > "$OUT/mc-ready.txt" 2>&1 || { log "mc admin client cannot reach minio"; exit 1; }
mc_admin mb --ignore-existing local/saintvision-pitr >/dev/null
mc_admin version enable local/saintvision-pitr >/dev/null
mc_admin admin policy create local saintvision-pitr /bundle/pitr-policy.json >/dev/null
printf '%s\n%s\n' "$PK" "$PS" | docker run --rm -i --network host --env-file "$SCRATCH/admin.env" -e HOME=/tmp \
  --entrypoint /usr/bin/mc "$MINIO_IMAGE" admin user add local >/dev/null
mc_admin admin policy attach local saintvision-pitr --user "$PK" >/dev/null
log "minio ready with repository pitr-policy.json and a scoped PITR user"

# --- the unmodified Card 151 runner ---------------------------------------
RUN_ID="ci$(printf '%s' "$CASE" | tr -cd 'a-z')${GITHUB_RUN_ID:-local}x${GITHUB_RUN_ATTEMPT:-1}"
set +e
SV_STORAGE_CONFIG_DIR="$CFG" SV_PITR_WORK_ROOT="$WORK" SV_PITR_RUN_ID="$RUN_ID" SV_CODE_SHA="$CODE_SHA" \
  sh "$RUNNER" > "$OUT/runner.stdout" 2> "$OUT/runner.stderr"
RC=$?
set -e
log "runner exit=$RC"
RUN_DIR="$WORK/$RUN_ID"
for f in pitr-report.json retention-plan.json source-sha256.txt download-sha256.txt source-dirs.txt download-dirs.txt; do
  [ -f "$RUN_DIR/$f" ] && cp "$RUN_DIR/$f" "$OUT/$f"
done
(cd "$WORK" && find . -maxdepth 3 -printf '%M %p\n' | sort -k2) > "$OUT/workdir-listing.txt" 2>/dev/null || true
docker ps -a --filter "label=ai.saintvision.run=$RUN_ID" --format '{{.Names}}' > "$OUT/owned-containers-after.txt"
src_sql "SELECT datname FROM pg_database ORDER BY 1" > "$OUT/source-databases-after.txt"
mc_admin ls --recursive --versions local/saintvision-pitr > "$OUT/bucket-versions.txt" 2>&1 || true

# --- independent checks ---------------------------------------------------
CHECKS="$OUT/checks.tsv"
: > "$CHECKS"
check() { if eval "$2"; then printf '%s\ttrue\n' "$1" >> "$CHECKS"; else printf '%s\tfalse\n' "$1" >> "$CHECKS"; fi; }
report_field() { python3 -c 'import json,sys
v=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."): v=v.get(k) if isinstance(v,dict) else None
print(json.dumps(v) if not isinstance(v,str) else v)' "$OUT/pitr-report.json" "$1" 2>/dev/null; }

check owned-containers-removed '[ ! -s "$OUT/owned-containers-after.txt" ]'
check source-rehearsal-database-dropped '! grep -q "^card151_pitr_" "$OUT/source-databases-after.txt"'
check source-database-set-unchanged 'cmp -s "$OUT/source-databases-before.txt" "$OUT/source-databases-after.txt"'

if [ "$CASE" = hba-negative ]; then
  check runner-exit-2 '[ "$RC" -eq 2 ]'
  check report-blocked-external '[ "$(report_field status)" = BLOCKED_EXTERNAL ]'
  check reason-hba-rejected '[ "$(report_field reason)" = physical-replication-hba-rejected ]'
  check source-not-mutated '[ "$(report_field sourceMutated)" = false ]'
  check restore-not-attempted '[ "$(report_field restoreAttempted)" = false ]'
  check rto-rpo-null '[ "$(report_field measuredRtoSeconds)" = null ] && [ "$(report_field measuredRpoSeconds)" = null ]'
  check report-code-sha '[ "$(report_field codeSha)" = "$CODE_SHA" ]'
  check nothing-uploaded '! grep -q "rehearsals/$RUN_ID" "$OUT/bucket-versions.txt"'
else
  check runner-exit-0 '[ "$RC" -eq 0 ]'
  check report-pass '[ "$(report_field status)" = PASS ]'
  check report-code-sha '[ "$(report_field codeSha)" = "$CODE_SHA" ]'
  check report-after-marker-absent '[ "$(report_field restore.afterMarkerAbsent)" = true ]'
  check report-rpo-null '[ "$(report_field measuredRpoSeconds)" = null ]'
  check runner-digest-lists-equal '[ -s "$OUT/source-sha256.txt" ] && cmp -s "$OUT/source-sha256.txt" "$OUT/download-sha256.txt"'
  # A second, admin-identity download of the uploaded prefix (not the runner's copy).
  mkdir -p "$VERIFY/dl"
  if mc_admin mirror "local/saintvision-pitr/pilot/rehearsals/$RUN_ID" /verify/dl >/dev/null 2> "$OUT/verify-download.stderr"; then
    (cd "$VERIFY/dl" && find backups wal -type f -print0 | sort -z | xargs -0 sha256sum) > "$OUT/verify-download-sha256.txt"
  fi
  check independent-download-digests-match '[ -s "$OUT/verify-download-sha256.txt" ] && cmp -s "$OUT/source-sha256.txt" "$OUT/verify-download-sha256.txt"'
  check uploaded-report-matches-local '[ -f "$VERIFY/dl/pitr-report.json" ] && cmp -s "$VERIFY/dl/pitr-report.json" "$OUT/pitr-report.json"'
  # Scope negatives for the PITR identity the runner used.
  check pitr-identity-cannot-delete '! mc_pitr rm "pitr/saintvision-pitr/pilot/rehearsals/$RUN_ID/pitr-report.json" >/dev/null 2>&1 && mc_admin stat "local/saintvision-pitr/pilot/rehearsals/$RUN_ID/pitr-report.json" >/dev/null 2>&1'
  check pitr-identity-cannot-write-outside-prefix '! mc_pitr cp /etc/hostname pitr/saintvision-pitr/outside-prefix/probe >/dev/null 2>&1 && ! mc_admin stat local/saintvision-pitr/outside-prefix/probe >/dev/null 2>&1'
  check report-directory-tree-matched '[ "$(report_field storage.directoryTreeRebuiltAndMatched)" = true ]'
  check runner-directory-lists-equal '[ -s "$OUT/source-dirs.txt" ] && cmp -s "$OUT/source-dirs.txt" "$OUT/download-dirs.txt"'
  check uploaded-directory-manifest-matches '[ -f "$VERIFY/dl/source-dirs.txt" ] && cmp -s "$VERIFY/dl/source-dirs.txt" "$OUT/source-dirs.txt"'
  # Object storage drops empty directories; rebuild them in the independent copy
  # from the manifest that was just compared, then require an identical tree.
  if [ -f "$OUT/source-dirs.txt" ] && [ -d "$VERIFY/dl" ]; then
    while IFS= read -r dir; do
      case "$dir" in *..*) continue ;; backups|wal|backups/*|wal/*) mkdir -p "$VERIFY/dl/$dir" ;; esac
    done < "$OUT/source-dirs.txt"
    (cd "$VERIFY/dl" && find backups wal -type d -print | LC_ALL=C sort) > "$OUT/verify-download-dirs.txt"
  fi
  check independent-directory-tree-matches '[ -s "$OUT/verify-download-dirs.txt" ] && cmp -s "$OUT/source-dirs.txt" "$OUT/verify-download-dirs.txt"'
  # Independent restore of the admin-downloaded copy to the reported target time.
  # recovery_target_time rejects the report's ISO 'T...Z' form; use '... +00'.
  TARGET="$(report_field restore.recoveryTargetTime || true)"
  case "$TARGET" in *T*Z) TARGET="$(printf '%s' "$TARGET" | sed 's/T/ /; s/Z$/+00/')" ;; esac
  RESTORED=""; PROMOTED=""; BEFORE_OK=""
  base="$(ls -d "$VERIFY"/dl/backups/base-* 2>/dev/null | head -1)"
  if [ -n "$TARGET" ] && [ "$TARGET" != null ] && [ -n "$base" ]; then
    cp -a "$base" "$VERIFY/restore"
    # PostgreSQL requires 0700/0750 on its data directory; object storage does not carry modes.
    chmod 700 "$VERIFY/restore"
    printf "restore_command = 'cp /wal/%%f %%p'\nrecovery_target_time = '%s'\nrecovery_target_action = 'promote'\n" "$TARGET" >> "$VERIFY/restore/postgresql.auto.conf"
    : > "$VERIFY/restore/recovery.signal"
    docker run -d --name "$VERIFY_PG" --user "$(id -u):$(id -g)" --network none \
      -v "$VERIFY/restore:/var/lib/postgresql/data" -v "$VERIFY/dl/wal:/wal:ro" \
      --entrypoint postgres "$POSTGRES_IMAGE" -D /var/lib/postgresql/data -k /tmp >/dev/null
    DB="$(python3 -c 'import sys;print("card151_pitr_"+"".join(c for c in sys.argv[1].lower() if c.isalnum() or c=="_")[:40])' "$RUN_ID")"
    for _ in $(seq 1 90); do
      PROMOTED="$(docker exec "$VERIFY_PG" psql -h /tmp -U "$PGU" -d "$DB" -At -c 'SELECT NOT pg_is_in_recovery()' 2>/dev/null || true)"
      [ "$PROMOTED" = t ] && break
      sleep 1
    done
    docker logs "$VERIFY_PG" > "$OUT/verify-restore.log" 2>&1 || true
    RESTORED="$(docker exec "$VERIFY_PG" psql -h /tmp -U "$PGU" -d "$DB" -At -c "SELECT string_agg(label, ',' ORDER BY label) FROM public.card151_pitr_marker" 2>/dev/null || true)"
    BEFORE_OK="$(docker exec "$VERIFY_PG" psql -h /tmp -U "$PGU" -d "$DB" -At -c "SELECT bool_and(committed_at <= '$TARGET'::timestamptz) FROM public.card151_pitr_marker" 2>/dev/null || true)"
  fi
  printf '%s\n' "$RESTORED" > "$OUT/verify-restored-markers.txt"
  check independent-restore-promoted '[ "$PROMOTED" = t ]'
  check independent-restore-before-only '[ "$RESTORED" = before ]'
  check independent-restore-rows-not-after-target '[ "$BEFORE_OK" = t ]'
fi

python3 - "$CHECKS" "$OUT/verdict.json" "$CASE" "$CODE_SHA" "$RC" "${GITHUB_RUN_ID:-}" "${GITHUB_RUN_ATTEMPT:-}" <<'PY'
import json, sys
from datetime import datetime, timezone
checks_path, out, case, sha, rc, run_id, attempt = sys.argv[1:]
checks = {}
for line in open(checks_path, encoding="utf-8"):
    name, value = line.rstrip("\n").split("\t")
    checks[name] = value == "true"
verdict = {
    "schemaVersion": "card151-disposable-pitr-harness:1",
    "case": case,
    "codeSha": sha,
    "githubRunId": run_id or None,
    "githubRunAttempt": attempt or None,
    "runnerExit": int(rc),
    "checks": checks,
    "status": "PASS" if checks and all(checks.values()) else "FAIL",
    "observedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "scope": "synthetic source and MinIO on a disposable hosted runner; not operational acceptance",
}
open(out, "w", encoding="utf-8").write(json.dumps(verdict, indent=1, sort_keys=True) + "\n")
print(json.dumps({"case": case, "status": verdict["status"], "failed": [k for k, v in checks.items() if not v]}))
sys.exit(0 if verdict["status"] == "PASS" else 1)
PY
