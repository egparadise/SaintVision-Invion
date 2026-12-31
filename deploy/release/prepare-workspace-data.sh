#!/usr/bin/env bash
# Create new PC3 data directories only. Never repair existing ownership in place.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run as root on the deployment host' >&2; exit 2; }
root=/var/lib/saintvision
umask 077
ensure_directory() {
  local path=$1 owner=$2 mode=$3
  if [[ ! -e "$path" && ! -L "$path" ]]; then
    install -d -o "$owner" -g "$owner" -m "$mode" -- "$path"
  fi
  [[ -d "$path" && ! -L "$path" && "$(stat -c %u:%g:%a "$path")" == "$owner:$owner:$mode" ]] ||
    { echo "Refusing existing directory with unexpected type, owner or mode: $path" >&2; exit 2; }
}
ensure_directory "$root" 0 711
for name in working objects restore; do
  ensure_directory "$root/$name" 65532 700
done
