#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
umask 077
mkdir -p dist
report="$PWD/dist/release-only.txt"
record() { echo "$*" | tee -a "$report"; }
record "product=$PRODUCT previous=$PRIOR harness=$GITHUB_SHA"
private=$(mktemp -d)
if [[ $# == 0 ]]; then
  export PRIVATE="$private"
  readonly event_script="$PWD/tests/first_job_events.py"
  trap 'rc=$?; if ((rc)); then python "$event_script" >/dev/null 2>&1 || true; fi; exit "$rc"' EXIT
fi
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
export PRIVATE=$private
echo 'Prior lan_pilot init for identity and PKI. Initial 0074 fixture only: epoch, tenant, offline node and closed control gate, two DB logins. No direct writes after upgrade starts.'
addr=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
python tools/lan_pilot.py --state "$private/pilot" init --server-ip "$addr" --node-ip "$addr" --allow-server-node-colocation > "$private/pilot.log"
state="$private/pilot/private-state.json"
export INV_RECOVERY_EPOCH=$(jq -r .epoch "$state")
export FIXTURE_TENANT=$(jq -r .tenantId "$state")
node=$(jq -r .nodeId "$state")
python - <<'PY'
import os,json
from pathlib import Path
p=Path(os.environ['PRIVATE'])/'pilot/private-state.json'
d=json.loads(p.read_text())
d['adminDSN']=os.environ['INV_MIGRATION_DSN'].replace('+psycopg','')
d['runtimeDSN']=os.environ['INV_RUNTIME_DSN'].replace('@postgres/', '@127.0.0.1:5432/')
p.write_text(json.dumps(d))
PY
python -m alembic upgrade 0074_device_withdrawal
docker exec saintvision-postgres psql -X -U postgres -d saintvision -v ON_ERROR_STOP=1 -qc "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,'$INV_RECOVERY_EPOCH'); INSERT INTO inv.tenants VALUES ('$FIXTURE_TENANT','previous organization'); INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES ('$FIXTURE_TENANT','$node','offline','$INV_RECOVERY_EPOCH'); UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id='$FIXTURE_TENANT'"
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

cd "$GITHUB_WORKSPACE"
export INV_CONFIG_VOLUME=pc3_current_api INV_WORKER_CONFIG_VOLUME=pc3_current_worker
export INV_POSTGRES_IMAGE_ID=$(docker inspect -f '{{.Image}}' saintvision-postgres)
sudo bash deploy/release/prepare-workspace-data.sh
openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=localhost -days 1 -keyout "$private/saintvision.key" -out "$private/saintvision.crt" 2>/dev/null
echo '// Disposable PKCE IdP configured per browser' > "$INV_WEB_AUTH_CONFIG"
chmod 644 "$INV_WEB_AUTH_CONFIG"
echo '127.0.0.1 portal.sv.lan idp.sv.lan' | sudo tee -a /etc/hosts >/dev/null
mkdir "$private/nginx"
cp "$INV_WEB_AUTH_CONFIG" apps/web/dist/auth-config.js
sed -e 's/@HTTPS_PORT@/443/g;s/@UPSTREAM_SCHEME@/http/g;s/@UPSTREAM_HOST@/127.0.0.1/g;s/@UPSTREAM_PORT@/8080/g;s/@UPSTREAM_TLS_NAME@/cp.sv.lan/g' \
    -e 's|@PORTAL_CERTIFICATE@|/cert.pem|g;s|@PORTAL_CERTIFICATE_KEY@|/key.pem|g;s|@UPSTREAM_CA@|/cert.pem|g' \
    deploy/release/nginx/portal-gateway.conf.template > "$private/nginx/portal.conf"
compose build control-plane worker observer > "$private/build.log" 2>&1 || { tail -12 "$private/build.log"; exit 1; }
export BACKEND=$(docker image inspect -f '{{.Id}}' pc3fixture-control-plane)
python -u tests/release_journey.py "$@"
