(
  set -euo pipefail
  : "${BACKUP_DIR:?}" "${EXPECTED_MANIFEST_SHA256:?}"
  PG_CONTAINER="${PG_CONTAINER:-saintvision-postgres}"
  test -f "$BACKUP_DIR/manifest.json" && test ! -L "$BACKUP_DIR/manifest.json"
  test -f "$BACKUP_DIR/snapshot.dump" && test ! -L "$BACKUP_DIR/snapshot.dump"
  printf '%s  %s\n' "$EXPECTED_MANIFEST_SHA256" "$BACKUP_DIR/manifest.json" | sha256sum -c -
  printf '%s  %s\n' "$(jq -er '.archiveSha256 | strings' "$BACKUP_DIR/manifest.json")" "$BACKUP_DIR/snapshot.dump" | sha256sum -c -
  docker exec -i "$PG_CONTAINER" pg_restore --list < "$BACKUP_DIR/snapshot.dump" >/dev/null
  jq '{format, revision, sourceOid, databaseBytes, properties}' "$BACKUP_DIR/manifest.json"
)
