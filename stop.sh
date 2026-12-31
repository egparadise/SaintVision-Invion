# 2단계: 1단계 종료 0 + 이전 주소 기존 파일 읽기 성공 + 관문 의존성 0건 확인 뒤에만 별도 실행
# systemctl 조회 자체가 성공하고 4개 유닛(타이머 2 + 서비스 2) ActiveState가 모두 정확히 inactive일 때만 통과한다.
bash -euo pipefail -c '
  TLS_ENV_FILE="${TLS_ENV_FILE:-./tls.env}"
  test -f "$TLS_ENV_FILE"
  for unit in sv-upload-maintain.timer sv-upload-writer.timer sv-upload-maintain.service sv-upload-writer.service; do
    state="$(systemctl show --property=ActiveState --value "$unit")"
    test "$state" = inactive || { echo "$unit: $state" >&2; exit 2; }
  done
  docker compose --env-file "$TLS_ENV_FILE" -p sv-upload-tls -f deploy/intranet/storage/upload-tls.compose.yml stop upload-tls
'
