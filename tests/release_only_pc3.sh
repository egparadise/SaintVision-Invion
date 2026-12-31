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
export SAINTVISION_DEV_CERT_DIR="$private" INV_WEB_AUTH_CONFIG="$private/auth-config.js"
export POSTGRES_PASSWORD="$(openssl rand -hex 18)" MINIO_ROOT_USER=fixture MINIO_ROOT_PASSWORD="$(openssl rand -hex 18)"
export INV_RECOVERY_EPOCH="$(cat /proc/sys/kernel/random/uuid)"
export INV_MIGRATION_DSN="postgresql+psycopg://postgres:$POSTGRES_PASSWORD@127.0.0.1:5432/saintvision"
export INV_RUNTIME_DSN="postgresql://fixture_kernel:$(openssl rand -hex 16)@postgres/saintvision"
export INV_BUSINESS_DSN="postgresql://fixture_business:$(openssl rand -hex 16)@postgres/saintvision"
export INV_RELEASE_EXECUTE=1 INV_RELEASE_APPROVED_SHA="$PRODUCT" INV_RELEASE_SOURCE_SHA="$PRODUCT" INV_RELEASE_BACKUP_RECEIPT="$private/receipt.json"
git worktree add --detach "$private/previous" "$PRIOR"
git worktree add --detach "$private/product" "$PRODUCT"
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
record 'initial state only: previous Compose postgres and minio, external volumes, 0074, one pre-existing recovery epoch'
compose up -d postgres minio
ready
python -m alembic upgrade 0074_device_withdrawal
docker exec saintvision-postgres psql -X -U postgres -d saintvision -v ON_ERROR_STOP=1 -qc "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,'$INV_RECOVERY_EPOCH')"
docker exec saintvision-postgres pg_dump -U postgres -Fc saintvision > "$private/db.dump"
docker exec -i saintvision-postgres pg_restore -l < "$private/db.dump" >/dev/null
docker run --rm -v "$INV_MINIO_VOLUME:/data:ro" postgres:16-alpine tar -C /data -cf - . > "$private/store.tar"
tar -tf "$private/store.tar" >/dev/null
printf '{"schemaVersion":"role-release-backup:1","status":"completed","sourceSha":"%s","database":"saintvision","postgresVolume":"%s","minioVolume":"%s"}' "$PRODUCT" "$INV_POSTGRES_VOLUME" "$INV_MINIO_VOLUME" > "$INV_RELEASE_BACKUP_RECEIPT"
cd "$private/product"
pc3 preflight
record 'preflight before migration OK'
python -m alembic upgrade head
pc3 preflight
record "revision=$(docker exec saintvision-postgres psql -X -U postgres -d saintvision -Atqc 'select version_num from public.alembic_version')"
services=(saintvision-postgres saintvision-minio)
for name in "${services[@]}"; do
  record "$name restart=$(docker inspect -f '{{.HostConfig.RestartPolicy.Name}}' "$name")"
done
snapshot() { docker inspect -f '{{.Id}} {{.State.StartedAt}}' "${services[@]}"; }
before=$(snapshot)
record 'Docker service restart with running data services, not a host power cut'
sudo systemctl restart docker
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
sudo systemctl restart docker
sleep 12
check_stopped daemon-after-stop
cd "$GITHUB_WORKSPACE"
reject_recovery() {
  if pc3 recover-data > "$private/reject" 2>&1; then exit 1; fi
  [[ $(docker inspect -f '{{.State.Running}}' "${services[@]}"|sort -u) == false ]]
  record "refused before either start: $1"
}
receipt() {
  printf '{"schemaVersion":"role-release-backup:1","status":"completed","sourceSha":"%s","database":"saintvision","postgresVolume":"%s","minioVolume":"%s"}' "$PRODUCT" "$INV_POSTGRES_VOLUME" "$1" > "$INV_RELEASE_BACKUP_RECEIPT"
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
pc3 preflight
record 'recovery preflight OK'
