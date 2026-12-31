#!/usr/bin/env bash
set -euo pipefail

# 01b-1 rollback restore & rename-swap script (same PostgreSQL 16 server).
# Always run as a standalone file (never wrap with && inside a subshell):
#   bash rollback-01b1-restore.sh
# Required env: BACKUP_DIR, EXPECTED_MANIFEST_SHA256, EXPECTED_RECOVERY_EPOCH
# Optional env: PG_CONTAINER (default saintvision-postgres), TARGET_DB (default saintvision),
#               PRESERVE_SUFFIX (default UTC YYYYMMDD_HHMMSS)

: "${BACKUP_DIR:?BACKUP_DIR 미설정}"
: "${EXPECTED_MANIFEST_SHA256:?EXPECTED_MANIFEST_SHA256 미설정}"
: "${EXPECTED_RECOVERY_EPOCH:?EXPECTED_RECOVERY_EPOCH 미설정}"
PG_CONTAINER="${PG_CONTAINER:-saintvision-postgres}"
TARGET_DB="${TARGET_DB:-saintvision}"
PRESERVE_SUFFIX="${PRESERVE_SUFFIX:-$(date -u +%Y%m%d_%H%M%S)}"
PRESERVE_DB="${TARGET_DB}_preserved_${PRESERVE_SUFFIX}"
STAGE_DB="${TARGET_DB}_restore_stage_$$"
SWAPPED=0
STAGE_CREATED=0

