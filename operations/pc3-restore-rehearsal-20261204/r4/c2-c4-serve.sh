#!/usr/bin/env bash
# C0 (PC3 part) + C2 + C3 + C4 on PC3. Only one loopback-bound serving container. No API, observer or node change.
# Abort rollback = stop+rm ONLY the serving container this attempt created; the serving volume is always kept.
#
# r4 (2026-12-04, after independent retest of 018d4c80): the designation is read ONCE; the
#   digest and every expected value come from that single snapshot of its bytes.
# r3 (2026-12-04, after independent review of 6ac79a4b):
# * Everything that identifies the copy comes from ONE designation file, pinned by SHA-256:
#   SV_DESIGNATION=<file> SV_DESIGNATION_SHA256=<hex>. It names the serving volume, its source,
#   epoch, tenant, database, system identifier, checkpoint, file manifest and schema version.
#   Root writes it from the approved C1 receipt (or for a retained copy, from that copy's own
#   receipt). A copy that shares the purpose label and system ID but not the manifest and
#   checkpoint is refused before it is started.
# * The C4 receipt must carry exactly one row each for the designated system identifier and
#   database, schema version, epoch and tenant. Missing, duplicate or conflicting rows abort.
# * The run carries a per-attempt label. Cleanup uses only the immutable container ID this
#   attempt created (from "docker run" or, if the run failed after creating it, by that label).
#   A failed create with no proven ID leaves any container under the serving name untouched.
set -u
export LC_ALL=C
IMG='postgres@sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
IMG_ID='sha256:44c4ee9810eff91f7eab4d822642e01115b1a9eccce4bcbdde7604752d68eac6'
NAME='saintvision-cp-db-bcd581be-r1'
PROD='saintvision-api96-bcd581be-r1 saintvision-observer-97968b42-bcd581be-r1 saintvision-nod_01M6TAWG25JTA3F7J7S1EE4N2W'
DESIGNATION="${SV_DESIGNATION:?set SV_DESIGNATION to the Root-approved designation file}"
DESIGNATION_SHA256="${SV_DESIGNATION_SHA256:?set SV_DESIGNATION_SHA256 to the approved designation digest}"
ATTEMPT="$(date -u +%Y%m%dT%H%M%SZ)-$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')"
say() { printf '### %s\n' "$*"; }
CID=''
PB=''
VOL=''
abort() {
  printf 'ABORT %s at %s\n' "$*" "$(date -Is)"
  if [ -n "$CID" ]; then
    say "rollback-evidence (before removal) cid=$CID"
    docker logs --timestamps --tail 200 "$CID" 2>&1 | sed 's/^/pglog /'
    say "rollback: stop+rm container $CID (volume kept)"
    docker stop --time 60 "$CID" >/dev/null 2>&1; docker rm "$CID" >/dev/null 2>&1
    if docker inspect --format '{{.Id}}' "$CID" >/dev/null 2>&1; then echo ROLLBACK_CONTAINER_STILL_PRESENT; else echo ROLLBACK_CONTAINER_REMOVED; fi
    ss -Hltn '( sport = :15461 )' | grep -q . && echo ROLLBACK_15461_STILL_LISTENING || echo ROLLBACK_15461_FREED
    docker volume inspect --format 'kept {{.Name}}' "$VOL"
    say "rollback-readyz"; curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://127.0.0.1:8080/readyz
    say "rollback-prod"; PR=$(prod); echo "$PR"
    if [ -z "$PB" ] || [ "$PR" = "$PB" ]; then echo ROLLBACK_PROD_UNCHANGED; else echo ROLLBACK_PROD_CHANGED; fi
  else
    OCC=$(docker ps -a --no-trunc --filter name="^/${NAME}\$" --format '{{.ID}}' 2>/dev/null)
    echo "ROLLBACK_NO_OWNED_CONTAINER attempt=$ATTEMPT occupant=${OCC:-none} (not touched)"
  fi
  exit 9
}
prod() { docker inspect --format '{{.Name}} {{.Id}} {{.State.Status}} started={{.State.StartedAt}} restarts={{.RestartCount}}' $PROD; }
manifest() { docker run --rm --pull never --network none -v "$1":/v:ro --entrypoint sh "$IMG" -c \
  'cd /v && n=$(find . -type f | wc -l) && h=$(find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-64) && echo "$h $n"'; }

say "start $(date -Is) attempt=$ATTEMPT"
say "designation"
[ -f "$DESIGNATION" ] || abort DESIGNATION_MISSING
# ONE read: the bytes that are hashed are the bytes that are parsed. The file is never opened
# again, so replacing it after this point cannot change what this attempt serves or expects.
D=$(python3 - "$DESIGNATION" "$DESIGNATION_SHA256" <<'PY'
import hashlib, json, re, sys
need = {
    "servingVolume": r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
    "source": r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}",
    "epoch": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    "tenant": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    "database": r"[a-z_][a-z0-9_]{0,62}",
    "sysid": r"[0-9]{1,20}",
    "checkpoint": r"[0-9A-F]{1,8}/[0-9A-F]{1,8}",
    "manifest": r"[0-9a-f]{64} [0-9]{1,9}",
    "schema": r"[0-9A-Za-z_]{1,64}",
}
with open(sys.argv[1], "rb") as handle:
    snapshot = handle.read(65537)
