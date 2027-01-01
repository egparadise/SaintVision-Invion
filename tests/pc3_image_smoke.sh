#!/usr/bin/env bash
# Dedicated disposable GitHub-hosted VM only. Never run on a deployment host.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
export INV_RELEASE_COMPOSE_PROJECT=pincheck
export INV_RELEASE_SOURCE_SHA="$GITHUB_SHA" INV_RELEASE_APPROVED_SHA="$GITHUB_SHA" INV_RELEASE_EXECUTE=1
export INV_RELEASE_BACKUP_RECEIPT="$RUNNER_TEMP/receipt.json"
export INV_RELEASE_ROLLBACK_MANIFEST="$RUNNER_TEMP/previous.json"
export INV_POSTGRES_VOLUME=pincheck-db INV_MINIO_VOLUME=pincheck-store
export INV_CONFIG_VOLUME=pincheck-config INV_WORKER_CONFIG_VOLUME=pincheck-worker
export INV_WEB_AUTH_CONFIG="$PWD/README.md" SAINTVISION_DEV_CERT_DIR="$RUNNER_TEMP"
export INV_RUNTIME_DSN=unused INV_BUSINESS_DSN=unused INV_RECOVERY_EPOCH=00000000-0000-0000-0000-000000000001
export POSTGRES_PASSWORD="$(openssl rand -hex 24)" MINIO_ROOT_USER=fixture MINIO_ROOT_PASSWORD="$(openssl rand -hex 24)"
export INV_MINIO_IMAGE='docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629'
pc3=(bash deploy/release/pc3-services.sh)
compose=(docker compose -p pincheck -f docker-compose.prod.yml)
for v in "$INV_POSTGRES_VOLUME" "$INV_MINIO_VOLUME" "$INV_CONFIG_VOLUME" "$INV_WORKER_CONFIG_VOLUME" "$INV_WORKER_CONFIG_VOLUME-observer"; do
  docker volume create "$v" >/dev/null
