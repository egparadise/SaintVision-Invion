#!/usr/bin/env bash
set -euo pipefail
: "${PRESERVE_DB:?}" "${ORIG_CONNLIMIT:?}" "${EXPECTED_SWAP_RECORD_SHA256:?}"
PG_CONTAINER="${PG_CONTAINER:-trial_one}"
TARGET_DB="${TARGET_DB:-fixture_a}"
ABORT_SUFFIX="${ABORT_SUFFIX:-$(date -u +%Y%m%d_%H%M%S)}"
ABORT_DB="${TARGET_DB}_aborted_restore_${ABORT_SUFFIX}"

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
db_name "$ABORT_DB"
[[ "$EXPECTED_SWAP_RECORD_SHA256" =~ ^[0-9a-f]{64}$ &&
   -f "$SWAP_RECORD" && ! -L "$SWAP_RECORD" &&
   "$(stat -c '%u:%a:%h' -- "$SWAP_RECORD")" == "$EUID:600:1" ]] ||
  { echo "missing or unsafe swap record" >&2; exit 2; }
snapshot=$(base64 -w0 -- "$SWAP_RECORD")
decode() { printf %s "$snapshot" | base64 -d; }
actual=$(decode | sha256sum)
[[ "${actual%% *}" == "$EXPECTED_SWAP_RECORD_SHA256" ]] ||
  { echo "swap record digest mismatch" >&2; exit 2; }
identity=$(decode | jq -esr --arg target "$TARGET_DB" --arg preserved "$PRESERVE_DB" --arg limit "$ORIG_CONNLIMIT" '
  select(length == 1) | .[0] |
  select(.format == "rollback-01b1-v1" and .target == $target and .preserved == $preserved
    and .target != .preserved and .originalLimit == $limit and (.originalLimit | test("^(-1|[0-9]+)$"))
    and .sourceOid != .restoredOid
    and ([.systemIdentifier,.sourceOid,.restoredOid] | all(type == "string" and test("^[1-9][0-9]*$"))))
  | [.systemIdentifier,.sourceOid,.restoredOid] | @tsv') ||
  { echo "swap record fields differ" >&2; exit 2; }
IFS=$'\t' read -r sysid original restored <<< "$identity"
trap 'echo "SWAPBACK_NOT_CONFIRMED: check both OIDs and aborted name before retry; disconnected sessions cannot be restored" >&2' EXIT
docker exec -i "$PG_CONTAINER" psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -v sysid="$sysid" -v left_db="$TARGET_DB" -v left_oid="$restored" \
  -v right_db="$PRESERVE_DB" -v right_oid="$original" -v dest_db="$ABORT_DB" \
  -v final_limit="$ORIG_CONNLIMIT" <<'SQL'
BEGIN;
SET LOCAL search_path = pg_catalog;
LOCK TABLE pg_catalog.pg_database IN SHARE ROW EXCLUSIVE MODE NOWAIT;
SELECT (s.system_identifier::text = :'sysid'
    AND EXISTS (SELECT FROM pg_database WHERE datname = :'left_db' AND oid = :'left_oid'::oid
        AND NOT datistemplate)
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
echo "ROLLBACK_SWAPBACK_OK target=$TARGET_DB aborted=$ABORT_DB connectionLimit=$ORIG_CONNLIMIT"
