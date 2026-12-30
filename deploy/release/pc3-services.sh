#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
ACTION="${1:-config}"
COMPOSE=(docker compose -f "$ROOT/docker-compose.prod.yml")
SERVICES=(postgres minio control-plane worker)

require_execution_approval() {
  [[ "${INV_RELEASE_EXECUTE:-}" == "1" ]] || { echo "INV_RELEASE_EXECUTE=1 is required" >&2; exit 2; }
  [[ "${INV_RELEASE_SOURCE_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo "source SHA is required" >&2; exit 2; }
  [[ "${INV_RELEASE_APPROVED_SHA:-}" == "$INV_RELEASE_SOURCE_SHA" ]] || { echo "approved SHA differs" >&2; exit 2; }
  [[ -s "${INV_RELEASE_BACKUP_RECEIPT:-}" ]] || { echo "nonempty backup receipt is required" >&2; exit 2; }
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
    "${COMPOSE[@]}" config --quiet
    "${COMPOSE[@]}" up -d "${SERVICES[@]}"
    ;;
  stop)
    require_execution_approval
    "${COMPOSE[@]}" stop "${SERVICES[@]}"
    ;;
  *)
    echo "usage: $0 {config|ps|up|stop}" >&2
    exit 2
    ;;
esac
