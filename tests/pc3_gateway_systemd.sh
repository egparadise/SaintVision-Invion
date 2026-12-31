#!/usr/bin/env bash
# Only the disposable hosted VM's inactive distribution service is used.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
trap 'echo "Gateway fixture failed at line $LINENO" >&2' ERR
tool="$PWD/tools/role_gateway_apply.py"
if systemctl is-active --quiet nginx.service; then
  echo "Existing active nginx refused" >&2
  exit 1
fi
if [[ ! -x /usr/sbin/nginx ]]; then
  sudo apt-get update -qq
  sudo apt-get install -y --no-install-recommends nginx
  sudo systemctl stop nginx.service
fi
# Ubuntu may already ship nginx, its vendor unit and the default configuration.
unit=$(systemctl show --property=FragmentPath --value nginx.service)
test -f "$unit"
# Enable the vendor unit before introducing the extra link. systemctl refuses to enable a link.
sudo systemctl enable nginx.service
test -L /etc/systemd/system/multi-user.target.wants/nginx.service
if [[ ! -e /etc/systemd/system/nginx.service ]]; then
  sudo ln -s "$(realpath "$unit")" /etc/systemd/system/nginx.service
fi
test -L /etc/systemd/system/nginx.service
sudo systemctl daemon-reload
live=$(realpath /etc/nginx/conf.d)
test -d "$live"
test ! -e "$live/cp-gateway.conf"
sudo mkdir -p /usr/share/nginx /opt/gateway-fixture
sudo ln -s "$live/portal-assets" /usr/share/nginx/portal-assets
cd /opt/gateway-fixture
# Use a private bridge on this runner with no external address.
lan=$(ip -j -4 addr show up | jq -er '[.[] | select(.ifname|startswith("br-")) | .addr_info[].local][0]')
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=cp.sv.lan \
  -addext subjectAltName=DNS:cp.sv.lan -keyout key.pem -out cp.crt 2>/dev/null
sudo tee "$live/cp-gateway.conf" >/dev/null <<EOF
server {
  listen $lan:443 ssl;
  server_name cp.sv.lan;
  ssl_certificate $PWD/cp.crt;
  ssl_certificate_key $PWD/key.pem;
  location = /healthz { return 200 "gateway"; }
}
EOF
sudo systemctl start nginx.service
systemctl is-enabled nginx.service
systemctl show --property=FragmentPath --value nginx.service
curl --noproxy '*' --resolve "cp.sv.lan:443:$lan" --cacert cp.crt --retry 10 --retry-all-errors \
  --retry-delay 1 -fsS https://cp.sv.lan/healthz | grep -Fx gateway
sudo env INV_GATEWAY_MANAGER=systemd:nginx.service INV_GATEWAY_IPV4="$lan" \
  python3 "$tool" inspect --live "$live"
sudo systemctl stop nginx.service
echo 'Linked nginx.service, linked web root and private IPv4-only listener verified. No host reboot.'
