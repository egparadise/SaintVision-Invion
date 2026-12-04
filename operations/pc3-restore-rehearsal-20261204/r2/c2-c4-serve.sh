#!/usr/bin/env bash
# C0 (PC3 part) + C2 + C3 + C4 on PC3. Only one loopback-bound serving container. No API, observer or node change.
# Abort rollback = stop+rm ONLY the serving container; the serving volume is always kept.
# r2 (2026-12-04 rehearsal): the serving volume is an explicit input, the abort path keeps the
# container log and production readback before removal, and a failed or mismatched C4 receipt
# aborts and rolls back instead of ending in C2_C4_DONE. A run that fails after creating the
# container is rolled back too.
set -u
export LC_ALL=C
IMG='postgres@sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
IMG_ID='sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
VOL="${SV_SERVING_VOLUME:?set SV_SERVING_VOLUME to the C1-verified serving volume}"
NAME='saintvision-cp-db-bcd581be-r1'
DB='inv_test_0500e83b685548bd8bb8d5f153671796'
EXP_SYSID='7704596562240868394'
PROD='saintvision-api96-bcd581be-r1 saintvision-observer-97968b42-bcd581be-r1 saintvision-nod_01M6TAWG25JTA3F7J7S1EE4N2W'
say() { printf '### %s\n' "$*"; }
STARTED=0
PB=''
abort() {
  printf 'ABORT %s at %s\n' "$*" "$(date -Is)"
  if [ "$STARTED" = 1 ]; then
    say "rollback-evidence (before removal)"
    docker logs --timestamps --tail 200 "$NAME" 2>&1 | sed 's/^/pglog /'
    say "rollback: stop+rm $NAME (volume kept)"
    docker stop --time 60 "$NAME" >/dev/null 2>&1; docker rm "$NAME" >/dev/null 2>&1
    docker ps -a --format '{{.Names}}' | grep -Fx "$NAME" && echo ROLLBACK_CONTAINER_STILL_PRESENT || echo ROLLBACK_CONTAINER_REMOVED
    ss -Hltn '( sport = :15461 )' | grep -q . && echo ROLLBACK_15461_STILL_LISTENING || echo ROLLBACK_15461_FREED
    docker volume inspect --format 'kept {{.Name}}' "$VOL"
    say "rollback-readyz"; curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://127.0.0.1:8080/readyz
    say "rollback-prod"; PR=$(prod); echo "$PR"
    if [ -z "$PB" ] || [ "$PR" = "$PB" ]; then echo ROLLBACK_PROD_UNCHANGED; else echo ROLLBACK_PROD_CHANGED; fi
  fi
  exit 9
}
prod() { docker inspect --format '{{.Name}} {{.Id}} {{.State.Status}} started={{.State.StartedAt}} restarts={{.RestartCount}}' $PROD; }
say "start $(date -Is)"
say "C0-pc3"
L=$(ss -Hltn '( sport = :15461 )'); [ -z "$L" ] || abort "15461_OCCUPIED $L"; echo "15461 absent"
docker ps -a --format '{{.Names}}' | grep -Fx "$NAME" && abort SERVING_NAME_EXISTS; echo "serving name absent"
A=$(docker ps -a --filter volume="$VOL" --format '{{.Names}}'); [ -z "$A" ] || abort "VOLUME_ATTACHED $A"; echo "volume unattached"
docker ps --format '{{.Names}} {{.Ports}}' | grep -E '15461|5432' && abort PORT_PUBLISHER_PRESENT; echo "no 15461/5432 publisher"
pgrep -a postgres && abort HOST_OR_CONTAINER_POSTGRES_PRESENT; echo "no postgres process"
ID=$(docker image inspect --format '{{.Id}}' "$IMG"); [ "$ID" = "$IMG_ID" ] || abort IMAGE_MISMATCH; echo "image $ID"
P=$(docker volume inspect --format '{{index .Labels "saintvision.purpose"}}' "$VOL") || abort VOLUME_MISSING
[ "$P" = cp-db-serving ] || abort "VOLUME_NOT_SERVING_PURPOSE $P"; echo "volume $VOL purpose=$P"
CD=$(docker run --rm --pull never --network none --user 70:70 -v "$VOL":/v:ro --entrypoint pg_controldata "$IMG" /v/pgdata)
echo "$CD" | grep -E 'cluster state|system identifier|Latest checkpoint location'
echo "$CD" | grep -qE 'Database cluster state: +shut down$' || abort NOT_CLEAN
echo "$CD" | grep -qE "Database system identifier: +$EXP_SYSID\$" || abort SYSID
say "hba (rule lines only, no secrets)"; docker run --rm --pull never --network none --user 70:70 -v "$VOL":/v:ro --entrypoint sh "$IMG" -c 'grep -vE "^[[:space:]]*(#|$)" /v/pgdata/pg_hba.conf'
say "prod-before"; PB=$(prod); echo "$PB"
LB=$(ss -Hltn | awk '{print $4}' | sort -u); say "listeners-before"; echo $LB
say "readyz-before"; curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://127.0.0.1:8080/readyz
say "C2 run $(date -Is)"
# C0 proved the name absent, so from here any container under it is ours: a run that fails
# after creating the container (for example a port bind error) must still be removed.
STARTED=1
docker run -d --name "$NAME" --label saintvision.purpose=cp-db-serving --label saintvision.epoch=bcd581be-31b4-4aca-86e6-3ca31b69ed09 \
  --label saintvision.volume="$VOL" --pull never --restart unless-stopped -p 127.0.0.1:15461:5432 --memory 1g \
  -e PGDATA=/var/lib/postgresql/data/pgdata -v "$VOL":/var/lib/postgresql/data "$IMG" || abort RUN_FAILED
