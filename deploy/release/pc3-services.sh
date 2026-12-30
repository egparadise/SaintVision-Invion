#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
ACTION="${1:-config}"
PROJECT="${INV_RELEASE_COMPOSE_PROJECT:-}"
[[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "INV_RELEASE_COMPOSE_PROJECT must be explicit and valid" >&2; exit 2; }
COMPOSE=(docker compose --project-name "$PROJECT" -f "$ROOT/docker-compose.prod.yml")
case "${INV_UPLOAD_TLS:-0}" in
  0) ;;
  1) COMPOSE+=(-f "$ROOT/deploy/release/pc3-upload-client.compose.yml") ;;
  *) echo "INV_UPLOAD_TLS must be 0 or 1" >&2; exit 2 ;;
esac
SERVICES=(postgres minio control-plane worker)
POSTGRES_CONTAINER=saintvision-postgres
MINIO_CONTAINER=saintvision-minio

require_execution_approval() {
  [[ "${INV_RELEASE_EXECUTE:-}" == "1" ]] || { echo "INV_RELEASE_EXECUTE=1 is required" >&2; exit 2; }
  [[ "${INV_RELEASE_SOURCE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo "source SHA is required" >&2; exit 2; }
  [[ "${INV_RELEASE_APPROVED_SHA:-}" == "$INV_RELEASE_SOURCE_SHA" ]] || { echo "approved SHA differs" >&2; exit 2; }
  python - "${INV_RELEASE_BACKUP_RECEIPT:-}" "$INV_RELEASE_SOURCE_SHA" "${INV_POSTGRES_VOLUME:-}" "${INV_MINIO_VOLUME:-}" <<'PY'
import json
from pathlib import Path
import sys

path, source_sha, postgres_volume, minio_volume = sys.argv[1:]
try:
    receipt = json.loads(Path(path).read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as error:
    raise SystemExit("a readable JSON backup receipt is required") from error
expected = {
    "schemaVersion": "role-release-backup:1",
    "status": "completed",
    "sourceSha": source_sha,
    "database": "saintvision",
    "postgresVolume": postgres_volume,
    "minioVolume": minio_volume,
}
if not postgres_volume or not minio_volume or any(receipt.get(key) != value for key, value in expected.items()):
    raise SystemExit("backup receipt does not match the approved source and existing volumes")
PY
}

require_existing_environment() {
  local volume actual identity
  for volume in "${INV_POSTGRES_VOLUME:-}" "${INV_MINIO_VOLUME:-}"; do
    [[ "$volume" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || { echo "existing volume names are required" >&2; exit 2; }
    docker volume inspect "$volume" >/dev/null 2>&1 || { echo "existing volume is missing" >&2; exit 2; }
  done
  actual="$(docker inspect --format '{{if .State.Running}}{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}{{end}}' "$POSTGRES_CONTAINER")"
  [[ "$actual" == "$INV_POSTGRES_VOLUME" ]] || { echo "running PostgreSQL container does not own the approved volume" >&2; exit 2; }
  actual="$(docker inspect --format '{{if .State.Running}}{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}{{end}}' "$MINIO_CONTAINER")"
  [[ "$actual" == "$INV_MINIO_VOLUME" ]] || { echo "running object-store container does not own the approved volume" >&2; exit 2; }
  identity="$(docker exec "$POSTGRES_CONTAINER" psql -U postgres -d saintvision -Atqc "SELECT current_database() || '|' || (SELECT count(*)::text FROM public.alembic_version) || '|' || (SELECT count(*)::text FROM inv.control_epoch WHERE singleton)")"
  [[ "$identity" == "saintvision|1|1" ]] || { echo "existing volume is empty or is not the approved SaintVision database" >&2; exit 2; }
}

compose_image() {
  "${COMPOSE[@]}" config --format json | python -c 'import json,sys; print(json.load(sys.stdin)["services"][sys.argv[1]]["image"])' "$1"
}

rollback_images() {
  local manifest="${INV_RELEASE_ROLLBACK_MANIFEST:-}" rows service image reference
  [[ -s "$manifest" ]] || { echo "previous release manifest is required" >&2; exit 2; }
  rows="$(python - "$manifest" "$PROJECT" <<'PY'
import json
from pathlib import Path
import re
import sys

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if manifest.get("schemaVersion") != "role-release-inspection:1" or manifest.get("composeProject") != sys.argv[2]:
    raise SystemExit("rollback manifest project differs")
services = manifest.get("services")
expected = {"postgres", "minio", "control-plane", "worker"}
if not isinstance(services, dict) or set(services) != expected:
    raise SystemExit("rollback manifest must pin every PC3 service")
for name, service in services.items():
    image = service.get("imageId", "") if isinstance(service, dict) else ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise SystemExit("rollback image ID differs")
    print(f"{name}|{image}")
PY
)"
  while IFS='|' read -r service image; do
    [[ -n "$service" ]] || continue
    docker image inspect "$image" >/dev/null 2>&1 || { echo "previous image is missing locally" >&2; exit 2; }
    reference="$(compose_image "$service")"
    docker tag "$image" "$reference"
  done <<< "$rows"
}

case "$ACTION" in
  config)
    "${COMPOSE[@]}" config --quiet
    ;;
  ps)
    "${COMPOSE[@]}" ps "${SERVICES[@]}"
    ;;
  up)
    require_execution_approval
    require_existing_environment
    "${COMPOSE[@]}" config --quiet
    "${COMPOSE[@]}" up -d --no-build --pull=never "${SERVICES[@]}"
    ;;
  rollback)
    require_execution_approval
    require_existing_environment
    "${COMPOSE[@]}" config --quiet
    rollback_images
    "${COMPOSE[@]}" up -d --no-build --pull=never "${SERVICES[@]}"
    ;;
  stop)
    require_execution_approval
    "${COMPOSE[@]}" stop "${SERVICES[@]}"
    ;;
  *)
    echo "usage: $0 {config|ps|up|rollback|stop}" >&2
    exit 2
    ;;
esac
