# Isolated runner only. The saved database is the original fixture, renamed by the swap.
held=saintvision_preserved_20000101_000000
blocked() {
  local rc=0
  python tools/check_migration_roles.py > "$PRIVATE/blocked.json" || rc=$?
  test "$rc" = 1
  jq -e --arg db "$held" '
    .ready==false and .revision=="0074_device_withdrawal" and
    ([.existing[].problems[]]|unique==["has_rights","owns_objects"]) and
    ([.existing[].used[]]|length>0 and all(.database==$db))' "$PRIVATE/blocked.json" >/dev/null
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
cp "$RUNNER_TEMP/restore/tools/pc3_restore.py" tools/pc3_restore.py
step retire-fixture python tests/retire_fixture.py
step roles-clear roles_ready
step rerun-revision version 0074_device_withdrawal
snapshot rerun
export INV_WORKSPACE_BACKUP_DIR="$PRIVATE/rerun-copy"
mkdir -m 700 "$INV_WORKSPACE_BACKUP_DIR"
export INV_RELEASE_BACKUP_RECEIPT="$INV_WORKSPACE_BACKUP_DIR/receipt.json"
cp "$PRIVATE/stale.json" "$INV_RELEASE_BACKUP_RECEIPT"
step rerun-copy env PRIVATE="$INV_WORKSPACE_BACKUP_DIR" bash tests/pc3_frozen_copy.sh
step rerun-preview bash deploy/release/pc3-services.sh preflight 2>&1 | tee "$PRIVATE/second-preview"
grep -Fq "INV_RECREATE_DATA='postgres minio'" "$PRIVATE/second-preview"
step rerun-roles roles_ready
step rerun-upgrade python -m alembic upgrade head
step rerun-version version 0089_project_authority
step rerun-start env INV_RECREATE_DATA="postgres minio" bash deploy/release/pc3-services.sh up
step rerun-ready ready
step rerun-inspect inspect_candidate
version 0089_project_authority
jq '.reupgradeVerified=true | .rolesReadyAfterRetirement=true' "$report" > "$report.tmp"
mv "$report.tmp" "$report"
