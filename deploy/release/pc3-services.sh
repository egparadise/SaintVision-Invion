#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
ACTION="${1:-config}"
LEGACY="${INV_RELEASE_LEGACY_FOUR:-0}"
case "$LEGACY:$ACTION" in
  0:*|1:preflight|1:rollback) ;;
  *) echo "legacy four is only for explicit rollback and preflight" >&2; exit 2 ;;
esac
PROJECT="${INV_RELEASE_COMPOSE_PROJECT:-}"
[[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "INV_RELEASE_COMPOSE_PROJECT must be explicit and valid" >&2; exit 2; }
COMPOSE=(docker compose --project-name "$PROJECT" -f "$ROOT/docker-compose.prod.yml")
# Select the previous immutable pair before Compose resolves any volume.
if [[ "$ACTION" == rollback && -n "${INV_ROLLBACK_CONFIG_VOLUME:-}${INV_ROLLBACK_WORKER_CONFIG_VOLUME:-}${INV_ROLLBACK_LOCAL_MODELS:-}" ]]; then
  : "${INV_ROLLBACK_CONFIG_VOLUME:?previous API volume required}"
  export INV_CONFIG_VOLUME="$INV_ROLLBACK_CONFIG_VOLUME"
  export INV_WORKER_CONFIG_VOLUME="${INV_ROLLBACK_WORKER_CONFIG_VOLUME:?previous worker volume required}"
  export INV_LOCAL_MODELS="${INV_ROLLBACK_LOCAL_MODELS:?previous model mount flag required}"
fi
case "${INV_LOCAL_MODELS:-0}" in
  0) ;;
  1) COMPOSE+=(-f "$ROOT/deploy/release/local-models.compose.yml") ;;
  *) echo "invalid local model mount flag" >&2; exit 2 ;;
esac
case "${INV_UPLOAD_TLS:-0}" in
  0) ;;
  1) COMPOSE+=(-f "$ROOT/deploy/release/pc3-upload-client.compose.yml") ;;
  *) echo "INV_UPLOAD_TLS must be 0 or 1" >&2; exit 2 ;;
esac
SERVICES=(postgres minio control-plane worker observer)
POSTGRES_CONTAINER=saintvision-postgres
MINIO_CONTAINER=saintvision-minio
# Independent of the server version. Keep in sync with attest_part_writer.py.
readonly MC_IMAGE='docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629'
[[ "${INV_MINIO_IMAGE:-}" =~ ^[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}$ &&
   "${INV_MINIO_IMAGE##*/}" != *:*@* ]] ||
  { echo "INV_MINIO_IMAGE requires repository@sha256:<64 lowercase hex>" >&2; exit 2; }