[[ "$EXPECTED_MANIFEST_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo "invalid EXPECTED_MANIFEST_SHA256" >&2; exit 2; }
[[ "$TARGET_DB" =~ ^[a-z0-9_]+$ && "$PRESERVE_DB" =~ ^[a-z0-9_]+$ && "$STAGE_DB" =~ ^[a-z0-9_]+$ ]] || { echo "invalid db identifier" >&2; exit 2; }
test -f "$BACKUP_DIR/manifest.json"
test ! -L "$BACKUP_DIR/manifest.json"
test -f "$BACKUP_DIR/snapshot.dump"
test ! -L "$BACKUP_DIR/snapshot.dump"

# (1) 세 가지 백업 무결성·가독성 확인 (하나라도 실패하면 운영 DB 무변경 즉시 중단)
printf '%s  %s\n' "$EXPECTED_MANIFEST_SHA256" "$BACKUP_DIR/manifest.json" | sha256sum -c -
ARCHIVE_SHA="$(jq -er '.archiveSha256 | strings' "$BACKUP_DIR/manifest.json")"
[[ "$ARCHIVE_SHA" =~ ^[0-9a-f]{64}$ ]] || { echo "invalid archiveSha256" >&2; exit 2; }
ARCHIVE_BYTES="$(jq -er '.archiveBytes | numbers' "$BACKUP_DIR/manifest.json")"
test "$(stat -c %s "$BACKUP_DIR/snapshot.dump")" = "$ARCHIVE_BYTES"
printf '%s  %s\n' "$ARCHIVE_SHA" "$BACKUP_DIR/snapshot.dump" | sha256sum -c -
docker exec -i "$PG_CONTAINER" pg_restore --list < "$BACKUP_DIR/snapshot.dump" >/dev/null
test "$(jq -er '.format' "$BACKUP_DIR/manifest.json")" = "pc3-pg16-v1"
test "$(jq -er '.revision' "$BACKUP_DIR/manifest.json")" = "0074_device_withdrawal"
test "$(jq -er '.properties.owner' "$BACKUP_DIR/manifest.json")" = "postgres"

# (2) 대상 DB 정체(sourceOid·systemIdentifier) 및 이름 충돌 확인 (오대상 방어)
EXPECTED_OID="$(jq -er '.sourceOid' "$BACKUP_DIR/manifest.json")"
EXPECTED_SYSID="$(jq -er '.operational.systemIdentifier | strings' "$BACKUP_DIR/manifest.json")"
ACTUAL_TARGET_ID="$(printf '%s\n' "SELECT d.oid::text || '|' || s.system_identifier::text FROM pg_database d, pg_control_system() s WHERE d.datname = :'target_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v target_db="$TARGET_DB" -At)"
test "$ACTUAL_TARGET_ID" = "${EXPECTED_OID}|${EXPECTED_SYSID}"
printf '%s\n' "SELECT count(*) FROM pg_database WHERE datname IN (:'preserve_db', :'stage_db');" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v preserve_db="$PRESERVE_DB" -v stage_db="$STAGE_DB" -At | grep -qx 0

# (3) PGDATA 디스크 여유 확인 (databaseBytes * 2 + 512 MiB 이상 필수)
DB_BYTES="$(jq -er '.databaseBytes | numbers' "$BACKUP_DIR/manifest.json")"
[[ "$DB_BYTES" =~ ^[0-9]+$ && "$DB_BYTES" -gt 0 ]] || { echo "invalid databaseBytes: $DB_BYTES" >&2; exit 2; }
REQ_BYTES=$(( DB_BYTES * 2 + 536870912 ))
PGDATA_DIR="$(docker exec "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc "SHOW data_directory;")"
AVAIL_BYTES="$(docker exec "$PG_CONTAINER" sh -eu -c 'df -Pk "$1" | awk "NR==2 {print \$4 * 1024}"' _ "$PGDATA_DIR")"
[[ "$AVAIL_BYTES" =~ ^[0-9]+$ ]] || { echo "failed to read PGDATA free bytes" >&2; exit 2; }
if (( AVAIL_BYTES < REQ_BYTES )); then
  echo "PGDATA free space insufficient: avail=${AVAIL_BYTES} required=${REQ_BYTES}" >&2
  exit 2
fi

# (4) 교체 전 기존 운영 DB의 원래 연결 한도 기록 (3~5번 실패 시 원복용)
ORIG_CONNLIMIT="$(printf '%s\n' "SELECT datconnlimit::text FROM pg_database WHERE datname = :'target_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v target_db="$TARGET_DB" -At)"
[[ "$ORIG_CONNLIMIT" =~ ^-?[0-9]+$ ]] || { echo "invalid original datconnlimit: $ORIG_CONNLIMIT" >&2; exit 2; }

cleanup_stage() {
  if [[ "$SWAPPED" -eq 0 && "$STAGE_CREATED" -eq 1 ]]; then
    printf '%s\n%s\n' \
      "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :'stage_db' AND pid <> pg_backend_pid();" \
      'DROP DATABASE IF EXISTS :"stage_db";' \
      | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v stage_db="$STAGE_DB" >/dev/null 2>&1 || true
  fi
}
trap cleanup_stage EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# (5) manifest.json properties로 임시 DB 생성 후 pg_restore 전 properties 8개 필드 완전 일치 확인
ENC="$(jq -er '.properties.encoding' "$BACKUP_DIR/manifest.json")"
COL="$(jq -er '.properties.collate' "$BACKUP_DIR/manifest.json")"
CTY="$(jq -er '.properties.ctype' "$BACKUP_DIR/manifest.json")"
PROV="$(jq -er '.properties.provider' "$BACKUP_DIR/manifest.json")"
ICU="$(jq -r '.properties.icu // ""' "$BACKUP_DIR/manifest.json")"
RULES="$(jq -r '.properties.rules // ""' "$BACKUP_DIR/manifest.json")"
COLLVER="$(jq -r '.properties.collationVersion // ""' "$BACKUP_DIR/manifest.json")"
test "$ENC" = "UTF8"
test -z "$RULES"
STAGE_CREATED=1
case "$PROV" in
  i)
    test -n "$ICU"
    printf '%s\n' 'CREATE DATABASE :"stage_db" WITH OWNER postgres TEMPLATE template0 CONNECTION LIMIT 0 ENCODING :'\''enc'\'' LC_COLLATE :'\''col'\'' LC_CTYPE :'\''cty'\'' LOCALE_PROVIDER icu ICU_LOCALE :'\''icu'\'';' \
      | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 \
        -v stage_db="$STAGE_DB" -v enc="$ENC" -v col="$COL" -v cty="$CTY" -v icu="$ICU"
    ;;
  c)
    printf '%s\n' 'CREATE DATABASE :"stage_db" WITH OWNER postgres TEMPLATE template0 CONNECTION LIMIT 0 ENCODING :'\''enc'\'' LC_COLLATE :'\''col'\'' LC_CTYPE :'\''cty'\'' LOCALE_PROVIDER libc;' \
      | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 \
        -v stage_db="$STAGE_DB" -v enc="$ENC" -v col="$COL" -v cty="$CTY"
    ;;
  *)
    echo "unsupported locale provider: $PROV" >&2; exit 2
    ;;
esac

EXPECTED_PROPS="${ENC}|${COL}|${CTY}|${PROV}|${ICU}|${RULES}|${COLLVER}|postgres"
ACTUAL_PROPS="$(printf '%s\n' "SELECT pg_encoding_to_char(encoding) || '|' || datcollate || '|' || datctype || '|' || datlocprovider::text || '|' || coalesce(daticulocale, '') || '|' || coalesce(daticurules, '') || '|' || coalesce(datcollversion, '') || '|' || pg_get_userbyid(datdba) FROM pg_database WHERE datname = :'stage_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v stage_db="$STAGE_DB" -At)"
test "$ACTUAL_PROPS" = "$EXPECTED_PROPS"

