#!/bin/bash
# Run with sudo unshare --mount --propagation private bash ... /path/to/static.test
set -euo pipefail
test "$(id -u)" = 0
test "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)"
root=$(mktemp -d)
trap 'umount -R "$root" && rmdir "$root"' EXIT
mount -t tmpfs tmpfs "$root"
# Mirror the root-owned, non-writable image trust ancestors. A fresh
# tmpfs defaults to a writable scratch directory, unlike an image root.
stat -c 'Initial tmpfs root mode %a' "$root"
chmod 0755 "$root"
umask 022
mkdir -p "$root"/{etc/saintvision,config,contribution,proc,tmp}
ln -s /config/transition-approval "$root/etc/saintvision/node-transition-approval"
cp "$1" "$root/node.test"
chmod 755 "$root/node.test"
mount -t tmpfs tmpfs "$root/tmp"
mkdir "$root/tmp"/{config,data}
mount --bind /proc "$root/proc"
mount --bind "$root/tmp/config" "$root/config"
mount --bind "$root/tmp/data" "$root/contribution"
mount -o remount,bind,ro "$root/config"
mount -o remount,bind,ro "$root/contribution"
mount -o remount,ro "$root"
INV_FIXED_STORAGE_FIXTURE=1 chroot "$root" /node.test -test.v -test.run '^TestFixedStoragePrivateMount$'
