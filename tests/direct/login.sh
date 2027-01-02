set -Eeuo pipefail
[[ $RUNNER_ENVIRONMENT = github-hosted && $GITHUB_ACTIONS = true && $GITHUB_REF = refs/heads/ci/codex/field-linkage ]]
work=$(mktemp -d)
cd tests/direct
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=trial -keyout "$work/root.key" -out "$work/ca.pem" 2>/dev/null
openssl req -new -newkey rsa:2048 -nodes -subj /CN=login.test -keyout "$work/tls.key" -out "$work/req" 2>/dev/null
echo 'subjectAltName=DNS:login.test' > "$work/ext"
openssl x509 -req -in "$work/req" -CA "$work/ca.pem" -CAkey "$work/root.key" -CAcreateserial -days 1 -extfile "$work/ext" -out "$work/tls.pem"
echo '127.0.0.1 login.test' | sudo tee -a /etc/hosts >/dev/null
mkdir "$work/server"
mv "$work/tls.key" "$work/tls.pem" "$work/server/"
cid=$(docker run -d --log-driver none -p 127.0.0.1:443:8443 -v "$work/server:/fixture:ro" python:3.12-slim python -c 'import http.server as h,ssl
s=h.HTTPServer(("",8443),h.BaseHTTPRequestHandler)
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/fixture/tls.pem","/fixture/tls.key")
s.socket=ctx.wrap_socket(s.socket,server_side=True)
s.serve_forever()')
sudo install -d -m700 /root/direct
sudo install -m600 "$work/ca.pem" /root/direct-ca.pem
sudo install -m600 s0_portal.py s0_login.py s2_loopback.py /root/direct/
for i in {1..20}; do docker exec "$cid" python -c 'import socket;socket.create_connection(("127.0.0.1",8443),1)' 2>/dev/null && break; sleep 1; done
sudo python3 -B test_login.py "$cid" "$work/server/tls.pem"
