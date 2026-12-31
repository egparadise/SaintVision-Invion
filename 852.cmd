set -eu
docker update --restart=no "$OLD_LOGIN_ID"
docker stop "$OLD_LOGIN_ID"
test "$(docker inspect -f '{{.State.Status}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}' "$OLD_LOGIN_ID")" = 'exited 0 no'
echo PC2_OLD_LOGIN_STOPPED
