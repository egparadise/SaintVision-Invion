#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
umask 077
source tests/failed_upgrade_commands.sh
export PG_CONTAINER=saintvision-postgres STORE_CONTAINER=saintvision-minio TARGET_DB=saintvision
report=dist/failed-upgrade.json
if [[ ${1:-} != resume ]]; then
  jq -n --arg sha "$PRODUCT" '{product:$sha,seconds:{}}' > "$report"
fi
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
ready() { curl -fsS --retry 30 --retry-all-errors --retry-delay 1 http://127.0.0.1:8080/readyz; }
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
  INV_RELEASE_INSPECTION_DSN="${INV_MIGRATION_DSN/+psycopg/}" python tools/role_release_manifest.py inspect --expect candidate-five --manifest "$PRIVATE/candidate.json" > "$PRIVATE/candidate-verdict"
  jq -e '.status=="VERIFIED" and .configuration=="candidate-five" and (.services|length)==5' "$PRIVATE/candidate-verdict"
}
roles_ready() { python tools/check_migration_roles.py > "$PRIVATE/ready-roles.json"; }
if [[ ${1:-} == resume ]]; then
  source tests/failed_upgrade_resume.sh
  exit 0
fi
export PRESERVE_SUFFIX=20000101_000000
step initial-role-check roles_ready
step initial-revision version 0074_device_withdrawal
metadata > "$PRIVATE/original-meta"
snapshot original
pin=$EXPECTED_MANIFEST_SHA256
export INV_WORKSPACE_BACKUP_DIR=$PRIVATE
step frozen-copy bash tests/pc3_frozen_copy.sh
approved=postgres
reject_bad_lists "postgres minio"
step preview before_migration "$approved" | tee "$PRIVATE/preview.log"
test "$(tail -n 1 "$PRIVATE/preview.log")" = PRE_MIGRATION_LIST_CONFIRMED
step role-recheck roles_ready
step revision-recheck version 0074_device_withdrawal
step upgrade python -m alembic upgrade head
version 0089_project_authority
id=$(docker inspect -f '{{.Id}}' saintvision-postgres)
for invalid in "postgres minio" "minio postgres" minio; do
  if start_candidate "$invalid" > "$PRIVATE/refusal.log" 2>&1; then exit 1; else test "$?" = 2; fi
  test "$id" = "$(docker inspect -f '{{.Id}}' saintvision-postgres)"
done
step candidate-up start_candidate "$approved" | tee "$PRIVATE/up.log"
grep -Fxq CANDIDATE_UP_CONFIRMED "$PRIVATE/up.log"
test "$id" != "$(docker inspect -f '{{.Id}}' saintvision-postgres)"
step candidate-ready ready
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
step compare-receipt compare_receipt "$PRIVATE/stale.json" | tee "$PRIVATE/compared"
grep -Fxq "$(jq -er .backupCompletedAt "$PRIVATE/stale.json")" "$PRIVATE/compared"
jq 'del(.backupCompletedAt)' "$PRIVATE/stale.json" > "$PRIVATE/no-time.json"
if compare_receipt "$PRIVATE/no-time.json" > "$PRIVATE/missing.log" 2>&1; then exit 1; else rc=$?; fi
test "$rc" -eq 4
echo "Missing timestamp refused by jq ($rc)"
python - "$PRIVATE/stale.json" <<'PY'
from datetime import datetime
import json,sys,subprocess,os
completed=datetime.fromisoformat(json.load(open(sys.argv[1]))["backupCompletedAt"])
started=datetime.fromisoformat(subprocess.check_output(["docker","inspect","--format","{{.State.StartedAt}}",os.environ["PG_CONTAINER"]],text=True).strip())
assert started > completed
PY
fresh_receipt() {
  local label=$1
  snapshot "$label"
  test "$(jq -er .sourceOid "$BACKUP_DIR/manifest.json")" != "$(jq -er .sourceOid "$PRIVATE/original/manifest.json")"
  export INV_WORKSPACE_BACKUP_DIR="$PRIVATE/$label-copy"
  mkdir -m 700 "$INV_WORKSPACE_BACKUP_DIR"
  export INV_RELEASE_BACKUP_RECEIPT="$INV_WORKSPACE_BACKUP_DIR/receipt.json"
  cp "$PRIVATE/stale.json" "$INV_RELEASE_BACKUP_RECEIPT"
  step "$label-store-trees-receipt" env PRIVATE="$INV_WORKSPACE_BACKUP_DIR" bash tests/pc3_frozen_copy.sh
  echo "$pin  $PRIVATE/original/manifest.json" | sha256sum -c -
  test "$(jq -r .archiveSha256 "$PRIVATE/original/manifest.json")" = "$(sha256sum "$PRIVATE/original/snapshot.dump" | cut -d' ' -f1)"
}
data_ids() { docker inspect -f '{{.Id}}' "$PG_CONTAINER" "$STORE_CONTAINER"; }
fresh_receipt replacement
before=$(data_ids)
if [[ ${REHEARSE_RETRY:-1} == 1 ]]; then
  interrupted() {
    # Reserve only the disposable fixture's loopback listener while Compose
    # replaces the data services. Release it before repeating the stop step.
    python - <<'PY'
import socket, subprocess
with socket.create_server(("127.0.0.1", 8080)):
    proc = subprocess.run(["bash", "-euo", "pipefail", "-c",
        'source tests/failed_upgrade_commands.sh; legacy "$INV_RELEASE_BACKUP_RECEIPT" "postgres minio"'],
        capture_output=True, text=True)
    assert proc.returncode and any(msg in (proc.stdout+proc.stderr).lower()
        for msg in ("address already in use", "port is already allocated")), proc.returncode
PY
    test "$(data_ids | head -1)" != "$(head -1 <<< "$before")"
    test "$(data_ids | tail -1)" != "$(tail -1 <<< "$before")"
  }
  step failed-rollback interrupted
  step retry-stop stop_candidate
  check
  step retry-starts compare_receipt "$INV_RELEASE_BACKUP_RECEIPT"
  fresh_receipt retry
  before=$(data_ids)
  step rollback legacy "$INV_RELEASE_BACKUP_RECEIPT" none
  test "$(data_ids)" = "$before"
else
  step rollback legacy "$INV_RELEASE_BACKUP_RECEIPT" "postgres minio"
  test "$(data_ids)" != "$before"
fi
step previous-ready ready
check
for s in control-plane worker postgres minio; do
  test "$(docker inspect -f '{{.State.Running}} {{.Image}}' "saintvision-$s")" = "true $(jq -r --arg s "$s" '.services[$s].imageId' "$PRIVATE/previous.json")"
done
test "$(docker inspect -f '{{.State.Running}}' saintvision-observer)" = false
