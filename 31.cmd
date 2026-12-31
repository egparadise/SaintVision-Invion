set -eu
gateway() { docker compose --env-file ./tls.env -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml "$@"; }
release() (
  set -a
  . "./$1.env"
  set +a
  bash deploy/release/pc3-services.sh "$2"
)
gateway config --quiet
gateway up -d
release current config
# 인증서와 쓰기 증거 및 정리 타이머를 검증한 뒤에만 적용
release current up
release current ps
