set -Eeuo pipefail
trap 'echo pc4-line-$LINENO >&3' ERR
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_ACTIONS" = true
test "$(id -u)" = 0
umask 077
export DEBIAN_FRONTEND=noninteractive
docker build -t local-restore - <<'DOCKER'
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git age postgresql-client-16 docker.io openssh-server python3-venv && useradd -m -s /bin/bash -G docker -p "*" restore && mkdir -p /run/sshd && ssh-keygen -A && python3 -m venv /opt/tools && /opt/tools/bin/pip install -q 'psycopg[binary]' cryptography
DOCKER
docker network create replay-private
docker run -d --name pc4 --privileged --cgroupns=private --network replay-private local-restore bash -ec '
  test "$$" = 1
  test -f /sys/fs/cgroup/cgroup.controllers
  test "$(cat /proc/self/cgroup)" = "0::/"
  mkdir /sys/fs/cgroup/init
  echo 1 >/sys/fs/cgroup/init/cgroup.procs
  echo "+cpu +memory +pids" >/sys/fs/cgroup/cgroup.subtree_control
  /usr/sbin/sshd -E /root/ssh-events -o LogLevel=VERBOSE
  exec dockerd --storage-driver=vfs --exec-opt native.cgroupdriver=cgroupfs >/root/engine.log 2>&1'
for i in {1..60}; do
  if docker exec pc4 docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec pc4 docker info >/dev/null
echo pc4-inner-controllers-ready >&3
useradd -m -s /bin/bash sender
install -d -o sender -g sender -m 0700 /home/sender/.ssh
cd /home/sender
runuser -u sender -- /usr/bin/ssh-keygen -q -t ed25519 -N "" -f /home/sender/.ssh/id_ed25519
test "$(stat -c %U /home/sender/.ssh/id_ed25519)" = sender
runuser -u sender -- chmod 600 /home/sender/.ssh/id_ed25519
test "$(stat -c %a /home/sender/.ssh/id_ed25519)" = 600
docker exec -iu restore pc4 bash -ec 'umask 077; mkdir /home/restore/.ssh; cat >/home/restore/.ssh/authorized_keys' </home/sender/.ssh/id_ed25519.pub
address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' pc4)
host=$(docker exec pc4 cat /etc/ssh/ssh_host_ed25519_key.pub)
printf 'Host pc4\n HostName %s\n User restore\n IdentityFile /home/sender/.ssh/id_ed25519\n IdentitiesOnly yes\n HostKeyAlias pc4\n' "$address" | runuser -u sender -- tee /home/sender/.ssh/config >/dev/null
printf 'pc4 %s\n' "$host" | runuser -u sender -- tee /home/sender/.ssh/known_hosts >/dev/null
test "$(docker exec pc4 sha256sum /home/restore/.ssh/authorized_keys | cut -d ' ' -f1)" = "$(sha256sum /home/sender/.ssh/id_ed25519.pub | cut -d ' ' -f1)"
if ! runuser -u sender -- ssh -F /home/sender/.ssh/config -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no pc4 true 2>/root/transport; then
  docker exec pc4 cat /root/ssh-events >/root/host-events
  for n in transport host-events; do
    for m in "too open" "not accessible" "Authentication refused" "invalid format" "Load key" "banner exchange" "unprotected private key" "could not open" "Bad permissions" "Failed publickey" "User restore not allowed" "publickey" "Permission denied" "ssh_host" "id_ed25519" "authorized_keys" "Connection closed"; do
      if grep -qi "$m" "/root/$n"; then echo "pc4-$n-$m" >&3; fi
    done
  done
  for m in "Permission denied" "Host key verification failed" "Could not resolve" "Connection refused" "bad ownership" "locked" "expired" "not allowed" "Too open" "Accepted publickey" "Invalid user" "not accessible" "Bad owner" "No such file"; do
    if grep -qi "$m" /root/transport; then echo "pc4-login-$m" >&3; fi
  done
  exit 1
fi
docker exec pc4 bash -ec 'umask 077; mkdir /root/custody; age-keygen -o /root/custody/identity'
cd - >/dev/null
git branch replay-source "$PRODUCT"
git clone --single-branch -b replay-source --depth 1 --no-local --no-checkout . /root/export-tree
tar -C /root/export-tree -cf - .git | docker exec -i -u restore -w /home/restore pc4 bash -ec 'mkdir product; cd product; tar xf -; git checkout --quiet replay-source'

