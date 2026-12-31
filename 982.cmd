bash -euo pipefail -c '
  : "${OLD_LOGIN_ID:?OLD_LOGIN_ID 미설정}"
  # 중지 직전 앞 블록의 64자리 전체 ID 대조를 다시 수행한다(짧은 ID·불일치·미확인 상태 중지 차단).
  test "${#OLD_LOGIN_ID}" -eq 64
  case "$OLD_LOGIN_ID" in (*[!0-9a-f]*) echo "OLD_LOGIN_ID 형식 오류" >&2; exit 1;; esac
  test "$(docker inspect -f "{{.Id}}" "$OLD_LOGIN_ID")" = "$OLD_LOGIN_ID"
  # 수동 승인 경계: EXPECTED_OLD_LOGIN_IMAGE가 비어 있으면 이미지 자동 대조는 생략되므로 앞 블록 출력의 수동 대조 완료 뒤에만 실행한다.
  if [ -n "${EXPECTED_OLD_LOGIN_IMAGE:-}" ]; then
    test "$(docker inspect -f "{{.Image}}" "$OLD_LOGIN_ID")" = "$EXPECTED_OLD_LOGIN_IMAGE"
  fi
  docker update --restart=no "$OLD_LOGIN_ID"
  docker stop "$OLD_LOGIN_ID"
  test "$(docker inspect -f "{{.State.Status}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}" "$OLD_LOGIN_ID")" = "exited 0 no"
  echo PC2_OLD_LOGIN_STOPPED
'