if len(snapshot) > 65536:
    print("designation is larger than 64 KiB", file=sys.stderr)
    sys.exit(4)
digest = hashlib.sha256(snapshot).hexdigest()
print(f"sha256={digest}")
if digest != sys.argv[2]:
    sys.exit(3)
try:
    data = json.loads(snapshot.decode("utf-8"))
except (UnicodeDecodeError, ValueError):
    print("designation is not UTF-8 JSON", file=sys.stderr)
    sys.exit(4)
if not isinstance(data, dict) or set(data) != set(need):
    print("designation must have exactly: " + ",".join(sorted(need)), file=sys.stderr)
    sys.exit(4)
for key, pattern in need.items():
    value = data[key]
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        print(f"designation {key} is malformed", file=sys.stderr)
        sys.exit(4)
    print(f"{key}={value}")
PY
)
DRC=$?
field() { printf '%s\n' "$D" | sed -n "s/^$1=//p"; }
DS=$(field sha256); echo "designation sha256=${DS:-unread} (one snapshot, hashed and parsed together)"
case "$DRC" in
  0) ;;
  3) abort DESIGNATION_NOT_PINNED ;;
  *) abort DESIGNATION_INVALID ;;
esac
VOL=$(field servingVolume); D_SOURCE=$(field source); D_EPOCH=$(field epoch); D_TENANT=$(field tenant)
DB=$(field database); D_SYSID=$(field sysid); D_CKPT=$(field checkpoint); D_MANIFEST=$(field manifest); D_SCHEMA=$(field schema)
echo "volume=$VOL source=$D_SOURCE epoch=$D_EPOCH tenant=$D_TENANT db=$DB sysid=$D_SYSID checkpoint=$D_CKPT schema=$D_SCHEMA"
if [ -n "${SV_SERVING_VOLUME:-}" ] && [ "$SV_SERVING_VOLUME" != "$VOL" ]; then abort "SERVING_VOLUME_NOT_DESIGNATED $SV_SERVING_VOLUME"; fi

say "C0-pc3"
L=$(ss -Hltn '( sport = :15461 )'); [ -z "$L" ] || abort "15461_OCCUPIED $L"; echo "15461 absent"
docker ps -a --format '{{.Names}}' | grep -Fx "$NAME" && abort SERVING_NAME_EXISTS; echo "serving name absent"
A=$(docker ps -a --filter volume="$VOL" --format '{{.Names}}'); [ -z "$A" ] || abort "VOLUME_ATTACHED $A"; echo "volume unattached"
docker ps --format '{{.Names}} {{.Ports}}' | grep -E '15461|5432' && abort PORT_PUBLISHER_PRESENT; echo "no 15461/5432 publisher"
pgrep -a postgres && abort HOST_OR_CONTAINER_POSTGRES_PRESENT; echo "no postgres process"
ID=$(docker image inspect --format '{{.Id}}' "$IMG"); [ "$ID" = "$IMG_ID" ] || abort IMAGE_MISMATCH; echo "image $ID"

say "provenance (designated copy only)"
label() { docker volume inspect --format "{{index .Labels \"$1\"}}" "$VOL"; }
P=$(label saintvision.purpose) || abort VOLUME_MISSING
[ "$P" = cp-db-serving ] || abort "VOLUME_NOT_SERVING_PURPOSE $P"
S=$(label saintvision.source); [ "$S" = "$D_SOURCE" ] || abort "VOLUME_SOURCE_MISMATCH $S"
E=$(label saintvision.epoch); [ "$E" = "$D_EPOCH" ] || abort "VOLUME_EPOCH_MISMATCH $E"
echo "labels purpose=$P source=$S epoch=$E"
MV=$(manifest "$VOL"); echo "manifest $MV"; [ "$MV" = "$D_MANIFEST" ] || abort "VOLUME_MANIFEST_MISMATCH $MV"
CD=$(docker run --rm --pull never --network none --user 70:70 -v "$VOL":/v:ro --entrypoint pg_controldata "$IMG" /v/pgdata)
echo "$CD" | grep -E 'cluster state|system identifier|Latest checkpoint location'
echo "$CD" | grep -qE 'Database cluster state: +shut down$' || abort NOT_CLEAN
echo "$CD" | grep -qE "Database system identifier: +$D_SYSID\$" || abort SYSID
echo "$CD" | grep -qE "Latest checkpoint location: +$D_CKPT\$" || abort CHECKPOINT_MISMATCH
say "hba (rule lines only, no secrets)"; docker run --rm --pull never --network none --user 70:70 -v "$VOL":/v:ro --entrypoint sh "$IMG" -c 'grep -vE "^[[:space:]]*(#|$)" /v/pgdata/pg_hba.conf'
say "prod-before"; PB=$(prod); echo "$PB"
LB=$(ss -Hltn | awk '{print $4}' | sort -u); say "listeners-before"; echo $LB
say "readyz-before"; curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://127.0.0.1:8080/readyz