docker exec -u restore pc4 mkdir -m700 /home/restore/saintvision-share
python3 tools/ci_images.py postgres:16
docker save postgres:16 | docker exec -i pc4 docker load
# Before S0, hosted Ubuntu only. All state is local to this job.
set -Eeuo pipefail
[[ "${GITHUB_ACTIONS-}" = true && "${RUNNER_ENVIRONMENT-}" = github-hosted && $EUID = 0 && "${GITHUB_REF-}" = refs/heads/ci/codex/field-linkage ]] || exit 1
bridge=$(docker network inspect replay-private --format '{{(index .IPAM.Config 0).Gateway}}')
[[ -n "$bridge" ]]
install -d -m 0755 /run/sshd
ssh-keygen -A
/usr/sbin/sshd -o "ListenAddress=$bridge" -p 2243 -o PidFile=/run/lab-sshd.pid -o AllowUsers=sender -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o PermitRootLogin=no
test ! -e /home/sender/.ssh/authorized_keys
install -o sender -g sender -m 600 /home/sender/.ssh/id_ed25519.pub /home/sender/.ssh/authorized_keys
# Disposable PC2, no host system bus, system paths, or published ports.
set -Eeuo pipefail
[[ "${GITHUB_ACTIONS-}" = true && "${RUNNER_ENVIRONMENT-}" = github-hosted && $EUID = 0 && "${GITHUB_REF-}" = refs/heads/ci/codex/field-linkage ]] || exit 1
docker build -t local-issuer - <<'DOCKER'
FROM local-restore
ENV container=docker
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq systemd systemd-sysv dbus libpam-systemd procps iproute2 cron sudo && systemctl enable ssh.service cron.service && systemctl disable ssh.socket
RUN ssh-keygen -q -t ed25519 -N "" -f /etc/ssh/issuer-host && printf '%s\n' 'HostKey /etc/ssh/issuer-host' 'PasswordAuthentication no' 'PermitRootLogin no' >/etc/ssh/sshd_config.d/09-issuer.conf
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
DOCKER
docker run -d --name pc2 --hostname pc2 --privileged --cgroupns=private --network replay-private --tmpfs /run --tmpfs /tmp local-issuer
for i in {1..50}; do
  if docker exec pc2 systemctl is-active --quiet ssh.service && docker exec pc2 loginctl list-sessions --no-legend >/dev/null; then break; fi
  sleep 1
done
docker exec pc2 systemctl is-active --quiet ssh.service
docker exec pc2 loginctl list-sessions --no-legend >/dev/null
docker exec pc2 systemctl is-active --quiet cron.service
docker exec -i -u restore pc2 bash -ec 'umask 077; mkdir /home/restore/.ssh; cat >/home/restore/.ssh/authorized_keys' </home/sender/.ssh/id_ed25519.pub
docker exec pc2 install -d -m 0700 /root/sv-access
docker cp "$DRIVER/sv-keytime.sh" pc2:/root/sv-access/sv-keytime.sh
echo pc4-pc2-system-bus-ready >&3

for node in pc1; do
  docker run -d --name "$node" --hostname "$node" --network replay-private local-restore bash -ec '
    ssh-keygen -q -t ed25519 -N "" -f /run/lab-host
    exec /usr/sbin/sshd -D -h /run/lab-host -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o PermitRootLogin=no'
  docker exec -i -u restore "$node" bash -ec 'umask 077; mkdir /home/restore/.ssh; cat >/home/restore/.ssh/authorized_keys' </home/sender/.ssh/id_ed25519.pub
done
for node in pc1 pc2 pc3; do
  port=22
  if [[ "$node" = pc3 ]]; then
    address="$bridge"
    port=2243
    account=sender
    host=$(cat /etc/ssh/ssh_host_ed25519_key.pub)
  else
    address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$node")
    account=restore
    case "$node" in
      pc2) host=$(docker exec pc2 cat /etc/ssh/issuer-host.pub);;
      *) host=$(docker exec "$node" cat /run/lab-host.pub);;
    esac
  fi
  printf 'Host %s\n HostName %s\n Port %s\n User %s\n IdentityFile /home/sender/.ssh/id_ed25519\n IdentitiesOnly yes\n HostKeyAlias %s\n' "$node" "$address" "$port" "$account" "$node" >>/home/sender/.ssh/config
  printf '%s %s\n' "$node" "$host" >>/home/sender/.ssh/known_hosts
done
test "$(awk '{print $3}' /home/sender/.ssh/known_hosts | sort -u | wc -l)" = 4
for node in pc1 pc2 pc3 pc4; do
  runuser -u sender -- ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no "$node" 'test "$(id -u)" != 0 && test "$(id -u root)" = 0 && test -O "$HOME"'
done
echo pc4-four-isolated-ssh-ok >&3
