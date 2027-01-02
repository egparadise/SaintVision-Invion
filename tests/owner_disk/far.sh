# Root inside the disposable WSL machine. $1 = the checkout as WSL sees it
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq; apt-get install -yqq docker.io python3-venv git postgresql >/dev/null 2>&1
rm -rf /root/t /root/h; cp -r "$1" /root/t; cp -r /root/t/tests/owner_disk /root/h; chmod -R go-w /root/t /root/h
cd /root/h; mkdir -p product/deploy product/services/control-plane; cp -r ../t/tools product/tools; cp -r ../t/deploy/lan product/deploy/lan; cp -r ../t/services/control-plane/src product/services/control-plane/src
for i in $(seq 20); do docker info >/dev/null 2>&1 && break; sleep 1; done
docker build -q --build-arg BASE=ubuntu:26.04 -t host26 . & A=$!
docker build -q --build-arg BASE=ubuntu:24.04 -t host24 . & B=$!
python3 -m venv /opt/v; /opt/v/bin/pip -q install pexpect cryptography -r /root/t/requirements-backend.txt
systemctl start postgresql
sudo -u postgres createuser --superuser root; sudo -u postgres createdb -O root rehearsal
( cd /root/t; INV_MIGRATION_DSN=postgresql+psycopg:///rehearsal /opt/v/bin/python -m alembic upgrade head >/root/alembic.log 2>&1 || { tail -20 /root/alembic.log; exit 1; } )
wait $A; wait $B
docker network create --subnet 172.30.0.0/24 -o com.docker.network.bridge.gateway_mode_ipv4=nat-unprotected trial >/dev/null
echo HOSTS READY
