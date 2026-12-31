bash -euo pipefail -c '
  : "${OLD_LOGIN_ID:?OLD_LOGIN_ID 미설정}"
  test "${#OLD_LOGIN_ID}" -eq 64
  case "$OLD_LOGIN_ID" in (*[!0-9a-f]*) echo "OLD_LOGIN_ID 형식 오류" >&2; exit 1;; esac
  test "$(docker inspect -f "{{.Id}}" "$OLD_LOGIN_ID")" = "$OLD_LOGIN_ID"
  docker inspect -f "{{.Image}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}" "$OLD_LOGIN_ID"
'
# 해당 출력과 마운트를 승인 기록과 대조한 뒤 다음 블록을 실행한다.
