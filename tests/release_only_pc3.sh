#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
umask 077
mkdir -p dist
report="$PWD/dist/release-only.txt"
record() { echo "$*" | tee -a "$report"; }
record "product=$PRODUCT previous=$PRIOR harness=$GITHUB_SHA"
private=$(mktemp -d)
export INV_RELEASE_COMPOSE_PROJECT=pc3fixture INV_POSTGRES_VOLUME=pc3fixture_pg INV_MINIO_VOLUME=pc3fixture_minio
export INV_CONFIG_VOLUME=pc3fixture_api INV_WORKER_CONFIG_VOLUME=pc3fixture_worker
export INV_MINIO_IMAGE=docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629
if [[ ${MINIO_IMAGE:-} == "mirror.gcr.io/${INV_MINIO_IMAGE#docker.io/}" ]]; then INV_MINIO_IMAGE=$MINIO_IMAGE; fi
export SAINTVISION_DEV_CERT_DIR="$private" INV_WEB_AUTH_CONFIG="$private/auth-config.js"
export POSTGRES_PASSWORD="$(openssl rand -hex 18)" MINIO_ROOT_USER=fixture MINIO_ROOT_PASSWORD="$(openssl rand -hex 18)"
export FIXTURE_TENANT="$(cat /proc/sys/kernel/random/uuid)"
export INV_RECOVERY_EPOCH="$(cat /proc/sys/kernel/random/uuid)"
export INV_MIGRATION_DSN="postgresql+psycopg://postgres:$POSTGRES_PASSWORD@127.0.0.1:5432/saintvision"
kpass=$(openssl rand -hex 16)
bpass=$(openssl rand -hex 16)
export INV_RUNTIME_DSN="postgresql://fixture_kernel:$kpass@postgres/saintvision"
export INV_BUSINESS_DSN="postgresql+psycopg://fixture_business:$bpass@postgres/saintvision"
export INV_RELEASE_EXECUTE=1 INV_RELEASE_APPROVED_SHA="$PRODUCT" INV_RELEASE_SOURCE_SHA="$PRODUCT" INV_RELEASE_BACKUP_RECEIPT="$private/receipt.json"
git worktree add --detach "$private/previous" "$PRIOR"
[[ "$(git rev-parse HEAD)" == "$PRODUCT" ]]
compose() { docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml "$@"; }
pc3() { bash deploy/release/pc3-services.sh "$@"; }
ready() {
  for _ in {1..60}; do
    if docker exec saintvision-postgres pg_isready -U postgres -d saintvision >/dev/null 2>&1 &&
        curl -fsS http://127.0.0.1:9000/minio/health/live >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  return 1
}
cd "$private/previous"
for v in "$INV_POSTGRES_VOLUME" "$INV_MINIO_VOLUME" "$INV_CONFIG_VOLUME" "$INV_WORKER_CONFIG_VOLUME"; do
  if docker volume inspect "$v" >/dev/null 2>&1; then exit 2; fi
  docker volume create "$v" >/dev/null
done
record 'initial state only: previous Compose postgres and minio, external volumes, 0074, pre-existing tenant and recovery epoch'
compose up -d postgres minio
ready
store() {
  docker run --rm -i --network host -e MC_HOST_fixture --entrypoint mc "$INV_MINIO_IMAGE" "$@"
}
export MC_HOST_fixture="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
store mb fixture/retained >/dev/null
openssl rand -hex 32 | store pipe fixture/retained/probe >/dev/null
python -m alembic upgrade 0074_device_withdrawal
docker exec saintvision-postgres psql -X -U postgres -d saintvision -v ON_ERROR_STOP=1 -qc "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,'$INV_RECOVERY_EPOCH'); INSERT INTO inv.tenants VALUES ('$FIXTURE_TENANT','previous organization')"
printf '%s\n%s\n' "$kpass" "$kpass" | docker exec -i saintvision-postgres createuser -U postgres -P -g inv_kernel fixture_kernel
printf '%s\n%s\n' "$bpass" "$bpass" | docker exec -i saintvision-postgres createuser -U postgres -P -g inv_app fixture_business
docker exec saintvision-postgres pg_dump -U postgres -Fc saintvision > "$private/db.dump"
docker exec -i saintvision-postgres pg_restore -l < "$private/db.dump" >/dev/null
docker run --rm -v "$INV_MINIO_VOLUME:/data:ro" postgres:16-alpine tar -C /data -cf - . > "$private/store.tar"
tar -tf "$private/store.tar" >/dev/null
printf '{"schemaVersion":"role-release-backup:1","status":"completed","workspaceData":{"working":{"state":"absent-before-first-upgrade"},"objects":{"state":"absent-before-first-upgrade"},"restore":{"state":"absent-before-first-upgrade"}},"sourceSha":"%s","database":"saintvision","postgresVolume":"%s","minioVolume":"%s"}' "$PRODUCT" "$INV_POSTGRES_VOLUME" "$INV_MINIO_VOLUME" > "$INV_RELEASE_BACKUP_RECEIPT"
# Check the previous installation before preparing the new config volumes.
pc3 preflight
record 'previous deployment preflight OK'
services=(saintvision-postgres saintvision-minio)
for name in "${services[@]}"; do
  record "$name restart=$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$name")"
