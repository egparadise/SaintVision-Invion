#!/bin/bash
set -euo pipefail
[[ $EUID == 0 && $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_ACTIONS == true && $GITHUB_REF == refs/heads/ci/codex/new-inputs-s04 && $GITHUB_RUN_ATTEMPT == 1 ]]
df -BM --output=avail /srv /home
root=/run/trial-wal-images
mkdir -m700 "$root"
# The backing files together cannot consume more than 3 GiB, even if both loops fill.
awk '/MemAvailable:/{exit !($2>5242880)}' /proc/meminfo
mount -t tmpfs -o size=3G,mode=0700,nosuid,nodev,noexec tmpfs "$root"
for n in local far; do
  file="$root/$n.img"
  dir="/srv/trial-wal-$n"
  mkdir -m700 "$dir"
  truncate -s 4T "$file"
  mkfs.ext4 -q -F -T largefile4 -m0 -O ^has_journal -E nodiscard,lazy_itable_init=0 "$file"
  mount -o loop,nosuid,nodev,noexec "$file" "$dir"
  mountpoint -q "$dir"
  chmod 700 "$dir"
  df -BM --output=avail "$dir"
done
df -BM --output=used,avail "$root"
