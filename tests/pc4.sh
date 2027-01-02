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
