#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted ]]
private=$PRIVATE
docker exec saintvision-postgres pg_dump -U postgres -Fc saintvision > "$private/current.dump"
docker exec -i saintvision-postgres pg_restore -l < "$private/current.dump" >/dev/null
docker run --rm -v "$INV_MINIO_VOLUME:/data:ro" postgres:16-alpine tar -C /data -cf - . > "$private/current.tar"
backup_trees() {
  local name digest next
  export INV_WORKSPACE_BACKUP_DIR
  INV_WORKSPACE_BACKUP_DIR=$PRIVATE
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
