#!/bin/bash
set -euo pipefail
[[ $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $(id -u) == 0 ]]
[[ $(readlink /proc/self/ns/mnt) != "$(readlink /proc/1/ns/mnt)" ]]
# Keep the original tool cache and installed files, isolate only their parent.
mkdir -m700 /root/trial-opt
mount --bind /opt /root/trial-opt
mount -t tmpfs -o mode=0755,size=4m tmpfs /opt
for dir in saintvision hostedtoolcache microsoft; do
    mkdir -m755 "/opt/$dir"
    mount --bind "/root/trial-opt/$dir" "/opt/$dir"
done
stat -c 'PACKAGE_PARENT_AFTER %u %a' /opt /opt/saintvision
exec "$@"
