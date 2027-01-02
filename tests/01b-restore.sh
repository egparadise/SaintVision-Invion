#!/usr/bin/env bash
set -euo pipefail
test "${PC2_SEAL_STATUS:?}" = confirmed-open
test "${STOP_CONFIRMED:?}" = yes
umask 077


: "${BACKUP_DIR:?BACKUP_DIR 미설정}"
: "${EXPECTED_MANIFEST_SHA256:?EXPECTED_MANIFEST_SHA256 미설정}"
: "${EXPECTED_RECOVERY_EPOCH:?EXPECTED_RECOVERY_EPOCH 미설정}"
PG_CONTAINER="${PG_CONTAINER:?}"
TARGET_DB="${TARGET_DB:?}"
PRESERVE_SUFFIX="${PRESERVE_SUFFIX:?}"
PRESERVE_DB="${TARGET_DB}_preserved_${PRESERVE_SUFFIX}"
STAGE_DB="${TARGET_DB}_restore_stage_${PRESERVE_SUFFIX}"
SWAPPED=0
STAGE_CREATED=0

[[ "$EXPECTED_MANIFEST_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo "invalid EXPECTED_MANIFEST_SHA256" >&2; exit 2; }
[[ "$TARGET_DB" =~ ^[a-z0-9_]+$ && "$PRESERVE_DB" =~ ^[a-z0-9_]+$ && "$STAGE_DB" =~ ^[a-z0-9_]+$ ]] || { echo "invalid db identifier" >&2; exit 2; }
test "${#PRESERVE_DB}" -le 63
test "${#STAGE_DB}" -le 63
test -f "$BACKUP_DIR/manifest.json"
test ! -L "$BACKUP_DIR/manifest.json"
test -f "$BACKUP_DIR/snapshot.dump"
test ! -L "$BACKUP_DIR/snapshot.dump"

printf '%s  %s\n' "$EXPECTED_MANIFEST_SHA256" "$BACKUP_DIR/manifest.json" | sha256sum -c -
jq -e --arg pin "$EXPECTED_MANIFEST_SHA256" --slurpfile m "$BACKUP_DIR/manifest.json" '
  .manifestSha256==$pin and .archiveSha256==$m[0].archiveSha256 and .revision==$m[0].revision and
  .network=="none" and ([.removed,.contentMatched,.pinConfirmed,.ownerAclMatched,.sequencesMatched,.rowCountsMatched,.databasePropertiesMatched]|all(.==true))
' "${VERIFIED_RESULT:?}" >/dev/null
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

stage_id() {
  printf '%s\n' "SELECT d.oid FROM pg_database d, pg_control_system() s WHERE d.datname=:'stage_db' AND d.datconnlimit=0 AND s.system_identifier::text=:'sysid' AND NOT pg_is_in_recovery();" |
    docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -At -v ON_ERROR_STOP=1 -v stage_db="$STAGE_DB" -v sysid="$EXPECTED_SYSID"
}
cleanup_stage() {
  if [[ "$SWAPPED" -eq 0 && "$STAGE_CREATED" -eq 1 ]]; then
    if [[ -n "${STAGE_OID:-}" && "$(stage_id)" == "$STAGE_OID" ]]; then
      printf '%s\n' "SELECT format('DROP DATABASE %I',datname) FROM pg_database WHERE datname=:'stage_db' AND oid=:'oid'::oid AND datconnlimit=0 AND NOT pg_is_in_recovery() AND (SELECT system_identifier::text FROM pg_control_system())=:'sysid' AND NOT EXISTS(SELECT FROM pg_stat_activity WHERE datname=:'stage_db')" '\gexec' |
        docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -At -v ON_ERROR_STOP=1 -v oid="$STAGE_OID" -v stage_db="$STAGE_DB" -v sysid="$EXPECTED_SYSID" >/dev/null || echo STOP_STAGE_UNCONFIRMED >&2
    fi
  fi
}
trap cleanup_stage EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

ENC="$(jq -er '.properties.encoding' "$BACKUP_DIR/manifest.json")"
COL="$(jq -er '.properties.collate' "$BACKUP_DIR/manifest.json")"
CTY="$(jq -er '.properties.ctype' "$BACKUP_DIR/manifest.json")"
PROV="$(jq -er '.properties.provider' "$BACKUP_DIR/manifest.json")"
ICU="$(jq -r '.properties.icu // ""' "$BACKUP_DIR/manifest.json")"
RULES="$(jq -r '.properties.rules // ""' "$BACKUP_DIR/manifest.json")"
COLLVER="$(jq -r '.properties.collationVersion // ""' "$BACKUP_DIR/manifest.json")"
test "$ENC" = "UTF8"
test -z "$RULES"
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

STAGE_OID="$(stage_id)"
[[ "$STAGE_OID" =~ ^[1-9][0-9]*$ ]]
STAGE_CREATED=1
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

"${PYTHON_BIN:?}" -I -B - "${REPO:?}" "$STAGE_DB" "$BACKUP_DIR/manifest.json" <<'PY'
import sys,json,psycopg
sys.path.insert(0,sys.argv[1]+"/tools")
from pc3_restore import inventory,content_digest,db_acl,operational_settings
m=json.load(open(sys.argv[3]))
with psycopg.connect(dbname=sys.argv[2],connect_timeout=5) as db:
    db.read_only=True
    if db.info.dbname!=sys.argv[2] or operational_settings(db)!={**m["operational"],"connectionLimit":0} or db_acl(db)!=m["databaseACL"] or inventory(db)!=m["inventory"] or content_digest(db,m["inventory"])!=m["contentSha256"]:
        raise SystemExit("stage mismatch")
PY
LIMIT="$(jq -er '.operational.connectionLimit' "$BACKUP_DIR/manifest.json")"
[[ "$LIMIT" =~ ^(-1|[1-9][0-9]*)$ ]]
export ORIG_CONNLIMIT
PROOF_TOOL="$(dirname "$0")/01b-proof.py"
printf '%s  %s\n' "${PROOF_TOOL_SHA256:?}" "$PROOF_TOOL" | sha256sum -c -
"$PYTHON_BIN" -I -B "$PROOF_TOOL" prepare
NEW_OID="$(jq -er .new "$SWAP_PROOF")"
test "$NEW_OID" = "$STAGE_OID"
printf '%s\n' \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN (:'target_db', :'stage_db') AND pid <> pg_backend_pid();" \
  'BEGIN;' \
  "SELECT 1 / ((SELECT count(*) FROM pg_database WHERE (datname=:'target_db' AND oid=:'old_oid'::oid AND datconnlimit=:'old_limit'::int) OR (datname=:'stage_db' AND oid=:'new_oid'::oid AND datconnlimit=0))=2 AND (SELECT system_identifier::text FROM pg_control_system())=:'sysid')::int;" \
  'ALTER DATABASE :"target_db" RENAME TO :"preserve_db";' \
  'ALTER DATABASE :"preserve_db" CONNECTION LIMIT 0;' \
  'ALTER DATABASE :"stage_db" RENAME TO :"target_db";' \
  'ALTER DATABASE :"target_db" CONNECTION LIMIT :new_limit;' \
  'COMMIT;' \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 \
    -v target_db="$TARGET_DB" -v preserve_db="$PRESERVE_DB" -v stage_db="$STAGE_DB" -v new_limit="$LIMIT" -v old_oid="$EXPECTED_OID" -v new_oid="$NEW_OID" -v old_limit="$ORIG_CONNLIMIT" -v sysid="$EXPECTED_SYSID"
SWAPPED=1
echo "ROLLBACK_RESTORE_OK target=${TARGET_DB} preserved=${PRESERVE_DB} preservedOriginalConnectionLimit=${ORIG_CONNLIMIT}"