done
snapshot() { docker inspect -f '{{.Id}} {{.State.StartedAt}}' "${services[@]}"; }
before=$(snapshot)
record 'Docker service restart with running data services, not a host power cut'
restart_fixture_docker() {
  local since rc=0
  since=$(date +%s)
  record "$1 before"
  # Hosted runners can have consumed the unit's start budget before this test.
  # Never clear a failed unit or retry a failed restart.
  local state
  state=$(docker_state)
  printf '%s\n' "$state"
  grep -Fxq 'ActiveState=active' <<<"$state"
  grep -Fxq 'SubState=running' <<<"$state"
  grep -Fxq 'Result=success' <<<"$state"
  grep -Fxq 'NRestarts=0' <<<"$state"
  sudo systemctl reset-failed docker.service
  sudo systemctl restart docker || rc=$?
  record "$1 after rc=$rc"
  docker_state || true
  sudo journalctl --no-pager --since "@$since" -u docker.service -u docker.socket -o cat |
    awk '/[Ss]tart request repeated too quickly/{fast++} /start-limit-hit/{limit++} /Failed to start/{failed++} /[Ss]tarted docker.service/{started++} /[Tt]imed out/{timeout++} /[Mm]ain process exited/{exited++} END {printf "journal repeated=%d start-limit-hit=%d failed=%d started=%d timeout=%d exited=%d\n",fast,limit,failed,started,timeout,exited}' |
    tee -a "$report" || true
  return "$rc"
}
docker_state() {
  systemctl show docker.service --property=ActiveState,SubState,Result,NRestarts,StartLimitBurst,StartLimitIntervalUSec,ExecMainStatus |
    tee -a "$report"
}
restart_fixture_docker running
if ready; then
  after=$(snapshot)
  for name in "${services[@]}"; do
    id=$(docker inspect -f '{{.Id}}' "$name")
    grep -q "$id" <<<"$before"
    if grep -Fqx "$(grep "$id" <<<"$after")" <<<"$before"; then record "$name stayed running"; else record "$name restarted"; fi
  done
  pc3 preflight
  record 'automatic recovery DB+MinIO preflight OK'
else
  record 'automatic recovery not confirmed'
  exit 1
