#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
umask 077
source tests/failed_upgrade_commands.sh
export PG_CONTAINER=saintvision-postgres STORE_CONTAINER=saintvision-minio TARGET_DB=saintvision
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
metadata > "$PRIVATE/original-meta"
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
sed -n '/^bash -euo pipefail -c .*CANDIDATE.$/,/^)" <\/dev\/null$/p' deploy/release/README.md > "$PRIVATE/start"
test -s "$PRIVATE/start"
step candidate-up bash "$PRIVATE/start" | tee "$PRIVATE/up.log"
grep -Fxq CANDIDATE_UP_CONFIRMED "$PRIVATE/up.log"
test "$id" != "$(docker inspect -f '{{.Id}}' saintvision-postgres)"
ready() { curl -fsS --retry 30 --retry-all-errors --retry-delay 1 http://127.0.0.1:8080/readyz; }
step candidate-ready ready
inspect_candidate() {
  python - "$PRIVATE" <<'PY'
import json,os,subprocess,sys
from pathlib import Path
root=Path(sys.argv[1])
m=json.loads((root/"previous.json").read_text())
m.update(sourceSha=os.environ["PRODUCT"], alembicVersion="0089_project_authority")
for service in ["control-plane","worker","observer"]:
    image=os.environ["INV_RELEASE_COMPOSE_PROJECT"]+"-"+service
    expected=subprocess.check_output(["docker","image","inspect","-f","{{.Id}}",image],text=True).strip()
    m["services"][service]=dict(container="saintvision-"+service,imageId=expected)
(root/"candidate.json").write_text(json.dumps(m))
PY
  INV_RELEASE_INSPECTION_DSN="${INV_MIGRATION_DSN/+psycopg/}" python tools/role_release_manifest.py inspect --manifest "$PRIVATE/candidate.json" > "$PRIVATE/candidate-verdict"
  jq -e '.status=="VERIFIED" and (.services|length)==5' "$PRIVATE/candidate-verdict"
}
step inspect-candidate inspect_candidate
echo 'Simulated failure before reopening writes. No upload or alarm timers installed.'
step stop stop_candidate
for service in control-plane worker observer; do
  test "$(docker inspect -f '{{.State.Running}}' "saintvision-$service")" = false
done
export EXPECTED_RECOVERY_EPOCH="$INV_RECOVERY_EPOCH"
step inspect-original check_input
step restore restore_original
restore_limit() {
  # The synthetic source has default database ACL, no overrides and unlimited connections.
  test "$(jq -er '.operational.connectionLimit' "$BACKUP_DIR/manifest.json")" = -1
  test "$(jq -er '.operational.settings | length' "$BACKUP_DIR/manifest.json")" = 0
  docker exec "$PG_CONTAINER" psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 -c "ALTER DATABASE $TARGET_DB CONNECTION LIMIT -1"
}
step restore-limit restore_limit
check() {
  metadata > "$PRIVATE/returned-meta"
  cmp "$PRIVATE/original-meta" "$PRIVATE/returned-meta"
  version 0074_device_withdrawal
  test "$(pg 'SELECT epoch FROM inv.control_epoch WHERE singleton')" = "$INV_RECOVERY_EPOCH"
}
step verify-restored check
cp "$INV_RELEASE_BACKUP_RECEIPT" "$PRIVATE/stale.json"
step compare-receipt compare_receipt "$PRIVATE/stale.json"
python - "$PRIVATE/stale.json" <<'PY'
from datetime import datetime
import json,sys,subprocess,os
completed=datetime.fromisoformat(json.load(open(sys.argv[1]))["backupCompletedAt"])
started=datetime.fromisoformat(subprocess.check_output(["docker","inspect","--format","{{.State.StartedAt}}",os.environ["PG_CONTAINER"]],text=True).strip())
assert started > completed
PY
mkdir "$PRIVATE/first-copy"
cp "$PRIVATE/"{current.tar,current.dump,objects.tar,working.tar,restore.tar,stale.json} "$PRIVATE/first-copy/"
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
