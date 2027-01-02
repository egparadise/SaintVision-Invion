set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_REF" = refs/heads/ci/codex/short-snapshot
cd /
umask 077
useradd -m -s /bin/bash trialout
useradd -m -s /bin/bash -G docker trialrestore
a=$(getent passwd trialout | cut -d: -f6)
b=$(getent passwd trialrestore | cut -d: -f6)
install -d -m700 -o trialout -g trialout "$a/.ssh" "$a/outbox"
install -d -m700 -o trialrestore -g trialrestore "$b/.ssh" "$b/saintvision-share"
runuser -u trialout -- ssh-keygen -q -t ed25519 -N '' -f "$a/.ssh/transfer"
chmod 600 "$a/.ssh/transfer"
runuser -u trialout -- bash -ec '[[ $EUID != 0 && $(stat -c %u:%a "$1") = "$EUID:600" && $2 != *[[:space:]]* ]]' _ "$a/.ssh/transfer" "$a/.ssh/known_hosts"
{ printf 'restrict,from="127.0.0.1",command="internal-sftp" '; cat "$a/.ssh/transfer.pub"; } > "$b/.ssh/authorized_keys"
chown trialrestore:trialrestore "$b/.ssh/authorized_keys"
printf 'Host trial4\n  HostName 127.0.0.1\n  User trialrestore\n  HostKeyAlgorithms ssh-ed25519\n' > "$a/.ssh/config"
{ printf '127.0.0.1 '; cat /etc/ssh/ssh_host_ed25519_key.pub; } > "$a/.ssh/known_hosts"
chown trialout:trialout "$a/.ssh/config" "$a/.ssh/known_hosts"
d=/run/trial4
mkdir -m700 "$d"
echo '{"features":{"containerd-snapshotter":false}}' >"$d/daemon.json"
nohup dockerd --config-file "$d/daemon.json" --data-root /var/lib/trial4 --exec-root "$d/run" --pidfile "$d/daemon.pid" --host "unix://$d/docker.sock" --bridge=none --iptables=false --ip6tables=false --ip-masq=false --ip-forward=false --storage-driver=vfs >"$d/log" 2>&1 </dev/null &
for i in {1..90}; do
  if docker --host "unix://$d/docker.sock" info >/dev/null 2>&1; then break; fi
  sleep 1
done
test "$(docker --host "unix://$d/docker.sock" info -f '{{.DockerRootDir}}')" = /var/lib/trial4
