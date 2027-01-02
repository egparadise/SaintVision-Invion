#!/usr/bin/env bash
set -euo pipefail
test "${PC2_SEAL_STATUS:?}" = confirmed-open
test "${STOP_CONFIRMED:?}" = yes
umask 077


: "${PRESERVE_DB:?PRESERVE_DB 미설정}"
: "${ORIG_CONNLIMIT:?ORIG_CONNLIMIT 미설정}"
PG_CONTAINER="${PG_CONTAINER:?}"
TARGET_DB="${TARGET_DB:?}"
ABORT_SUFFIX="${ABORT_SUFFIX:-$(date -u +%Y%m%d_%H%M%S)}"
ABORT_DB="${TARGET_DB}_aborted_restore_${ABORT_SUFFIX}"

[[ "$TARGET_DB" =~ ^[a-z0-9_]+$ && "$PRESERVE_DB" =~ ^[a-z0-9_]+$ && "$ABORT_DB" =~ ^[a-z0-9_]+$ ]] || { echo "invalid db identifier" >&2; exit 2; }
[[ "$ORIG_CONNLIMIT" == "-1" || "$ORIG_CONNLIMIT" =~ ^[0-9]+$ ]] || { echo "invalid ORIG_CONNLIMIT: $ORIG_CONNLIMIT" >&2; exit 2; }
test "${#ABORT_DB}" -le 63
test "${#PRESERVE_DB}" -le 63
[[ $PRESERVE_DB == "${TARGET_DB}_preserved_"* ]]
test "$PRESERVE_DB" != "$TARGET_DB"

printf '%s\n' "SELECT count(*) FROM pg_database WHERE datname IN (:'target_db', :'preserve_db');" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v target_db="$TARGET_DB" -v preserve_db="$PRESERVE_DB" -At | grep -qx 2
printf '%s\n' "SELECT count(*) FROM pg_database WHERE datname = :'abort_db';" \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 -v abort_db="$ABORT_DB" -At | grep -qx 0

printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n' \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN (:'target_db', :'preserve_db') AND pid <> pg_backend_pid();" \
  'BEGIN;' \
  'ALTER DATABASE :"target_db" RENAME TO :"abort_db";' \
  'ALTER DATABASE :"abort_db" CONNECTION LIMIT 0;' \
  'ALTER DATABASE :"preserve_db" RENAME TO :"target_db";' \
  'ALTER DATABASE :"target_db" CONNECTION LIMIT :orig_limit;' \
  'COMMIT;' \
  | docker exec -i "$PG_CONTAINER" psql -U postgres -d postgres -X -v ON_ERROR_STOP=1 \
    -v target_db="$TARGET_DB" -v preserve_db="$PRESERVE_DB" -v abort_db="$ABORT_DB" -v orig_limit="$ORIG_CONNLIMIT"
echo "ROLLBACK_SWAPBACK_OK target=${TARGET_DB} aborted=${ABORT_DB} connectionLimit=${ORIG_CONNLIMIT}"