fi
export INV_POSTGRES_IMAGE_ID="$(docker inspect --format '{{.Image}}' saintvision-postgres)"
record "before controlled stop: both services ready"
fingerprint() {
  store cat fixture/retained/probe | sha256sum
  docker exec saintvision-postgres psql -U postgres -d saintvision -XAtqc "select (pg_control_system()).system_identifier,version_num,epoch from public.alembic_version cross join inv.control_epoch" | sha256sum
  docker exec saintvision-postgres pg_dump -U postgres -a saintvision | sed '/^\\restrict /d;/^\\unrestrict /d' | sha256sum
  docker run --rm -v "$INV_MINIO_VOLUME:/data:ro" postgres:16-alpine sh -c 'cd /data && sha256sum .minio.sys/format.json'
}
marker=$(fingerprint)
ids=$(docker inspect -f '{{.Id}}' "${services[@]}")
pc3 stop
check_stopped() {
  for name in "${services[@]}"; do
    record "$1 $name running=$(docker inspect -f '{{.State.Running}}' "$name")"
  done
  for action in preflight up; do
    rc=0
    pc3 "$action" >"$private/action.log" 2>&1 || rc=$?
    reason=other
    if grep -q 'running PostgreSQL container does not own' "$private/action.log"; then reason=requires-running-postgres; fi
    record "$1 $action rc=$rc reason=$reason"
    [[ "$rc" == 2 && "$reason" == requires-running-postgres ]]
  done
}
check_stopped manual-stop
restart_fixture_docker stopped
sleep 12
check_stopped daemon-after-stop
cd "$GITHUB_WORKSPACE"
reject_recovery() {
  if pc3 recover-data > "$private/reject" 2>&1; then exit 1; fi
  [[ $(docker inspect -f '{{.State.Running}}' "${services[@]}"|sort -u) == false ]]
  record "refused before either start: $1"
}
receipt() {
  printf '{"schemaVersion":"role-release-backup:1","status":"completed","workspaceData":{"working":{"state":"absent-before-first-upgrade"},"objects":{"state":"absent-before-first-upgrade"},"restore":{"state":"absent-before-first-upgrade"}},"sourceSha":"%s","database":"saintvision","postgresVolume":"%s","minioVolume":"%s"}' "$PRODUCT" "$INV_POSTGRES_VOLUME" "$1" > "$INV_RELEASE_BACKUP_RECEIPT"
}
receipt missing-store
INV_MINIO_VOLUME=missing-store reject_recovery missing
! docker volume inspect missing-store >/dev/null 2>&1
receipt "$INV_WORKER_CONFIG_VOLUME"
INV_MINIO_VOLUME="$INV_WORKER_CONFIG_VOLUME" reject_recovery wrong-volume
receipt "$INV_MINIO_VOLUME"
INV_POSTGRES_IMAGE_ID="sha256:$(printf '%064d' 0)" reject_recovery wrong-image
INV_RELEASE_COMPOSE_PROJECT=other reject_recovery wrong-owner
pc3 recover-data
ready
pc3 recover-data
[[ "$ids" == "$(docker inspect -f '{{.Id}}' "${services[@]}")" && "$marker" == "$(fingerprint)" ]]
record 'recovered twice with original IDs and DB + MinIO fingerprints'
for one in "${services[@]}"; do
  docker stop "$one" >/dev/null
  pc3 recover-data
  ready
  [[ "$ids" == "$(docker inspect -f '{{.Id}}' "${services[@]}")" && "$marker" == "$(fingerprint)" ]]
  record "one stopped and recovered: $one"
done
root=/var/lib/saintvision
if pc3 preflight 2>"$private/missing"; then exit 1; fi
grep -q 'Missing or unsafe' "$private/missing"
sudo bash deploy/release/prepare-workspace-data.sh
backup_trees() {
  local name digest next
  export INV_WORKSPACE_BACKUP_DIR
  INV_WORKSPACE_BACKUP_DIR=$(mktemp -d)
  for name in working objects restore; do
    sudo tar --numeric-owner -C /var/lib/saintvision -cf - "$name" > "$INV_WORKSPACE_BACKUP_DIR/$name.tar"
    digest=$(sha256sum "$INV_WORKSPACE_BACKUP_DIR/$name.tar" | cut -d' ' -f1)
    next="$INV_WORKSPACE_BACKUP_DIR/new.json"
    jq --arg n "$name" --arg d "$digest" '.workspaceData[$n]={state:"backed-up",archiveSha256:$d}' "$INV_RELEASE_BACKUP_RECEIPT" > "$next"
    mv "$next" "$INV_RELEASE_BACKUP_RECEIPT"
  done
  jq --arg now "$(date -u +%FT%T.%6NZ)" '.backupCompletedAt=$now' "$INV_RELEASE_BACKUP_RECEIPT" > "$next"
  mv "$next" "$INV_RELEASE_BACKUP_RECEIPT"
}
cp "$INV_RELEASE_BACKUP_RECEIPT" "$private/absent"
backup_trees
sudo chmod 0755 "$root/working"
if pc3 preflight 2>"$private/wrong"; then exit 1; fi
grep -q 'Missing or unsafe' "$private/wrong"
sudo chmod 0700 "$root/working"
record 'preflight rejects absent and wrong mode'
compose build control-plane worker observer > "$private/build.log" 2>&1
image=$(docker image inspect -f '{{.Id}}' pc3fixture-control-plane)
export BUNDLE="$private/bundle"
mkdir "$BUNDLE"
openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=fixture -addext "subjectAltName=URI:spiffe://saintvision.ai/tenant/$FIXTURE_TENANT/control-plane/epoch/$INV_RECOVERY_EPOCH" -addext extendedKeyUsage=clientAuth -days 1 -keyout "$BUNDLE/client.key" -out "$BUNDLE/client.pem" 2>/dev/null
openssl genpkey -algorithm ED25519 -out "$BUNDLE/sign.key"
openssl genpkey -algorithm ED25519 -out "$BUNDLE/renew.key"
cp "$BUNDLE/client.key" "$BUNDLE/worker.key"
cp "$BUNDLE/client.pem" "$BUNDLE/worker.pem"
PYTHONPATH=services/control-plane/src:src:tests python - <<'PY'
from jwt_support import jwt_fixture
from inv.ids import new_id
from pathlib import Path
from uuid import uuid4
import os,json
p=Path(os.environ['BUNDLE'])
tenant=os.environ['FIXTURE_TENANT']
jwt=jwt_fixture(p,tenant)
root='/run/saintvision/'
w='/run/saintvision-worker/'
profile=json.loads(Path('deploy/release/training-profile.example.json').read_text())
profile['images']=['sha256:'+'1'*64]
api=dict(business=True,identity=dict(tenant_id=tenant,issuer=jwt.issuer,audience=jwt.audience,client_ids=['synthetic-web'],jwks_file=root+'jwks.json'),
         workspace=dict(workingRoot='/var/lib/saintvision/working',snapshotObjectRoot='/var/lib/saintvision/objects',restoreRoot='/var/lib/saintvision/restore',
                        signingKeyFile=root+'sign.key',nodeId=new_id('nod'),resources={'cpu':new_id('res'),'memory':new_id('res')},
                        profile=profile,policyVersion='journey-policy:1',tls=dict(ca_file=root+'client.pem',certificate_file=root+'client.pem',key_file=root+'client.key')))