say "C2 run $(date -Is)"
OUT=$(docker run -d --name "$NAME" --label saintvision.purpose=cp-db-serving --label saintvision.epoch="$D_EPOCH" \
  --label saintvision.volume="$VOL" --label saintvision.attempt="$ATTEMPT" --pull never --restart unless-stopped \
  -p 127.0.0.1:15461:5432 --memory 1g \
  -e PGDATA=/var/lib/postgresql/data/pgdata -v "$VOL":/var/lib/postgresql/data "$IMG")
RUN_RC=$?
if [ "$RUN_RC" != 0 ]; then
  # Only a container carrying THIS attempt's label is ours; anything else under the name is not.
  OWN=$(docker ps -a --no-trunc --filter label=saintvision.attempt="$ATTEMPT" --format '{{.ID}}')
  if [ "$(printf '%s\n' "$OWN" | grep -cE '^[0-9a-f]{64}$')" = 1 ]; then CID=$OWN; fi
  abort "RUN_FAILED $RUN_RC"
fi
printf '%s\n' "$OUT" | grep -qxE '[0-9a-f]{64}' || abort "RUN_ID_UNPROVEN"
OWNER=$(docker inspect --format '{{index .Config.Labels "saintvision.attempt"}}' "$OUT")
[ "$OWNER" = "$ATTEMPT" ] || abort "CONTAINER_NOT_OURS $OUT"
CID=$OUT; echo "cid=$CID attempt=$ATTEMPT"
ok=0; for i in $(seq 1 60); do docker exec "$CID" pg_isready -q && ok=1 && break; sleep 1; done
[ "$ok" = 1 ] || abort "PG_NOT_READY_60S"; echo "pg ready after ${i}s"
say "pg_isready-in-container-tcp"; docker exec "$CID" pg_isready -h 127.0.0.1 -p 5432
say "host-tcp-15461"; if timeout 5 bash -c 'exec 3<>/dev/tcp/127.0.0.1/15461' ; then echo "tcp 127.0.0.1:15461 connect ok"; else abort TCP_15461_FAILED; fi
say "container"; docker inspect --format 'id={{.Id}} image={{.Image}} status={{.State.Status}} started={{.State.StartedAt}} restart={{.HostConfig.RestartPolicy.Name}} mem={{.HostConfig.Memory}} ports={{json .HostConfig.PortBindings}} mounts={{range .Mounts}}{{.Name}}:{{.Destination}}:rw={{.RW}} {{end}}' "$CID"
[ "$(docker inspect --format '{{.Image}}' "$CID")" = "$IMG_ID" ] || abort CONTAINER_IMAGE_MISMATCH
M=$(docker inspect --format '{{range .Mounts}}{{.Name}} {{end}}' "$CID"); [ "$M" = "$VOL " ] || abort "UNEXPECTED_MOUNTS $M"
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
C4=$(docker exec -i "$CID" psql -XAtw -F '|' -U postgres -d "$DB" -v ON_ERROR_STOP=1 <<'SQL'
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
# Exactly one row of each kind, equal to the designation. Missing, duplicate or conflicting rows abort.
rows() { printf '%s\n' "$C4" | grep -c "^$1|"; }
only() { printf '%s\n' "$C4" | grep -cxF "$1"; }
[ "$(rows ctx)" = 1 ] && printf '%s\n' "$C4" | grep -qE "^ctx\|on\|[^|]*\|[0-9]+\|f\|$D_SYSID\|$DB\|" || abort C4_IDENTITY_MISMATCH
[ "$(rows alembic)" = 1 ] && [ "$(only "alembic|$D_SCHEMA")" = 1 ] || abort "C4_SCHEMA_MISMATCH"
[ "$(rows epoch)" = 1 ] && printf '%s\n' "$C4" | grep -qE "^epoch\|[^|]*\|$D_EPOCH\$" || abort "C4_EPOCH_MISMATCH"
[ "$(rows inv_tenant)" = 1 ] && [ "$(only "inv_tenant|$D_TENANT")" = 1 ] || abort "C4_TENANT_MISMATCH"
[ "$(rows public_tenant)" = 0 ] || { [ "$(rows public_tenant)" = 1 ] && [ "$(only "public_tenant|$D_TENANT")" = 1 ]; } || abort "C4_TENANT_MISMATCH public"
[ "$(rows ctx_end)" = 1 ] && [ "$(only 'ctx_end|on')" = 1 ] || abort C4_NOT_READ_ONLY
echo "C4_BOUND sysid=$D_SYSID db=$DB schema=$D_SCHEMA epoch=$D_EPOCH tenant=$D_TENANT designation=$DS"
say "pg-log"; docker logs "$CID" 2>&1 | grep -E 'Skipping initialization|redo|ready to accept|not properly shut down|automatic recovery|FATAL|PANIC|ERROR' | head -20
say "listeners-final"; ss -Hltn '( sport = :15461 )'
say "C2_C4_DONE cid=$CID end $(date -Is)"
