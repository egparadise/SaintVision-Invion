#!/usr/bin/env bash
set -euo pipefail


: "${BACKUP_DIR:?BACKUP_DIR 미설정}"
: "${EXPECTED_MANIFEST_SHA256:?EXPECTED_MANIFEST_SHA256 미설정}"
: "${EXPECTED_RECOVERY_EPOCH:?EXPECTED_RECOVERY_EPOCH 미설정}"
PG_CONTAINER="${PG_CONTAINER:-trial_one}"
TARGET_DB="${TARGET_DB:-fixture_a}"
PRESERVE_SUFFIX="${PRESERVE_SUFFIX:-$(date -u +%Y%m%d_%H%M%S)}"
PRESERVE_DB="${TARGET_DB}_preserved_${PRESERVE_SUFFIX}"
STAGE_DB="${TARGET_DB}_restore_stage_$(openssl rand -hex 12)"

umask 077
export LC_ALL=C
: "${SWAP_RECORD:?SWAP_RECORD required}"
record_dir=$(dirname -- "$SWAP_RECORD")
[[ "$SWAP_RECORD" == /* && "$SWAP_RECORD" == "$(realpath -m -- "$SWAP_RECORD")" &&
   -d "$record_dir" && "$(stat -c '%u:%a' -- "$record_dir")" == "$EUID:700" ]] ||
  { echo "private absolute record path required" >&2; exit 2; }
db_name() {
  [[ "$1" =~ ^[a-z0-9_]{1,63}$ && "$1" != postgres && "$1" != template[01] ]] ||
    { echo "invalid or reserved database name" >&2; exit 2; }
}
db_name "$TARGET_DB"
db_name "$PRESERVE_DB"
db_name "$STAGE_DB"
[[ ! -e "$SWAP_RECORD" && ! -L "$SWAP_RECORD" ]] || { echo "record already exists" >&2; exit 2; }
[[ "$EXPECTED_MANIFEST_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo "invalid EXPECTED_MANIFEST_SHA256" >&2; exit 2; }
[[ "$TARGET_DB" =~ ^[a-z0-9_]+$ && "$PRESERVE_DB" =~ ^[a-z0-9_]+$ && "$STAGE_DB" =~ ^[a-z0-9_]+$ ]] || { echo "invalid db identifier" >&2; exit 2; }
test -f "$BACKUP_DIR/manifest.json"
test ! -L "$BACKUP_DIR/manifest.json"
test -f "$BACKUP_DIR/snapshot.dump"
test ! -L "$BACKUP_DIR/snapshot.dump"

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

EXPECTED_OID="$(jq -er '.sourceOid' "$BACKUP_DIR/manifest.json")"
EXPECTED_SYSID="$(jq -er '.operational.systemIdentifier | strings' "$BACKUP_DIR/manifest.json")"
ACTUAL_TARGET_ID="$(printf '%s\n' "SELECT d.oid::text || '|' || s.system_identifier::text FROM pg_database d, pg_control_system() s WHERE d.datname = :'target_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v target_db="$TARGET_DB" -At)"
test "$ACTUAL_TARGET_ID" = "${EXPECTED_OID}|${EXPECTED_SYSID}"
printf '%s\n' "SELECT count(*) FROM pg_database WHERE datname IN (:'preserve_db', :'stage_db');" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v preserve_db="$PRESERVE_DB" -v stage_db="$STAGE_DB" -At | grep -qx 0

DB_BYTES="$(jq -er '.databaseBytes | numbers' "$BACKUP_DIR/manifest.json")"
[[ "$DB_BYTES" =~ ^[0-9]+$ && "$DB_BYTES" -gt 0 ]] || { echo "invalid databaseBytes: $DB_BYTES" >&2; exit 2; }
REQ_BYTES=$(( DB_BYTES * 2 + 536870912 ))
PGDATA_DIR="$(docker exec "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -Atqc "SHOW data_directory;")"
AVAIL_BYTES="$(docker exec "$PG_CONTAINER" sh -eu -c 'df -Pk "$1" | awk "NR==2 {printf \"%.0f\", \$4 * 1024}"' _ "$PGDATA_DIR")"
[[ "$AVAIL_BYTES" =~ ^[0-9]+$ ]] || { echo "failed to read PGDATA free bytes" >&2; exit 2; }
if (( AVAIL_BYTES < REQ_BYTES )); then
  echo "PGDATA free space insufficient: avail=${AVAIL_BYTES} required=${REQ_BYTES}" >&2
  exit 2
fi

ORIG_CONNLIMIT="$(printf '%s\n' "SELECT datconnlimit::text FROM pg_database WHERE datname = :'target_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v target_db="$TARGET_DB" -At)"
[[ "$ORIG_CONNLIMIT" =~ ^-?[0-9]+$ ]] || { echo "invalid original datconnlimit: $ORIG_CONNLIMIT" >&2; exit 2; }

ENC="$(jq -er '.properties.encoding' "$BACKUP_DIR/manifest.json")"
COL="$(jq -er '.properties.collate' "$BACKUP_DIR/manifest.json")"
CTY="$(jq -er '.properties.ctype' "$BACKUP_DIR/manifest.json")"
PROV="$(jq -er '.properties.provider' "$BACKUP_DIR/manifest.json")"
ICU="$(jq -r '.properties.icu // ""' "$BACKUP_DIR/manifest.json")"
RULES="$(jq -r '.properties.rules // ""' "$BACKUP_DIR/manifest.json")"
COLLVER="$(jq -r '.properties.collationVersion // ""' "$BACKUP_DIR/manifest.json")"
test "$ENC" = "UTF8"
test -z "$RULES"
trap 'echo "RESTORE_NOT_CONFIRMED: inspect cluster and OIDs before cleanup; possible stage=$STAGE_DB, preserve=$PRESERVE_DB" >&2' EXIT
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

STAGE_OID=$(printf '%s\n' "SELECT d.oid FROM pg_database d, pg_control_system() s WHERE d.datname=:'stage_db' AND s.system_identifier::text=:'sysid' AND datconnlimit=0;" |
  docker exec -i "$PG_CONTAINER" psql -X -U postgres -d postgres -At -v ON_ERROR_STOP=1 -v stage_db="$STAGE_DB" -v sysid="$EXPECTED_SYSID")
[[ "$STAGE_OID" =~ ^[1-9][0-9]*$ && "$EXPECTED_OID" =~ ^[1-9][0-9]*$ && "$STAGE_OID" != "$EXPECTED_OID" ]]
EXPECTED_PROPS="${ENC}|${COL}|${CTY}|${PROV}|${ICU}|${RULES}|${COLLVER}|postgres"
ACTUAL_PROPS="$(printf '%s\n' "SELECT pg_encoding_to_char(encoding) || '|' || datcollate || '|' || datctype || '|' || datlocprovider::text || '|' || coalesce(daticulocale, '') || '|' || coalesce(daticurules, '') || '|' || coalesce(datcollversion, '') || '|' || pg_get_userbyid(datdba) FROM pg_database WHERE datname = :'stage_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v stage_db="$STAGE_DB" -At)"
test "$ACTUAL_PROPS" = "$EXPECTED_PROPS"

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

tmp=$(mktemp -- "$record_dir/.swap.XXXXXXXX")
jq -cn --arg target "$TARGET_DB" --arg preserved "$PRESERVE_DB" \
  --arg systemIdentifier "$EXPECTED_SYSID" --arg sourceOid "$EXPECTED_OID" \
  --arg restoredOid "$STAGE_OID" --arg originalLimit "$ORIG_CONNLIMIT" \
  --arg stage "$STAGE_DB" --arg manifestSha256 "$EXPECTED_MANIFEST_SHA256" \
  '{format:"rollback-01b1-v1",$target,$preserved,$systemIdentifier,$sourceOid,$restoredOid,$originalLimit,$stage,$manifestSha256}' > "$tmp"
sync "$tmp"
ln -T -- "$tmp" "$SWAP_RECORD"
unlink -- "$tmp"
sync "$record_dir"
pin=$(sha256sum < "$SWAP_RECORD")
pin=${pin%% *}
printf 'ROLLBACK_SWAP_INTENT preserved=%s preservedOriginalConnectionLimit=%s swapRecordSha256=%s\n' "$PRESERVE_DB" "$ORIG_CONNLIMIT" "$pin"
docker exec -i "$PG_CONTAINER" psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -v sysid="$EXPECTED_SYSID" -v left_db="$TARGET_DB" -v left_oid="$EXPECTED_OID" -v left_limit="$ORIG_CONNLIMIT" \
  -v right_db="$STAGE_DB" -v right_oid="$STAGE_OID" -v dest_db="$PRESERVE_DB" \
  -v final_limit=0 <<'SQL'
BEGIN;
SET LOCAL search_path = pg_catalog;
LOCK TABLE pg_catalog.pg_database IN SHARE ROW EXCLUSIVE MODE NOWAIT;
SELECT (s.system_identifier::text = :'sysid'
    AND EXISTS (SELECT FROM pg_database WHERE datname = :'left_db' AND oid = :'left_oid'::oid
        AND NOT datistemplate AND datconnlimit = :left_limit)
    AND EXISTS (SELECT FROM pg_database WHERE datname = :'right_db' AND oid = :'right_oid'::oid
        AND NOT datistemplate AND datconnlimit = 0)
    AND NOT EXISTS (SELECT FROM pg_database WHERE datname = :'dest_db')) AS matched
FROM pg_control_system() s \gset
\if :matched
\else
  \echo IDENTITY_MISMATCH_NO_CHANGE
  ROLLBACK;
  SELECT 1/0;
\endif
SELECT coalesce(bool_and(pg_terminate_backend(pid, 5000)), true) AS drained
FROM pg_stat_activity WHERE datid IN (:'left_oid'::oid, :'right_oid'::oid)
  AND pid <> pg_backend_pid() \gset
\if :drained
\else
  ROLLBACK;
  SELECT 1/0;
\endif
ALTER DATABASE :"left_db" RENAME TO :"dest_db";
ALTER DATABASE :"dest_db" CONNECTION LIMIT 0;
ALTER DATABASE :"right_db" RENAME TO :"left_db";
ALTER DATABASE :"left_db" CONNECTION LIMIT :final_limit;
COMMIT;
SQL
trap - EXIT
echo "ROLLBACK_RESTORE_OK target=$TARGET_DB preserved=$PRESERVE_DB preservedOriginalConnectionLimit=$ORIG_CONNLIMIT swapRecordSha256=$pin"