require_execution_approval() {
  [[ "${INV_RELEASE_EXECUTE:-}" == "1" ]] || { echo "INV_RELEASE_EXECUTE=1 is required" >&2; exit 2; }
  [[ "${INV_RELEASE_SOURCE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo "source SHA is required" >&2; exit 2; }
  [[ "${INV_RELEASE_APPROVED_SHA:-}" == "$INV_RELEASE_SOURCE_SHA" ]] || { echo "approved SHA differs" >&2; exit 2; }
  : "${INV_RELEASE_BACKUP_RECEIPT:?backup receipt required}"
  python "$ROOT/tools/recover_pc3_data.py" --approve "$ACTION" || exit 2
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

require_local_images() {
  local running
  MINIO_ID="$(docker image inspect --format '{{.Id}}' "$INV_MINIO_IMAGE" 2>/dev/null)" &&
    [[ "$MINIO_ID" =~ ^sha256:[0-9a-f]{64}$ ]] ||
    { echo "approved MinIO digest is missing locally" >&2; exit 2; }
  running="$(docker inspect --type container --format '{{.Image}}' "$MINIO_CONTAINER")"
  [[ "$running" == "$MINIO_ID" ]] ||
    { echo "MinIO server image differs; server replacement is outside this release" >&2; exit 2; }
  local audit_image=$MC_IMAGE
  if [[ ${GITHUB_ACTIONS:-} == true && $INV_MINIO_IMAGE == "mirror.gcr.io/${MC_IMAGE#docker.io/}" ]]; then
    audit_image=$INV_MINIO_IMAGE
  fi
  docker image inspect "$audit_image" >/dev/null 2>&1 ||
    { echo "pinned mc audit image is missing locally: $audit_image" >&2; exit 2; }
}

require_workspace_data() {
  local root=/var/lib/saintvision image
  image="$(docker inspect --type container --format '{{.Image}}' "$POSTGRES_CONTAINER")"
  [[ ! -L "$root" && ! -L "$root/working" && ! -L "$root/objects" && ! -L "$root/restore" ]] ||
    { echo "Workspace data symlink refused" >&2; exit 2; }
  docker run --rm --pull=never --network none --read-only --user 65532:65532 \
    --mount "type=bind,src=$root,dst=/base,readonly" \
    --tmpfs /var/lib/postgresql/data \
    --mount "type=bind,src=$root/working,dst=/working" \
    --mount "type=bind,src=$root/objects,dst=/objects" \
    --mount "type=bind,src=$root/restore,dst=/restore" \
    --entrypoint /bin/sh "$image" -ec '
      test "$(stat -c %u:%g:%a /base)" = 0:0:711
      for d in /working /objects /restore; do
        test "$(stat -c %u:%g:%a "$d")" = 65532:65532:700
        test -w "$d" && test -x "$d" || exit 1
      done' || { echo "Missing or unsafe PC3 workspace data directories" >&2; exit 2; }
}

check_data_changes() {
  local service container expected active wanted current changes=() reason
  local hashes images
  hashes="$("${COMPOSE[@]}" config --hash '*')" || exit 2
  for service in postgres minio; do
    container="saintvision-$service"
    expected="$(awk -v s="$service" '$1==s {print $2}' <<< "$hashes")"
    active="$(docker inspect --type container --format '{{index .Config.Labels "com.docker.compose.config-hash"}}' "$container")"
    [[ "$expected" =~ ^[a-f0-9]{64}$ && "$active" =~ ^[a-f0-9]{64}$ ]] ||
      { echo "$service Compose configuration identity unavailable" >&2; exit 2; }
    images="$("${COMPOSE[@]}" config --images "$service")"
    wanted="$(docker image inspect --format '{{.Id}}' "$images")"
    current="$(docker inspect --type container --format '{{.Image}}' "$container")"
    [[ "$current" =~ ^sha256:[a-f0-9]{64}$ && "$wanted" =~ ^sha256:[a-f0-9]{64}$ ]] || exit 2
    reason=
    if [[ "$active" != "$expected" ]]; then
      reason="Compose configuration"
      "${COMPOSE[@]}" config --format json | python "$ROOT/tools/recover_pc3_data.py" --differences "$service"
      if [[ "$service" == postgres && "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/docker-entrypoint-initdb.d/init-db.sql"}}legacy{{end}}{{end}}' "$container")" == legacy ]]; then
        reason+=" (legacy init-db.sql mount removed)"
      fi
    fi
    if [[ "$current" != "$wanted" ]]; then reason+=" image ID"; fi
    if [[ -n "$reason" ]]; then
      echo "$service changed: $reason" >&2
      changes+=("$service")
    fi
  done
  DATA_CHANGES=("${changes[@]}")
  if [[ "$ACTION" == preflight ]]; then
    if (( ${#changes[@]} )); then
      echo "Data recreation required. Review backup and outage before INV_RECREATE_DATA='${changes[*]}'." >&2
    else
      echo "Data recreation not required."
    fi
    return 0
  fi
  if (( ${#changes[@]} )); then
    [[ "${INV_RECREATE_DATA:-}" == "${changes[*]}" ]] ||
      { echo "Review backup and outage. Required INV_RECREATE_DATA='${changes[*]}' for this operation." >&2; exit 2; }
  fi
}

start_release() {
  if (( ${#DATA_CHANGES[@]} )); then
    "${COMPOSE[@]}" up -d --no-build --pull=never --no-deps --wait --wait-timeout 90 "${DATA_CHANGES[@]}"
    require_existing_environment
    require_local_images
  fi
  "${COMPOSE[@]}" up -d --no-build --pull=never --no-deps "${SERVICES[@]:2}"
}

require_observer() {
  "${COMPOSE[@]}" config --services | grep -Fx observer >/dev/null ||
    { echo "observer service required" >&2; exit 2; }
  docker volume inspect "${INV_WORKER_CONFIG_VOLUME:?}-observer" >/dev/null 2>&1 ||
    { echo "observer configuration missing" >&2; exit 2; }
  local observer_image="${PROJECT}-observer"
  if [[ -n "${ROLLBACK_ROWS:-}" ]]; then
    observer_image="$(awk -F '|' '$1=="observer" {print $2}' <<< "$ROLLBACK_ROWS")"
  fi
  docker image inspect "$observer_image" >/dev/null 2>&1 ||
    { echo "observer image missing locally" >&2; exit 2; }
  "${COMPOSE[@]}" run --rm --no-deps -T --pull never observer python -B -m inv.observer_worker --release --check ||
    { echo "observer credentials or database unavailable" >&2; exit 2; }
}

verify_rollback() {
  local service image container actual
  while IFS='|' read -r service image; do
    container="$("${COMPOSE[@]}" ps -q "$service")"
    [[ -n "$container" ]] || { echo "rollback service not running: $service" >&2; exit 2; }
    actual="$(docker inspect --type container --format '{{.Image}}' "$container")"
    [[ "$actual" == "$image" ]] || { echo "rollback image differs: $service" >&2; exit 2; }
  done <<< "$ROLLBACK_ROWS"
}
rollback_images() {
  local manifest="${INV_RELEASE_ROLLBACK_MANIFEST:-}" service image
  [[ -s "$manifest" ]] || { echo "previous release manifest is required" >&2; exit 2; }
  ROLLBACK_ROWS="$(python - "$manifest" "$PROJECT" "$LEGACY" <<'PY'
import json
from pathlib import Path
import re
import sys

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if manifest.get("schemaVersion") != "role-release-inspection:1" or manifest.get("composeProject") != sys.argv[2]:
    raise SystemExit("rollback manifest project differs")
services = manifest.get("services")
expected = {"postgres", "minio", "control-plane", "worker"}
if sys.argv[3] != "1":
    expected.add("observer")
if not isinstance(services, dict) or set(services) != expected:
    raise SystemExit("rollback manifest must pin every PC3 service")
for name, service in services.items():
    image = service.get("imageId", "") if isinstance(service, dict) else ""
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise SystemExit("rollback image ID differs")
    sys.stdout.buffer.write(f"{name}|{image}\n".encode("ascii"))
PY
)"
  while IFS='|' read -r service image; do
    [[ -n "$service" ]] || continue
    docker image inspect "$image" >/dev/null 2>&1 || { echo "previous image is missing locally" >&2; exit 2; }
    [[ "$service" != minio || "$image" == "$MINIO_ID" ]] ||
      { echo "rollback would change MinIO server image" >&2; exit 2; }
  done <<< "$ROLLBACK_ROWS"
  if [[ "$LEGACY" == 1 ]]; then
    echo "Legacy four-service rollback: observer will stop. Keep scheduling closed." >&2
    SERVICES=(postgres minio control-plane worker)
  fi
  # Compose reads only the previously validated IDs, never mutable tags.
  ROLLBACK_FILE="$(mktemp)"
  trap 'rm -f -- "$ROLLBACK_FILE"' EXIT
  {
    printf 'services:\n'
    while IFS='|' read -r service image; do
      printf '  %s:\n    image: "%s"\n' "$service" "$image"
    done <<< "$ROLLBACK_ROWS"
  } > "$ROLLBACK_FILE"
  COMPOSE+=(-f "$ROLLBACK_FILE")
  "${COMPOSE[@]}" config --quiet
}

case "$ACTION" in
  config)
    "${COMPOSE[@]}" config --quiet
    ;;
  preflight)
    "${COMPOSE[@]}" config --quiet
    require_existing_environment
    require_workspace_data
    require_local_images
    if [[ "$LEGACY" == 1 || -n "${INV_RELEASE_ROLLBACK_MANIFEST:-}" ]]; then
      rollback_images
    fi
    check_data_changes
    if [[ "$LEGACY" == 0 ]]; then require_observer; fi
    ;;
  recover-data)
    require_execution_approval
    python "$ROOT/tools/recover_pc3_data.py"
    ;;
  ps)
    "${COMPOSE[@]}" ps "${SERVICES[@]}"
    ;;
  up)
    require_execution_approval
    require_existing_environment
    require_workspace_data
    require_local_images
    "${COMPOSE[@]}" config --quiet
    check_data_changes
    require_observer
    start_release
    ;;
  rollback)
    require_execution_approval
    require_existing_environment
    require_workspace_data
    require_local_images
    "${COMPOSE[@]}" config --quiet
    rollback_images
    check_data_changes
    if [[ "$LEGACY" == 0 ]]; then require_observer; fi
    "${COMPOSE[@]}" stop observer
    start_release
    verify_rollback
    ;;
  stop)
    require_execution_approval
    "${COMPOSE[@]}" stop "${SERVICES[@]}"
    ;;
  *)
    echo "usage: $0 {config|preflight|recover-data|ps|up|rollback|stop}" >&2
    exit 2
    ;;
esac
