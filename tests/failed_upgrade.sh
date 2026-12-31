#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
umask 077
report=dist/failed-upgrade.json
jq -n --arg sha "$PRODUCT" '{product:$sha,seconds:{}}' > "$report"
step() {
  local label=$1 start
  shift
  echo "Starting $label"
  start=$(date +%s%N)
  "$@"
  jq --arg key "$label" --argjson ns "$(($(date +%s%N)-start))" '.seconds[$key]=($ns/1e9)' "$report" > "$report.tmp"
  mv "$report.tmp" "$report"
  jq -c '.seconds' "$report"
}
pg() { docker exec saintvision-postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d saintvision -Atqc "$1"; }
version() { test "$(pg 'SELECT version_num FROM public.alembic_version')" = "$1"; }
printf '[source]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=saintvision\npassword=%s\n' "$POSTGRES_PASSWORD" > "$PRIVATE/service"
tool="$RUNNER_TEMP/restore/tools/pc3_restore.py"
snapshot() {
  export BACKUP_DIR="$PRIVATE/$1"
  step "$1-backup" backup
  step "$1-independent" isolated
  export EXPECTED_MANIFEST_SHA256
  EXPECTED_MANIFEST_SHA256=$(jq -er 'select(.pinConfirmed and .contentMatched) | .manifestSha256' "$BACKUP_DIR.checked")
}
backup() {
  PGSERVICE=source PGSERVICEFILE="$PRIVATE/service" python "$tool" backup --revision 0074_device_withdrawal --directory "$BACKUP_DIR" > "$BACKUP_DIR.transfer"
}
isolated() {
  python "$tool" restore --image "$INV_POSTGRES_IMAGE_ID" --directory "$BACKUP_DIR" --manifest-sha256 "$(jq -er '.transferSha256' "$BACKUP_DIR.transfer")" > "$BACKUP_DIR.checked"
}
step initial-role-check python tools/check_migration_roles.py
step initial-revision version 0074_device_withdrawal
snapshot original
pin=$EXPECTED_MANIFEST_SHA256
export INV_WORKSPACE_BACKUP_DIR=$PRIVATE
step frozen-copy bash tests/pc3_frozen_copy.sh
step preview bash deploy/release/pc3-services.sh preflight
step role-recheck python tools/check_migration_roles.py
step revision-recheck version 0074_device_withdrawal
step upgrade python -m alembic upgrade head
version 0089_project_authority
id=$(docker inspect -f '{{.Id}}' saintvision-postgres)
sed -n '/^bash -euo pipefail <<.CANDIDATE.$/,/^CANDIDATE$/p' deploy/release/README.md > "$PRIVATE/start"
test -s "$PRIVATE/start"
step candidate-up bash "$PRIVATE/start"
test "$id" != "$(docker inspect -f '{{.Id}}' saintvision-postgres)"
ready() { curl -fsS --retry 30 --retry-all-errors --retry-delay 1 http://127.0.0.1:8080/readyz; }
step candidate-ready ready
echo 'Simulated failure before reopening writes. No upload or alarm timers installed.'
step stop bash -euo pipefail -c '
  set -a; . "$PRIVATE/previous.env"; set +a
  docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml stop control-plane worker observer
  if systemctl list-unit-files sv-alarm-check.timer >/dev/null 2>&1; then
    sudo systemctl disable --now sv-alarm-check.timer
    sudo systemctl stop sv-alarm-check.service
  fi
  for unit in sv-alarm-check.timer sv-alarm-check.service sv-upload-maintain.timer sv-upload-writer.timer; do
    if systemctl is-active --quiet "$unit"; then exit 2; fi
  done
'
export EXPECTED_RECOVERY_EPOCH="$INV_RECOVERY_EPOCH"
cd "$RUNNER_TEMP"
echo '63d0d25f4e2865b85d1984c5e87baa139ed56a5b397c88d23d934e46bbc284ec  rollback-01b1-restore.sh' | sha256sum -c -
cd "$GITHUB_WORKSPACE"
step restore bash "$RUNNER_TEMP/rollback-01b1-restore.sh"
check() {
  version 0074_device_withdrawal
  test "$(pg 'SELECT epoch FROM inv.control_epoch WHERE singleton')" = "$INV_RECOVERY_EPOCH"
}
step verify-restored check
cp "$INV_RELEASE_BACKUP_RECEIPT" "$PRIVATE/stale.json"
legacy() {
  bash -euo pipefail -c '
    set -a; . "$PRIVATE/previous.env"; set +a
    export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${1:?}" INV_RELEASE_APPROVED_SHA="${1:?}"
    export INV_RELEASE_BACKUP_RECEIPT="${2:?}" INV_RELEASE_ROLLBACK_MANIFEST="${3:?}"
    INV_RELEASE_LEGACY_FOUR=1 bash deploy/release/pc3-services.sh preflight 2>"$PRIVATE/preview"
    cat "$PRIVATE/preview"
    grep -Fxq "Data recreation required. Review backup and outage before INV_RECREATE_DATA=$4." "$PRIVATE/preview"
    INV_RELEASE_LEGACY_FOUR=1 INV_RECREATE_DATA="postgres minio" bash deploy/release/pc3-services.sh rollback
    unset INV_RELEASE_LEGACY_FOUR INV_RELEASE_ROLLBACK_MANIFEST
    bash deploy/release/pc3-services.sh ps
  ' _ "$PRODUCT" "$1" "$PRIVATE/previous.json" "'postgres minio'"
}
if legacy "$PRIVATE/stale.json" > "$PRIVATE/refusal" 2>&1; then exit 1; fi
cat "$PRIVATE/refusal"
grep -Ei 'fresh|predate|new backup|restart|older|backup.*required' "$PRIVATE/refusal"
snapshot replacement
step new-store-trees-receipt bash tests/pc3_frozen_copy.sh
echo "$pin  $PRIVATE/original/manifest.json" | sha256sum -c -
step rollback legacy "$INV_RELEASE_BACKUP_RECEIPT"
step previous-ready ready
check
for s in control-plane worker postgres minio; do
  test "$(docker inspect -f '{{.State.Running}} {{.Image}}' "saintvision-$s")" = "true $(jq -r --arg s "$s" '.services[$s].imageId' "$PRIVATE/previous.json")"
done
test "$(docker inspect -f '{{.State.Running}}' saintvision-observer)" = false
