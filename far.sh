set -eu
apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -yqq docker.io python3-venv >/dev/null 2>&1
for i in $(seq 20); do docker info >/dev/null 2>&1 && break; sleep 1; done
rm -rf /root/t; mkdir /root/t; cp -r . /root/t/; cd /root/t; chmod -R go-w .
docker build -q -f Dockerfile.round --build-arg BASE=ubuntu:24.04 -t trial . &
python3 -m venv /opt/saintvision/venv; /opt/saintvision/venv/bin/pip -q install cryptography==46.0.3
PYTHONPATH=product/tools:product/deploy/lan:product/services/control-plane/src:product/services/control-plane /opt/saintvision/venv/bin/python -B round_fixture.py /root/fx
wait %1
docker network create --subnet 172.30.0.0/24 -o com.docker.network.bridge.gateway_mode_ipv4=nat-unprotected trial >/dev/null
for s in node1 node2 node3; do docker run -d --name $s --network trial trial >/dev/null; done
docker run -d --name node4 --network trial --tmpfs /small:size=256m,mode=1777 trial >/dev/null
echo HOSTS UP
