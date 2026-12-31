set -eu
test "${#OLD_LOGIN_ID}" -eq 64
test "$(docker inspect -f '{{.Id}}' "$OLD_LOGIN_ID")" = "$OLD_LOGIN_ID"
docker inspect -f '{{.Image}} {{.State.Status}} {{.HostConfig.RestartPolicy.Name}}' "$OLD_LOGIN_ID"
# 해당 출력과 마운트를 승인 기록과 대조한 뒤 다음 블록을 실행한다.
