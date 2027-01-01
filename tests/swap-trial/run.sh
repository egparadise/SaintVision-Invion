#!/usr/bin/env bash
set -euo pipefail
cd tests/swap-trial
test "$RUNNER_ENVIRONMENT" = github-hosted
export PG_CONTAINER=trial_one TARGET_DB=fixture_a PRESERVE_DB=fixture_b ORIG_CONNLIMIT=7 ABORT_SUFFIX=test
for c in trial_one trial_two; do
  docker run -d --network none --name "$c" -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 -c max_prepared_transactions=4 >/dev/null
  for i in {1..60}; do
    if docker exec "$c" pg_isready -h localhost -U postgres >/dev/null; then break; fi
    sleep 1
  done
done
sql() { docker exec -i "$PG_CONTAINER" psql -X -U postgres -d postgres -v ON_ERROR_STOP=1 -Atqc "$1"; }
oid() { sql "select oid from pg_database where datname='$1'"; }
watch_db() {
 docker exec "$PG_CONTAINER" psql -X -U postgres -d "$1" -c 'select pg_sleep(180)' >/dev/null 2>&1 &
 for i in {1..50}; do
   pid=$(sql "select pid from pg_stat_activity where datname='$1' and query like 'select pg_sleep%'")
   if [[ -n "$pid" ]]; then return; fi
   sleep .1
 done
 exit 1
}
alive() { test "$(sql "select count(*) from pg_stat_activity where pid=$pid")" = "$1"; }
sql 'create database fixture_a'
sql 'create database fixture_b'
sql 'create database fixture_c'
bad=$(oid fixture_c)
watch_db fixture_c
PRESERVE_DB=fixture_c bash old.sh >old.log
test "$(oid fixture_a)" = "$bad"
alive 0
echo 'OLD wrong database accepted, unrelated connection terminated and unrelated OID promoted'

export TARGET_DB=sample PRESERVE_SUFFIX=one PRESERVE_DB=sample_preserved_one
export BACKUP_DIR="$PWD/backup" SWAP_RECORD="$PWD/private/pair.json" EXPECTED_RECOVERY_EPOCH=trial
mkdir -m 700 private backup
sql 'create database sample connection limit 7'
sql 'create database unrelated'
original=$(oid sample)
docker exec trial_one psql -X -U postgres -d sample -v ON_ERROR_STOP=1 -c "
create schema inv;
create table inv.control_epoch(singleton boolean,epoch text);
insert into inv.control_epoch values (true,'trial');
create table public.alembic_version(version_num text);
insert into public.alembic_version values ('0074_device_withdrawal');" >/dev/null
docker exec trial_one pg_dump -U postgres -Fc sample >backup/snapshot.dump
props=$(sql "select json_build_object('owner','postgres','encoding','UTF8','collate',datcollate,'ctype',datctype,'provider',datlocprovider,'collationVersion',datcollversion) from pg_database where datname='sample'")
sysid=$(sql 'select system_identifier from pg_control_system()')
jq -n --arg sourceOid "$original" --arg systemIdentifier "$sysid" --argjson properties "$props" \
 --arg archiveSha256 "$(sha256sum backup/snapshot.dump | cut -d' ' -f1)" --argjson archiveBytes "$(stat -c%s backup/snapshot.dump)" \
 '{format:"pc3-pg16-v1",revision:"0074_device_withdrawal",$archiveSha256,$archiveBytes,$sourceOid,$properties,operational:{$systemIdentifier},databaseBytes:10000000,inventory:{tables:[["inv","control_epoch",1],["public","alembic_version",1]],sequences:[]}}' >backup/manifest.json
EXPECTED_MANIFEST_SHA256=$(sha256sum backup/manifest.json | cut -d' ' -f1)
export EXPECTED_MANIFEST_SHA256
bash restore.sh >restore.log
grep -q ROLLBACK_RESTORE_OK restore.log
EXPECTED_SWAP_RECORD_SHA256=$(sed -n 's/^ROLLBACK_RESTORE_OK .*swapRecordSha256=//p' restore.log)
export EXPECTED_SWAP_RECORD_SHA256
test "$original" = "$(oid sample_preserved_one)"
restored=$(oid sample)
test "$restored" != "$original"
echo 'RESTORE pair recorded and checked'
state() { sql 'select oid, datname, datconnlimit from pg_database order by oid'; }
reject() {
  local before
  before=$(state)
  if bash swap.sh >out.log 2>&1; then echo "unexpected acceptance $1"; exit 1; fi
  test "$before" = "$(state)"
  alive 1
  echo "REFUSED $1, names, limits and session unchanged"
}
watch_db unrelated
PRESERVE_DB=unrelated reject wrong_preserved
TARGET_DB=unrelated reject wrong_target
SWAP_RECORD="$PWD/private/absent" reject missing
ORIG_CONNLIMIT=1 reject wrong_limit
EXPECTED_SWAP_RECORD_SHA256=$(printf '0%.0s' {1..64}) reject wrong_digest
sql 'alter database sample_preserved_one rename to parked'
sql 'create database sample_preserved_one connection limit 0'
watch_db sample_preserved_one
reject substituted_oid
sql "select pg_terminate_backend($pid,5000)" >/dev/null
sql 'alter database sample_preserved_one rename to impostor'
sql 'alter database parked rename to sample_preserved_one'
(
  export PG_CONTAINER=trial_two
  test "$sysid" != "$(sql 'select system_identifier from pg_control_system()')"
  sql "create database sample oid $restored connection limit 0"
  sql "create database sample_preserved_one oid $original connection limit 0"
  watch_db sample
  reject different_cluster_same_oids
)
docker exec trial_one psql -X -U postgres -d sample_preserved_one -v ON_ERROR_STOP=1 -c "BEGIN; CREATE TABLE pending(i int); PREPARE TRANSACTION 'hold';" >/dev/null
before=$(state)
if bash swap.sh >mid.log 2>&1; then exit 1; fi
grep -q '^ALTER DATABASE' mid.log
grep -q 'prepared transaction' mid.log
test "$before" = "$(state)"
echo 'MID failure after first rename rolled back'
docker exec trial_one psql -X -U postgres -d sample_preserved_one -v ON_ERROR_STOP=1 -c "ROLLBACK PREPARED 'hold'" >/dev/null
watch_db sample
bash swap.sh >ok.log
grep -q ROLLBACK_SWAPBACK_OK ok.log
alive 0
test "$(oid sample)" = "$original"
test "$(oid sample_aborted_restore_test)" = "$restored"
test "$(sql "select datconnlimit from pg_database where datname='sample'")" = 7
test "$(sql "select datconnlimit from pg_database where datname='sample_aborted_restore_test'")" = 0
echo 'NORMAL both OIDs and limits correct'
watch_db sample
ABORT_SUFFIX=again reject already_reversed