done
INV_MINIO_IMAGE=$(python3 "$GITHUB_WORKSPACE/tools/ci_images.py" --ref "$INV_MINIO_IMAGE")
[[ "$INV_MINIO_IMAGE" == mirror.gcr.io/* ]] || INV_MINIO_IMAGE="docker.io/$INV_MINIO_IMAGE"
other=$(python3 "$GITHUB_WORKSPACE/tools/ci_images.py" --ref postgres:16-alpine)
"${compose[@]}" up -d --pull never --wait postgres minio
docker exec saintvision-postgres psql -v ON_ERROR_STOP=1 -U postgres -d saintvision -c '
 CREATE SCHEMA inv;
 CREATE TABLE inv.control_epoch(singleton boolean);
 INSERT INTO inv.control_epoch VALUES (true);
 CREATE TABLE public.alembic_version(version_num text);
 INSERT INTO public.alembic_version VALUES ($$fixture$$);'
curl --retry 10 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:9000/minio/health/live
printf '{"schemaVersion":"role-release-backup:1","status":"completed","workspaceData":{"working":{"state":"absent-before-first-upgrade"},"objects":{"state":"absent-before-first-upgrade"},"restore":{"state":"absent-before-first-upgrade"}},"sourceSha":"%s","database":"saintvision","postgresVolume":"pincheck-db","minioVolume":"pincheck-store"}' "$GITHUB_SHA" > "$INV_RELEASE_BACKUP_RECEIPT"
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
backup_trees
# This test only exercises image pinning. The role smoke uses the actual
# observer credentials and process, including its preflight and health check.
docker build -q -t pincheck-observer - <<'EOF'
FROM postgres:16-alpine
ENTRYPOINT ["sh","-c","case $# in 0) exit 1;; esac; case $* in *--check) exit 0;; *) exec sleep 1800;; esac","fixture"]
EOF
INV_RELEASE_ROLLBACK_MANIFEST= "${pc3[@]}" preflight
before="$(docker inspect -f '{{.Id}}' saintvision-minio)"
reject() {
  if INV_MINIO_IMAGE="$1" "${pc3[@]}" up 2>"$RUNNER_TEMP/reason"; then exit 1; fi
  grep -Fq "$2" "$RUNNER_TEMP/reason"
  [[ "$(docker inspect -f '{{.Id}}' saintvision-minio)" == "$before" ]]
}
reject minio/minio:latest INV_MINIO_IMAGE
reject "invalid.example/store@sha256:$(printf '%064d' 0)" 'missing locally'
reject "$other" 'server image differs'
echo 'Tag, missing server and changed server refused before recreation'
# The API and workers are stand-ins. Give each version a different ID.
for variant in previous current; do
  docker build -q -t "pinfixture:$variant" - <<EOF
FROM postgres:16-alpine
LABEL revision=$variant
ENTRYPOINT ["sh","-c","case \$* in *--check) exit 0;; *) exec sleep 1800;; esac","fixture"]
EOF
  for service in control-plane worker observer; do docker tag "pinfixture:$variant" "pincheck-$service"; done
  "${pc3[@]}" up
  if [[ "$variant" == previous ]]; then
    python - "$INV_RELEASE_ROLLBACK_MANIFEST" <<'PY'
import json, subprocess, sys
services = {}
for name in ("postgres", "minio", "control-plane", "worker", "observer"):
    image = subprocess.check_output(["docker","inspect","-f","{{.Image}}","saintvision-"+name],text=True).strip()
    services[name] = {"imageId": image}
with open(sys.argv[1],"w") as out:
    json.dump(dict(schemaVersion="role-release-inspection:1",composeProject="pincheck",services=services),out)
PY
  fi
done
current="$(docker image inspect -f '{{.Id}}' pinfixture:current)"
previous="$(docker image inspect -f '{{.Id}}' pinfixture:previous)"
[[ "$previous" != "$current" ]]
for name in control-plane worker observer; do
  [[ "$(docker inspect -f '{{.Image}}' "saintvision-$name")" == "$current" ]]
done
four="$RUNNER_TEMP/first-four.json"
jq 'del(.services.observer)' "$INV_RELEASE_ROLLBACK_MANIFEST" > "$four"
observer_before="$(docker inspect -f '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' saintvision-observer)"
[[ "$observer_before" == *" true" ]]
INV_RELEASE_LEGACY_FOUR=1 INV_RELEASE_ROLLBACK_MANIFEST="$four" "${pc3[@]}" preflight 2>"$RUNNER_TEMP/first-preview"
grep -Fq "Data recreation required. Review backup and outage before INV_RECREATE_DATA='postgres minio'" "$RUNNER_TEMP/first-preview"
if INV_RELEASE_LEGACY_FOUR=1 INV_RELEASE_ROLLBACK_MANIFEST="$four" "${pc3[@]}" rollback 2>"$RUNNER_TEMP/first-refusal"; then exit 1; fi
grep -Fq "Required INV_RECREATE_DATA='postgres minio'" "$RUNNER_TEMP/first-refusal"
[[ "$(docker inspect -f '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' saintvision-observer)" == "$observer_before" ]]
echo "First legacy rollback without recreation consent refused before stopping observer"
if "${pc3[@]}" rollback 2>"$RUNNER_TEMP/rollback-refusal"; then exit 1; fi
grep -Fq "Required INV_RECREATE_DATA='postgres minio'" "$RUNNER_TEMP/rollback-refusal"
INV_RECREATE_DATA='postgres minio' "${pc3[@]}" rollback
for name in control-plane worker observer; do
  [[ "$(docker inspect -f '{{.Image}}' "saintvision-$name")" == "$previous" ]]
  [[ "$(docker image inspect -f '{{.Id}}' "pincheck-$name")" == "$current" ]]
done
"${pc3[@]}" preflight
echo 'All five IDs restored, original tags preserved and MinIO verified'

backup_trees
# The previous worker volume exists, but it never had an observer companion.
docker volume create pincheck-legacy-worker >/dev/null
export INV_WORKER_CONFIG_VOLUME=pincheck-legacy-worker
if docker volume inspect pincheck-legacy-worker-observer >/dev/null 2>&1; then exit 1; fi
if "${pc3[@]}" preflight; then exit 1; fi
if INV_RELEASE_LEGACY_FOUR=1 "${pc3[@]}" rollback; then exit 1; fi
python - "$INV_RELEASE_ROLLBACK_MANIFEST" <<'PY'
import json,sys
from pathlib import Path
path=Path(sys.argv[1])
data=json.loads(path.read_text())
del data["services"]["observer"]
path.write_text(json.dumps(data))
PY
if "${pc3[@]}" rollback; then exit 1; fi
export INV_RELEASE_LEGACY_FOUR=1
"${pc3[@]}" preflight
"${pc3[@]}" rollback
[[ "$(docker inspect -f '{{.State.Running}}' saintvision-observer)" == false ]]
if docker volume inspect pincheck-legacy-worker-observer >/dev/null 2>&1; then exit 1; fi
echo 'Legacy four restored without observer volume; observer stopped'
