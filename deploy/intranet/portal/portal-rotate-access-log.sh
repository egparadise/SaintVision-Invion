#!/usr/bin/env bash
# Rotate the gateway measurement log without losing a line.
# The host renames the file, Nginx reopens it on SIGUSR1, and the archive is sealed with a
# SHA-256 sidecar once it stops growing. Archives are never deleted here: removal is an
# operator decision after collection.

set -euo pipefail
umask 077

CONTAINER_NAME="${PORTAL_CONTAINER_NAME:-saintvision-portal}"
PORTAL_INSTANCE="${PORTAL_INSTANCE:-main}"
STATE_DIR="${PORTAL_STATE_DIR:-${HOME}/.local/state/saintvision-portal/${PORTAL_INSTANCE}}"
LOG_DIR="${STATE_DIR}/access-log"
ACTIVE="${LOG_DIR}/gateway-access.jsonl"
WAIT_SECONDS="${PORTAL_ROTATE_WAIT_SECONDS:-15}"

fail() {
    echo "ERROR: $*" >&2
    exit 1
}

label() {
    docker inspect --format "{{index .Config.Labels \"ai.saintvision.$1\"}}" "$CONTAINER_NAME" 2>/dev/null || true
}

[[ "$WAIT_SECONDS" =~ ^[1-9][0-9]{0,2}$ ]] || fail "PORTAL_ROTATE_WAIT_SECONDS must be 1..999."
[[ -d "$LOG_DIR" && ! -L "$LOG_DIR" ]] || fail "Log directory $LOG_DIR is missing or a symbolic link."
[[ ! -L "$ACTIVE" ]] || fail "Active log is a symbolic link."
if [[ "$(label service)" != "portal" || "$(label workload)" != "intranet-portal" \
    || "$(label node)" != "node2" || "$(label instance)" != "$PORTAL_INSTANCE" ]]; then
    fail "Container '$CONTAINER_NAME' does NOT match the owner tuple. Nothing was changed."
fi

LOCK="${LOG_DIR}/.rotate.lock"
mkdir "$LOCK" 2>/dev/null || fail "Another rotation holds $LOCK. Remove it only if no rotation is running."
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

if [[ ! -s "$ACTIVE" ]]; then
    echo "Nothing to rotate."
    exit 0
fi

ARCHIVE="${LOG_DIR}/gateway-access-$(date -u +%Y%m%dT%H%M%SZ)-$$.jsonl"
[[ ! -e "$ARCHIVE" ]] || fail "Archive $ARCHIVE already exists."
mv "$ACTIVE" "$ARCHIVE"

# Until Nginx reopens, it keeps appending to the renamed file, so nothing is lost here.
restore() {
    if [[ ! -e "$ACTIVE" ]]; then
        mv "$ARCHIVE" "$ACTIVE"
        fail "$1 The log was put back under its active name; nothing was lost."
    fi
    fail "$1 Lines may be in both $ACTIVE and $ARCHIVE; keep both."
}

docker kill --signal USR1 "$CONTAINER_NAME" >/dev/null 2>&1 || restore "Nginx could not be signalled."

deadline=$((SECONDS + WAIT_SECONDS))
while [[ ! -e "$ACTIVE" ]]; do
    (( SECONDS < deadline )) || restore "Nginx did not reopen its log."
    sleep 0.2
done

# Workers reopen shortly after the master; seal only when the archive has settled.
previous=-1
stable=0
while (( stable < 3 )); do
    (( SECONDS < deadline )) || fail "Archive $ARCHIVE is still growing; it is kept unsealed."
    current=$(wc -c < "$ARCHIVE")
    if (( current == previous )); then stable=$((stable + 1)); else stable=0; fi
    previous=$current
    sleep 0.5
done

(cd -- "$LOG_DIR" && sha256sum "$(basename -- "$ARCHIVE")" > "$(basename -- "$ARCHIVE").sha256")
chmod 0400 "$ARCHIVE" "$ARCHIVE.sha256"
echo "Rotated: $ARCHIVE ($(wc -l < "$ARCHIVE") lines)"
