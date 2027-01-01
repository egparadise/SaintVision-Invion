set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$GITHUB_ACTIONS" = true
test "$(id -u)" = 0
umask 077
export DEBIAN_FRONTEND=noninteractive
docker build -t local-restore - <<'DOCKER'
FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git age docker.io openssh-server python3-venv && useradd -m -s /bin/bash -G docker -p "*" restore && mkdir -p /run/sshd && ssh-keygen -A && python3 -m venv /opt/tools && /opt/tools/bin/pip install -q 'psycopg[binary]' cryptography
DOCKER
docker network create replay-private
docker run -d --name pc4 --privileged --network replay-private local-restore bash -ec '/usr/sbin/sshd; exec dockerd --storage-driver=vfs >/root/engine.log 2>&1'
for i in {1..60}; do
  if docker exec pc4 docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec pc4 docker info >/dev/null
useradd -m -s /bin/bash sender
cd /home/sender
runuser -u sender -- bash -ec 'umask 077; mkdir ~/.ssh; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519'
docker exec -iu restore pc4 bash -ec 'umask 077; mkdir ~/.ssh; cat >~/.ssh/authorized_keys' </home/sender/.ssh/id_ed25519.pub
address=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' pc4)
host=$(docker exec pc4 cat /etc/ssh/ssh_host_ed25519_key.pub)
printf 'Host pc4\n HostName %s\n User restore\n HostKeyAlias pc4\n' "$address" | runuser -u sender -- tee /home/sender/.ssh/config >/dev/null
printf 'pc4 %s\n' "$host" | runuser -u sender -- tee /home/sender/.ssh/known_hosts >/dev/null
runuser -u sender -- ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o UpdateHostKeys=no pc4 true || { echo pc4-login-refused >&3; exit 1; }
docker exec pc4 bash -ec 'umask 077; mkdir /root/custody; age-keygen -o /root/custody/identity'
cd - >/dev/null
git branch replay-source "$PRODUCT"
git clone --single-branch -b replay-source --depth 1 --no-local --no-checkout . /root/export-tree
tar -C /root/export-tree -cf - .git | docker exec -i -u restore -w /home/restore pc4 bash -ec 'mkdir product; cd product; tar xf -; git checkout --quiet replay-source'
