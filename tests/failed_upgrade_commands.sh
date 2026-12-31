# Hosted fixture substitutions only. Source SHA-256 d36ab063ac9e8776ea4abc7993d84be94227dd6e5c5221d3ffb46e0096a1f065

stop_candidate() {
  bash -euo pipefail -c '
    cd "${1:?후보 저장소 폴더 미지정}"
    set -a; . "$PRIVATE/previous.env"; set +a
    : "${INV_RELEASE_COMPOSE_PROJECT:?INV_RELEASE_COMPOSE_PROJECT 미설정}"
    docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml stop control-plane worker observer
    if systemctl cat sv-alarm-check.timer >/dev/null 2>&1; then
      sudo systemctl disable --now sv-alarm-check.timer
    fi
    if systemctl cat sv-alarm-check.service >/dev/null 2>&1; then
      sudo systemctl stop sv-alarm-check.service
    fi
    for u in sv-upload-maintain.timer sv-upload-writer.timer sv-upload-maintain.service sv-upload-writer.service; do
      if systemctl cat "$u" >/dev/null 2>&1; then
        sudo systemctl stop "$u"
      fi
    done
    for u in sv-alarm-check.service sv-upload-maintain.service sv-upload-writer.service; do
      if systemctl cat "$u" >/dev/null 2>&1; then
        test "$(systemctl is-active "$u" || true)" != "active"
      fi
    done
  ' _ "$GITHUB_WORKSPACE"
}

check_input() {
  (
    set -euo pipefail
    : "${BACKUP_DIR:?}" "${EXPECTED_MANIFEST_SHA256:?}"
    PG_CONTAINER="${PG_CONTAINER:-"$PG_CONTAINER"}"
    test -f "$BACKUP_DIR/manifest.json"
    test ! -L "$BACKUP_DIR/manifest.json"
    test -f "$BACKUP_DIR/snapshot.dump"
    test ! -L "$BACKUP_DIR/snapshot.dump"
    printf '%s  %s\n' "$EXPECTED_MANIFEST_SHA256" "$BACKUP_DIR/manifest.json" | sha256sum -c -
    printf '%s  %s\n' "$(jq -er '.archiveSha256 | strings' "$BACKUP_DIR/manifest.json")" "$BACKUP_DIR/snapshot.dump" | sha256sum -c -
    docker exec -i "$PG_CONTAINER" pg_restore --list < "$BACKUP_DIR/snapshot.dump" >/dev/null
    jq '{format, revision, sourceOid, databaseBytes, properties}' "$BACKUP_DIR/manifest.json"
  )
}

restore_original() {
  printf '%s  %s\n' '63d0d25f4e2865b85d1984c5e87baa139ed56a5b397c88d23d934e46bbc284ec' "$RUNNER_TEMP/rollback-01b1-restore.sh" | sha256sum -c - \
    && bash "$RUNNER_TEMP/rollback-01b1-restore.sh"
}

metadata() {
  (
    set -euo pipefail
    docker exec "$PG_CONTAINER" psql -U postgres -d "$TARGET_DB" -X -v ON_ERROR_STOP=1 -Atqc \
      "SELECT current_database() || '|' || (SELECT count(*)::text FROM public.alembic_version) || '|' || (SELECT version_num FROM public.alembic_version) || '|' || (SELECT count(*)::text FROM inv.control_epoch WHERE singleton) || '|' || (SELECT epoch::text FROM inv.control_epoch WHERE singleton)"
    docker exec "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc \
      "SELECT pg_get_userbyid(datdba), datacl, datconnlimit FROM pg_database WHERE datname='$TARGET_DB';"
    docker exec "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc \
      "SELECT setrole::regrole, setconfig FROM pg_db_role_setting WHERE setdatabase=(SELECT oid FROM pg_database WHERE datname='$TARGET_DB');"
  )
}

compare_receipt() {
  bash -euo pipefail -c '
    receipt="${1:?원래 영수증 경로 미지정}"
    docker inspect --format "{{.Name}} startedAt={{.State.StartedAt}}" "$PG_CONTAINER" "$STORE_CONTAINER"
    jq -r ".backupCompletedAt // "MISSING"" "$receipt"
  ' _ "$1"
}

legacy() {
  bash -euo pipefail -c '
    cd "${1:?후보 저장소 폴더 미지정}"
    set -a; . "$PRIVATE/previous.env"; set +a
    export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${2:?}" INV_RELEASE_APPROVED_SHA="${2:?}"
    export INV_RELEASE_BACKUP_RECEIPT="${3:?}" INV_RELEASE_ROLLBACK_MANIFEST="${4:?}"
    expected_recreate="${5:?preflight 기대 재생성 목록 미지정(예: postgres minio 또는 none)}"
    pf_out="$(INV_RELEASE_LEGACY_FOUR=1 bash deploy/release/pc3-services.sh preflight 2>&1)"
    printf "%s\n" "$pf_out"
    if [[ "$expected_recreate" == "none" ]]; then
      grep -Fq "Data recreation not required." <<< "$pf_out" || { echo "preflight 재생성 목록 불일치 — rollback 중단" >&2; exit 2; }
      INV_RELEASE_LEGACY_FOUR=1 bash deploy/release/pc3-services.sh rollback
    else
      grep -Fq "INV_RECREATE_DATA='\''$expected_recreate'\''" <<< "$pf_out" || { echo "preflight 재생성 목록 불일치 — rollback 중단" >&2; exit 2; }
      INV_RELEASE_LEGACY_FOUR=1 INV_RECREATE_DATA="$expected_recreate" bash deploy/release/pc3-services.sh rollback
    fi
    unset INV_RELEASE_LEGACY_FOUR INV_RELEASE_ROLLBACK_MANIFEST INV_RECREATE_DATA
    bash deploy/release/pc3-services.sh ps
  ' _ "$GITHUB_WORKSPACE" "$PRODUCT" "$1" "$PRIVATE/previous.json" 'postgres minio'
}

swapback() {
  printf '%s  %s\n' '8fc0fab42b9b483d600aff8265b4a3a4e8f3f517bf1d6e2c7e57f92098862c65' "$RUNNER_TEMP/rollback-01b1-swapback.sh" | sha256sum -c - \
    && bash "$RUNNER_TEMP/rollback-01b1-swapback.sh"
}
