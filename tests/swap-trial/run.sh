#!/usr/bin/env bash
set -euo pipefail
cd tests/swap-trial
test "$RUNNER_ENVIRONMENT" = github-hosted
export PG_CONTAINER=trial_one TARGET_DB=fixture_a PRESERVE_DB=fixture_b ORIG_CONNLIMIT=7 ABORT_SUFFIX=test
for c in trial_one trial_two; do
  docker run -d --network none --name "$c" -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" postgres:16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 >/dev/null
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