ok=0; for i in $(seq 1 60); do docker exec "$NAME" pg_isready -q && ok=1 && break; sleep 1; done
[ "$ok" = 1 ] || abort "PG_NOT_READY_60S"; echo "pg ready after ${i}s"
say "pg_isready-in-container-tcp"; docker exec "$NAME" pg_isready -h 127.0.0.1 -p 5432
say "host-tcp-15461"; if timeout 5 bash -c 'exec 3<>/dev/tcp/127.0.0.1/15461' ; then echo "tcp 127.0.0.1:15461 connect ok"; else abort TCP_15461_FAILED; fi
say "container"; docker inspect --format 'id={{.Id}} image={{.Image}} status={{.State.Status}} started={{.State.StartedAt}} restart={{.HostConfig.RestartPolicy.Name}} mem={{.HostConfig.Memory}} ports={{json .HostConfig.PortBindings}} mounts={{range .Mounts}}{{.Name}}:{{.Destination}}:rw={{.RW}} {{end}}' "$NAME"
[ "$(docker inspect --format '{{.Image}}' "$NAME")" = "$IMG_ID" ] || abort CONTAINER_IMAGE_MISMATCH
M=$(docker inspect --format '{{range .Mounts}}{{.Name}} {{end}}' "$NAME"); [ "$M" = "$VOL " ] || abort "UNEXPECTED_MOUNTS $M"
LA=$(ss -Hltn | awk '{print $4}' | sort -u); ADDED=$(comm -13 <(echo "$LB") <(echo "$LA")); REMOVED=$(comm -23 <(echo "$LB") <(echo "$LA"))
say "listeners-added"; echo "${ADDED:-none}"; say "listeners-removed"; echo "${REMOVED:-none}"
[ "$ADDED" = "127.0.0.1:15461" ] || abort "UNEXPECTED_LISTENERS added=[$ADDED]"
[ -z "$REMOVED" ] || abort "LISTENERS_REMOVED $REMOVED"
say "C3 readyz poll (60s)"; T0=$(date +%s); RC=000; RF=$(mktemp)
while [ $(( $(date +%s) - T0 )) -le 60 ]; do RC=$(curl -s -o "$RF" -w '%{http_code}' --max-time 5 http://127.0.0.1:8080/readyz); [ "$RC" = 200 ] && break; sleep 2; done
echo "readyz=$RC after=$(( $(date +%s) - T0 ))s body=$(head -c 300 "$RF")"; rm -f "$RF"
[ "$RC" = 200 ] || abort "READYZ_NOT_200 $RC"
say "healthz"; HC=$(curl -s -w ' %{http_code}' --max-time 5 http://127.0.0.1:8080/healthz); echo "$HC"; case "$HC" in *' 200') ;; *) abort HEALTHZ_FAIL;; esac
say "portal-healthz"; curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://127.0.0.1:13103/healthz
say "prod-after"; PA=$(prod); echo "$PA"; [ "$PA" = "$PB" ] || abort PROD_CONTAINER_CHANGED
say "C4 read-only receipt $(date -Is)"
C4=$(docker exec -i "$NAME" psql -XAtw -F '|' -U postgres -d "$DB" -v ON_ERROR_STOP=1 <<'SQL'
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL row_security = off;
SET LOCAL statement_timeout = '30s';
SELECT 'ctx', current_setting('transaction_read_only'), current_setting('default_transaction_read_only'), current_setting('server_version_num'), pg_is_in_recovery(), (SELECT system_identifier FROM pg_control_system()), current_database(), pg_current_wal_lsn();
SELECT 'alembic', version_num FROM public.alembic_version ORDER BY 2;
SELECT 'schema_tables', n.nspname, count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p') AND n.nspname IN ('public','inv') GROUP BY n.nspname ORDER BY 2;
SELECT 'bridges', p.proname, p.prosecdef, pg_get_userbyid(p.proowner) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='inv' AND p.proname IN ('append_first_workspace_intent','append_first_workspace_run') ORDER BY 2;
SELECT 'epoch', singleton, epoch FROM inv.control_epoch ORDER BY 3;
SELECT 'inv_tenant', tenant_id FROM inv.tenants ORDER BY 2;
SELECT 'public_tenant', tenant_id FROM public.tenants ORDER BY 2;
SELECT 'inv_project', tenant_id, project_id FROM inv.projects ORDER BY 2,3;
SELECT 'inv_node', tenant_id, node_id, status FROM inv.nodes ORDER BY 3;
SELECT 'public_node_count', count(*) FROM public.nodes;
SELECT 'project_node', tenant_id, project_id, node_id, enabled FROM inv.project_nodes ORDER BY 3,4;
SELECT 'state_table', n.nspname||'.'||c.relname, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', n.nspname, c.relname), false, true, '')))[1]::text
  FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p') AND n.nspname='inv' AND c.relname ~ '(heartbeat|channel)' ORDER BY 2;
SELECT 'dbstat', xact_commit, xact_rollback, tup_inserted, tup_updated, tup_deleted, numbackends FROM pg_stat_database WHERE datname=current_database();
SELECT 'clients', coalesce(nullif(application_name,''),'-'), coalesce(state,'-'), count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid() GROUP BY 2,3 ORDER BY 2,3;
SELECT 'ctx_end', current_setting('transaction_read_only');
ROLLBACK;
SQL
)
RC4=$?
echo "$C4"; echo "c4-exit=$RC4"
[ "$RC4" = 0 ] || abort "C4_RECEIPT_FAILED $RC4"
echo "$C4" | grep -qE "^ctx\|on\|[^|]*\|[0-9]+\|f\|$EXP_SYSID\|$DB\|" || abort C4_IDENTITY_MISMATCH
echo "$C4" | grep -qx 'ctx_end|on' || abort C4_NOT_READ_ONLY
say "pg-log"; docker logs "$NAME" 2>&1 | grep -E 'Skipping initialization|redo|ready to accept|not properly shut down|automatic recovery|FATAL|PANIC|ERROR' | head -20
say "listeners-final"; ss -Hltn '( sport = :15461 )'
say "C2_C4_DONE end $(date -Is)"
