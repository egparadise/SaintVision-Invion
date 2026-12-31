#!/usr/bin/env bash
# Disposable hosted VM only. Never install or modify a gateway on a deployment host.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$RUNNER_OS" == Linux ]]
for path in /etc/nginx /usr/share/nginx /etc/systemd/system/nginx.service /opt/gateway-fixture; do
  [[ ! -e "$path" && ! -L "$path" ]]
done
[[ "$(systemctl show -p LoadState --value nginx.service)" == not-found ]]
tool="$PWD/tools/role_gateway_apply.py"
cd "$RUNNER_TEMP"
sudo apt-get update -qq
apt-get download nginx
sudo mkdir /opt/gateway-fixture
sudo dpkg-deb -x nginx_*.deb /opt/gateway-fixture
cd /opt/gateway-fixture
sudo mkdir -p live /etc/nginx /usr/share/nginx /var/log/nginx /var/lib/nginx
sudo ln -s "$PWD/live" /etc/nginx/conf.d
sudo ln -s "$PWD/live/portal-assets" /usr/share/nginx/portal-assets
sudo ln -s "$PWD/nginx.conf" /etc/nginx/nginx.conf
sudo tee nginx.conf >/dev/null <<'EOF'
events {}
http {
    include /etc/nginx/conf.d/*.conf;
}
EOF
# An isolated local bridge address, not INADDR_ANY or loopback.
lan=$(ip -j -4 addr show docker0 | jq -er '.[0].addr_info[0].local')
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=cp.sv.lan \
  -addext subjectAltName=DNS:cp.sv.lan -keyout key.pem -out cp.crt 2>/dev/null
sudo tee live/cp-gateway.conf >/dev/null <<EOF
server {
  listen $lan:443 ssl;
  server_name cp.sv.lan;
  ssl_certificate $PWD/cp.crt;
  ssl_certificate_key $PWD/key.pem;
  location = /healthz { return 200 "gateway"; }
}
EOF
sudo tee nginx.service >/dev/null <<EOF
[Unit]
Description=Disposable gateway path test
[Service]
ExecStart=$PWD/usr/sbin/nginx -g "daemon off;"
[Install]
WantedBy=multi-user.target
EOF
sudo systemctl enable --now "$PWD/nginx.service"
test -L /etc/systemd/system/nginx.service
curl --noproxy '*' --resolve "cp.sv.lan:443:$lan" --cacert cp.crt --retry 10 --retry-all-errors \
  --retry-delay 1 -fsS https://cp.sv.lan/healthz | grep -Fx gateway
sudo env INV_GATEWAY_MANAGER=systemd:nginx.service INV_GATEWAY_IPV4="$lan" \
  python3 "$tool" inspect --live "$PWD/live"
sudo systemctl disable --now nginx.service
echo 'Linked nginx.service, linked config and private IPv4-only listener verified. No host reboot.'