(p/'api.json').write_text(json.dumps(api))
worker=dict(outputRoot="/var/lib/saintvision/objects",tenantId=tenant,tls=dict(ca_file=w+'worker.pem',certificate_file=w+'worker.pem',key_file=w+'worker.key'))
for name,patch in [('minimal',{}),('lanes',dict(lanes=dict(execution=2,control=5))),('renewal',dict(renewal=dict(keyFiles=[w+'renew.key'],policyVersions=['journey-policy:1'],profileVersions=[profile['version']])))]:
 (p/name).write_text(json.dumps({**worker,**patch}))
PY

export INV_CONFIG_VOLUME=pc3_current_api INV_WORKER_CONFIG_VOLUME=pc3_current_worker
jq -s '.[0] * .[1]' "$BUNDLE/lanes" "$BUNDLE/renewal" > "$BUNDLE/worker.json"
printf %s "$INV_RUNTIME_DSN" > "$private/runtime.dsn"
python tools/prepare_server_config.py --observer-dsn-file "$private/runtime.dsn" --image "$image" --directory "$BUNDLE" --volume "$INV_CONFIG_VOLUME" --worker-volume "$INV_WORKER_CONFIG_VOLUME"
record 'prepared combined lanes and renewal'
pc3 preflight
record 'candidate preflight before migration OK'
[[ "$marker" == "$(fingerprint)" ]]
identity() {
  docker exec saintvision-postgres psql -U postgres -d saintvision -XAtqc "select (pg_control_system()).system_identifier,epoch from inv.control_epoch where singleton"
}
prior_identity=$(identity)
[[ -n "$prior_identity" ]]
python -m alembic upgrade head
[[ "$prior_identity" == "$(identity)" ]]
# Migration intentionally changes the revision and database contents, never the store.
after_migration=$(fingerprint)
[[ "$(sed -n '1p;4p' <<<"$marker")" == "$(sed -n '1p;4p' <<<"$after_migration")" ]]
marker="$after_migration"
record "revision=$(docker exec saintvision-postgres psql -X -U postgres -d saintvision -Atqc 'select version_num from public.alembic_version')"
pc3 preflight
if pc3 up 2>"$private/change"; then exit 1; fi
grep -F "Required INV_RECREATE_DATA='postgres'" "$private/change" || { tail -6 "$private/change"; exit 1; }
[[ "$ids" == "$(docker inspect -f '{{.Id}}' "${services[@]}")" ]]
record 'unapproved replacement refused with both IDs unchanged'
python -u - "$private" <<'PY' &
import time,os,sys,psycopg
from pathlib import Path
d=Path(sys.argv[1])
start=time.monotonic()
last=None
while time.monotonic()-start<100:
    try:
        with psycopg.connect(os.environ['INV_MIGRATION_DSN'].replace('+psycopg',''),connect_timeout=2) as c:
            c.execute('SELECT 1').fetchone()
    except psycopg.Error:
        if last is not None:
            while True:
                try:
                    with psycopg.connect(os.environ['INV_MIGRATION_DSN'].replace('+psycopg',''),connect_timeout=2) as c:
                        c.execute('SELECT 1').fetchone()
                    break
                except psycopg.Error:
                    if time.monotonic()-start>100: raise
                    time.sleep(.05)
            (d/'gap').write_text(str(round(time.monotonic()-last,3)))
            break
    else:
        last=time.monotonic()
        (d/'polling').touch()
    time.sleep(.05)
