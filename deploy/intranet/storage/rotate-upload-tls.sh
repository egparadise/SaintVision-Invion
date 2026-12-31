#!/usr/bin/env bash
set -euo pipefail

# Guarded upload-tls certificate rotation (replaces deploy/intranet/storage/upload-tls.md L50-74).
# Always run as a standalone file after SHA-256 check:
#   printf '%s  %s\n' '<SHA256>' rotate-upload-tls.sh | sha256sum -c - && bash rotate-upload-tls.sh
# Required env: NEXT, OLD
# Optional env: TLS_ENV_FILE (default /etc/saintvision/upload/tls.env),
#               GATEWAY_COMPOSE (default deploy/intranet/storage/upload-tls.compose.yml)

: "${NEXT:?NEXT 미설정}"
: "${OLD:?OLD 미설정}"
TLS_ENV_FILE="${TLS_ENV_FILE:-/etc/saintvision/upload/tls.env}"
GATEWAY_COMPOSE="${GATEWAY_COMPOSE:-deploy/intranet/storage/upload-tls.compose.yml}"

test -f "$TLS_ENV_FILE"
set -a
. "$TLS_ENV_FILE"
set +a
: "${INV_UPLOAD_TLS_DIR:?INV_UPLOAD_TLS_DIR 미설정}"
: "${INV_UPLOAD_CA:?INV_UPLOAD_CA 미설정}"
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

# 1) 사전 확인: 만료 여유 및 호스트명 일치 (하나라도 실패하면 덮어쓰기 전에 즉시 중단)
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkend 1209600
openssl x509 -in "$NEXT/fullchain.pem" -noout -checkhost storage.sv.internal | grep -Fq " does match certificate"

# 2) 기존 인증서 백업 및 원본과 cmp 대조 (일치 확인 전 교체 금지)
cp -p "$cert/fullchain.pem" "$cert/key.pem" "$OLD/"
cmp -s "$cert/fullchain.pem" "$OLD/fullchain.pem"
cmp -s "$cert/key.pem" "$OLD/key.pem"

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
  curl --noproxy '*' --resolve storage.sv.internal:9444:127.0.0.1 --cacert "$INV_UPLOAD_CA" \
    --fail --silent --show-error https://storage.sv.internal:9444/minio/health/live >/dev/null &&
  openssl s_client -connect 127.0.0.1:9444 -servername storage.sv.internal </dev/null 2>/dev/null \
    | openssl x509 -noout -fingerprint -sha256 \
    | grep -Fx "$(openssl x509 -in "$1/fullchain.pem" -noout -fingerprint -sha256)" >/dev/null
}

if ! (rotate "$NEXT" && sleep 2 && probe "$NEXT"); then
  rotate "$OLD"
  sleep 2
  probe "$OLD"
  exit 1
fi
echo "UPLOAD_TLS_ROTATE_OK"
