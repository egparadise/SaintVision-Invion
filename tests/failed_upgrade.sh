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
echo 'CANDIDATE VERIFIED. No rollback requested in this probe.'
