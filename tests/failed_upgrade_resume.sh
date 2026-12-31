# Isolated runner only. The saved database is the original fixture, renamed by the swap.
held=saintvision_preserved_20000101_000000
blocked() {
  local rc=0
  python tools/check_migration_roles.py > "$PRIVATE/blocked.json" || rc=$?
  test "$rc" = 1 || { echo "Unexpected role check result" >&2; exit 1; }
  jq -e --arg db "$held" '
    .ready==false and .revision=="0074_device_withdrawal" and
    ([.existing[].problems[]]|unique==["has_rights","owns_objects"]) and
    ([.existing[].used[]]|length>0 and all(.database==$db))' "$PRIVATE/blocked.json" >/dev/null || { echo "Unexpected reason for role refusal" >&2; exit 1; }
}
step expected-stop blocked
jq '.rollbackVerified=true | .upgradeBlockedByPreservedDatabase=true' "$report" > "$report.tmp"
mv "$report.tmp" "$report"
step freeze-again stop_candidate
version 0074_device_withdrawal
sed "s/^dbname=saintvision$/dbname=$held/" "$PRIVATE/service" > "$PRIVATE/held.service"
export BACKUP_DIR="$PRIVATE/held"
save_held() {
  PGSERVICE=source PGSERVICEFILE="$PRIVATE/held.service" python "$tool" backup --revision 0089_project_authority --directory "$BACKUP_DIR" > "$BACKUP_DIR.transfer"
}
step held-backup save_held
step held-independent isolated
remove_fixture() {
  test "$RUNNER_ENVIRONMENT" = github-hosted && test "$GITHUB_ACTIONS" = true || exit 2
  test "$INV_RELEASE_COMPOSE_PROJECT" = pc3fixture
  test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$PG_CONTAINER")" = pc3fixture
  jq -e '.pinConfirmed and .contentMatched and .ownerAclMatched and .sequencesMatched and .rowCountsMatched and .databasePropertiesMatched and .removed and .revision=="0089_project_authority"' "$BACKUP_DIR.checked" >/dev/null
  for pair in manifest.json:manifestSha256 snapshot.dump:archiveSha256; do
    test "$(sha256sum "$BACKUP_DIR/${pair%:*}" | cut -d' ' -f1)" = "$(jq -er ".${pair#*:}" "$BACKUP_DIR.checked")"
  done
  local oid system
  oid=$(jq -er '.sourceOid' "$PRIVATE/original/manifest.json")
  system=$(jq -er '.operational.systemIdentifier' "$PRIVATE/original/manifest.json")
  test "$(jq -er '.sourceOid' "$BACKUP_DIR/manifest.json")" = "$oid"
  test "$(jq -er '.operational.systemIdentifier' "$BACKUP_DIR/manifest.json")" = "$system"
  test "$(pg "SELECT oid,system_identifier FROM pg_database,pg_control_system() WHERE datname='$held' AND datconnlimit=0 AND datdba='postgres'::regrole")" = "$oid|$system"
  # Only the synthetic GitHub fixture is removed here. Never run this on a field host.
  docker exec "$PG_CONTAINER" dropdb -U postgres saintvision_preserved_20000101_000000
}
step retire-fixture remove_fixture
step roles-clear roles_ready
step rerun-revision version 0074_device_withdrawal
snapshot rerun
export INV_WORKSPACE_BACKUP_DIR="$PRIVATE/rerun-copy"
mkdir -m 700 "$INV_WORKSPACE_BACKUP_DIR"
export INV_RELEASE_BACKUP_RECEIPT="$INV_WORKSPACE_BACKUP_DIR/receipt.json"
cp "$PRIVATE/stale.json" "$INV_RELEASE_BACKUP_RECEIPT"
step rerun-copy env PRIVATE="$INV_WORKSPACE_BACKUP_DIR" bash tests/pc3_frozen_copy.sh
approved="postgres minio"
reject_bad_lists "postgres"
step rerun-preview before_migration "$approved" | tee "$PRIVATE/rerun-preview.log"
test "$(tail -n 1 "$PRIVATE/rerun-preview.log")" = PRE_MIGRATION_LIST_CONFIRMED
step rerun-roles roles_ready
step rerun-upgrade python -m alembic upgrade head
step rerun-version version 0089_project_authority
step rerun-start start_candidate "$approved" | tee "$PRIVATE/rerun.log"
grep -Fxq CANDIDATE_UP_CONFIRMED "$PRIVATE/rerun.log"
step rerun-ready ready
step rerun-inspect inspect_candidate
version 0089_project_authority
