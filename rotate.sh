# 실행 전 export NEXT=<새인증서폴더> OLD=<기존백업새폴더> (필요 시 TLS_ENV_FILE, GATEWAY_COMPOSE 지정)
bash -s <<'EOF'
set -euo pipefail
: "${NEXT:?NEXT 미설정}" "${OLD:?OLD 미설정}"
TLS_ENV_FILE="${TLS_ENV_FILE:-./tls.env}"
GATEWAY_COMPOSE="${GATEWAY_COMPOSE:-deploy/intranet/storage/upload-tls.compose.yml}"

set -a
. "$TLS_ENV_FILE"
set +a
: "${INV_UPLOAD_TLS_DIR:?}" "${INV_UPLOAD_CA:?}"
cert="$INV_UPLOAD_TLS_DIR"

test -d "$cert"
test -f "$cert/fullchain.pem"
test -f "$cert/key.pem"
test -d "$NEXT"
test -f "$NEXT/fullchain.pem"
test -f "$NEXT/key.pem"
test -d "$OLD"
test ! -e "$OLD/fullchain.pem"
test ! -e "$OLD/key.pem"

# 1) 사전 확인: 하나라도 실패하면 덮어쓰기 전에 즉시 중단
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkend 1209600
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkhost fixture.invalid | grep -Fq " does match certificate"

# 2) 기존 인증서 백업 (실패 시 중단)
cp -p "$cert/fullchain.pem" "$cert/key.pem" "$OLD/"

gateway() {
  docker compose --env-file "$TLS_ENV_FILE" -p sv-upload-tls -f "$GATEWAY_COMPOSE" "$@"
}
rotate() {
  install -m 0600 "$1/key.pem" "$cert/key.pem" &&
  install -m 0644 "$1/fullchain.pem" "$cert/fullchain.pem" &&
  gateway exec -T upload-tls nginx -t &&
  gateway exec -T upload-tls nginx -s reload
}
probe() {
  curl --noproxy '*' --resolve fixture.invalid:9444:127.0.0.1 --cacert "$INV_UPLOAD_CA" \
    --fail --silent --show-error https://fixture.invalid:9444/minio/health/live >/dev/null &&
  openssl s_client -connect 127.0.0.1:9444 -servername fixture.invalid </dev/null 2>/dev/null \
    | openssl x509 -noout -fingerprint -sha256 \
    | grep -Fx "$(openssl x509 -in "$1/fullchain.pem" -noout -fingerprint -sha256)" >/dev/null
}

if ! (rotate "$NEXT" && sleep 2 && probe "$NEXT"); then
  rotate "$OLD" && sleep 2 && probe "$OLD"
  exit 1
fi
echo "UPLOAD_TLS_ROTATE_OK"
EOF