# (6) 임시 DB에 pg_restore 적재 후 버전·control_epoch 및 manifest.inventory(표 목록·행 수·순번) 전수 대조
docker exec -i "$PG_CONTAINER" pg_restore -U postgres -d "$STAGE_DB" --exit-on-error < "$BACKUP_DIR/snapshot.dump"
RESTORED_CHECK="$(docker exec "$PG_CONTAINER" psql -U postgres -d "$STAGE_DB" -X -v ON_ERROR_STOP=1 -Atqc \
  "SELECT (SELECT count(*)::text FROM public.alembic_version) || '|' || (SELECT version_num FROM public.alembic_version) || '|' || (SELECT count(*)::text FROM inv.control_epoch WHERE singleton) || '|' || (SELECT epoch::text FROM inv.control_epoch WHERE singleton);")"
test "$RESTORED_CHECK" = "1|0074_device_withdrawal|1|${EXPECTED_RECOVERY_EPOCH}"

EXPECTED_INV="$(jq -ce '{foreignTables: 0, tables: (.inventory.tables // []), sequences: (.inventory.sequences // [])}' "$BACKUP_DIR/manifest.json")"
printf '%s\n' "$EXPECTED_INV" | jq -e '(.tables | type == "array") and (.tables | length > 0) and (.sequences | type == "array")' >/dev/null
INV_SQL="WITH objs AS (
  SELECT n.nspname, c.relname, c.relkind
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
     AND c.relkind IN ('r','p','S','m','f')
),
ft AS (SELECT count(*) AS n FROM objs WHERE relkind = 'f'),
tbls AS (
  SELECT coalesce(jsonb_agg(
    jsonb_build_array(
      nspname,
      relname,
      ((xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM ONLY %I.%I', nspname, relname), false, true, '')))[1]::text)::bigint
    ) ORDER BY nspname COLLATE \"C\", relname COLLATE \"C\"
  ), '[]'::jsonb) AS arr
    FROM objs WHERE relkind IN ('r','p','m')
),
seqs AS (
  SELECT coalesce(jsonb_agg(
    jsonb_build_array(
      nspname,
      relname,
      ((xpath('/row/last_value/text()', x))[1]::text)::bigint,
      ((xpath('/row/is_called/text()', x))[1]::text)::boolean
    ) ORDER BY nspname COLLATE \"C\", relname COLLATE \"C\"
  ), '[]'::jsonb) AS arr
    FROM (
      SELECT nspname, relname,
             query_to_xml(format('SELECT last_value, is_called FROM %I.%I', nspname, relname), false, true, '') AS x
        FROM objs WHERE relkind = 'S'
    ) s
)
SELECT jsonb_build_object('foreignTables', ft.n, 'tables', tbls.arr, 'sequences', seqs.arr)::text
  FROM ft, tbls, seqs;"
RAW_INV="$(printf '%s\n' "$INV_SQL" | docker exec -i "$PG_CONTAINER" psql -U postgres -d "$STAGE_DB" -X -v ON_ERROR_STOP=1 -At)"
ACTUAL_INV="$(printf '%s\n' "$RAW_INV" | jq -ce '{foreignTables, tables, sequences}')"
printf '%s\n' "$ACTUAL_INV" | jq -e '(.foreignTables == 0) and (.tables | length > 0)' >/dev/null
if [[ "$ACTUAL_INV" != "$EXPECTED_INV" ]]; then
  echo "inventory mismatch between restored stage DB and manifest.json (tables/row counts/sequences)" >&2
  exit 2
fi

# (7) 모든 검증 통과 뒤에만 운영 DB를 DROP하지 않고 단일 트랜잭션으로 이름 변경 보관 후 교체
printf '%s\n%s\n%s\n%s\n%s\n%s\n' \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN (:'target_db', :'stage_db') AND pid <> pg_backend_pid();" \
  'BEGIN;' \
  'ALTER DATABASE :"target_db" RENAME TO :"preserve_db";' \
  'ALTER DATABASE :"preserve_db" CONNECTION LIMIT 0;' \
  'ALTER DATABASE :"stage_db" RENAME TO :"target_db";' \
  'COMMIT;' \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 \
    -v target_db="$TARGET_DB" -v preserve_db="$PRESERVE_DB" -v stage_db="$STAGE_DB"
SWAPPED=1
echo "ROLLBACK_RESTORE_OK target=${TARGET_DB} preserved=${PRESERVE_DB} preservedOriginalConnectionLimit=${ORIG_CONNLIMIT}"