PY
probe=$!
for i in {1..100}; do [[ -f "$private/polling" ]] && break; sleep .1; done
test -f "$private/polling"
started=$(date +%s%3N)
INV_RECREATE_DATA=postgres pc3 up
elapsed=$(($(date +%s%3N)-started))
wait "$probe"
test -s "$private/gap"
record "first upgrade: up=${elapsed}ms, database last-to-first successful SELECT gap=$(cat "$private/gap")s"
[[ "$marker" == "$(fingerprint)" ]]
[[ "$ids" != "$(docker inspect -f '{{.Id}}' "${services[@]}")" ]]
app_ready() {
  for _ in {1..50}; do
    if curl -fsS http://127.0.0.1:8080/readyz >/dev/null 2>&1 && docker exec saintvision-worker true; then return 0; fi
    sleep 1
  done
  for name in saintvision-control-plane saintvision-worker; do
    record "$name $(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$name")"
    docker logs "$name" 2>&1 | grep -E '^[A-Za-z.]+(Error|Exception):|^Explicit .*unavailable|^  File "/app/' | cut -d: -f1 | sort -u | tail -15 || true
  done
  return 1
}
app_ready
record 'API ready + worker started'
docker exec saintvision-control-plane sh -ec 'for d in working restore objects; do echo "$d" > "/var/lib/saintvision/$d/probe"; done; test ! -w /run/saintvision'
docker exec saintvision-worker sh -ec 'test "$(cat /var/lib/saintvision/objects/probe)" = objects; test ! -e /var/lib/saintvision/working; test ! -w /run/saintvision-worker'
pc3 stop
pc3 recover-data
ready
pc3 preflight
if pc3 up 2>"$private/reason"; then exit 1; fi
grep -q 'workspace backup' "$private/reason"
if INV_RELEASE_BACKUP_RECEIPT="$private/absent" pc3 up 2>"$private/reason"; then exit 1; fi
grep -q 'workspace backup' "$private/reason"
backup_trees
echo broken >> "$INV_WORKSPACE_BACKUP_DIR/working.tar"
if pc3 up 2>"$private/reason"; then exit 1; fi
grep -q 'workspace backup' "$private/reason"
backup_trees
record 'stale backup, first-install absence with existing files and changed local tar refused'
pc3 up
app_ready
record 'explicit stop + recover-data + preflight + up OK'
docker rm -f saintvision-control-plane saintvision-worker >/dev/null
pc3 preflight
pc3 up
app_ready
docker exec saintvision-control-plane sh -ec 'for d in working restore objects; do test "$(cat "/var/lib/saintvision/$d/probe")" = "$d"; done'
record 'recreated services retained data'
# Use the five running IDs for an explicit image-reference rollback.
export INV_RELEASE_ROLLBACK_MANIFEST="$private/pinned.json"
python - <<'PY'
import os, subprocess, json
from pathlib import Path
p = Path(os.environ["INV_RELEASE_ROLLBACK_MANIFEST"])
services = {s: dict(imageId=subprocess.check_output(["docker","inspect","-f","{{.Image}}","saintvision-"+s],text=True).strip())
            for s in ("postgres","minio","control-plane","worker","observer")}
p.write_text(json.dumps(dict(schemaVersion='role-release-inspection:1',composeProject='pc3fixture',services=services)))
PY
backup_trees
for expr in 'del(.workspaceData)' 'del(.workspaceData.working)' '.workspaceData.objects.archiveSha256=""' '.workspaceData.restore.state=""'; do
  jq "$expr" "$INV_RELEASE_BACKUP_RECEIPT" > "$private/incomplete"
  if INV_RELEASE_BACKUP_RECEIPT="$private/incomplete" pc3 rollback 2>"$private/reason"; then exit 1; fi
  grep -q 'workspace backup' "$private/reason"
done
sudo chmod 0755 "$root/restore"
if pc3 rollback 2>"$private/reason"; then exit 1; fi
grep -q 'Missing or unsafe' "$private/reason"
sudo chmod 0700 "$root/restore"
if pc3 rollback 2>"$private/reason"; then exit 1; fi
grep -F "Required INV_RECREATE_DATA='postgres minio'" "$private/reason"
INV_RECREATE_DATA='postgres minio' pc3 rollback
app_ready
docker exec saintvision-control-plane sh -ec 'for d in working restore objects; do test "$(cat "/var/lib/saintvision/$d/probe")" = "$d"; done'
[[ "$marker" == "$(fingerprint)" ]]
record 'rollback preserved three trees and both data volumes; incomplete backup and unsafe restore refused'
