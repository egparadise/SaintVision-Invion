# 2단계: 1단계가 종료 0이고 이전 주소의 기존 파일·저장점 읽기 성공 + 의존성 0건 + 타이머 중지가 확인된 뒤에만 별도 실행
bash -euo pipefail -c '
  TLS_ENV_FILE="${TLS_ENV_FILE:-./tls.env}"
  test -f "$TLS_ENV_FILE"
  if systemctl is-active --quiet sv-upload-maintain.timer; then echo "sv-upload-maintain.timer still active" >&2; exit 2; fi
  if systemctl is-active --quiet sv-upload-writer.timer; then echo "sv-upload-writer.timer still active" >&2; exit 2; fi
  docker compose --env-file "$TLS_ENV_FILE" -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml stop upload-tls
'
