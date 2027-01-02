# Install the reviewed client in a disposable Ubuntu operator container.
set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$EUID" = 0
d=$PRIVATE/client
mkdir -p "$d/in"
docker run --rm -v "$CLIENT:/src:ro" -v "$d/in:/out" ubuntu:24.04 bash /src/tests/ubuntu_native.sh download
grep -q '^035f46ef7c74e717ee1136f6483640ddd7295b516086d5c1df9bf5f840044587 ' "$d/in/SHA256SUMS"
sed '/^\/v\/bin\/python -B tests\/db_native.py/,$d' "$CLIENT/tests/db_native.sh" | sed 's@^cd /src$@cd /root/candidate@' > "$d/setup"
cat >>"$d/setup" <<'CMD'
docker compose version >/dev/null
/v/bin/python -IB -c 'import psycopg,alembic'
CMD
plugin=$(docker info --format '{{range .ClientInfo.Plugins}}{{if eq .Name "compose"}}{{.Path}}{{end}}{{end}}')
test -x "$plugin"
docker run -d --network host --name field-shell --workdir /root/candidate \
 -v "$PWD:$PWD:ro" -v "$PRIVATE:$PRIVATE" -v "$DRIVER:$DRIVER:ro" \
 -v /root/c19-inputs:/root/c19-inputs:ro \
 -v /etc/saintvision:/etc/saintvision:ro -v /var/lib/saintvision:/var/lib/saintvision:ro \
 -v /var/run/docker.sock:/var/run/docker.sock -v "$(command -v docker):/usr/bin/docker:ro" \
 -v "$plugin:/usr/libexec/docker/cli-plugins/docker-compose:ro" \
 -v "$d/in:/in:ro" -v "$d/setup:/setup:ro" ubuntu:26.04 sleep 1800 >/dev/null
docker exec field-shell bash /setup
echo NATIVE_26_CLIENT_OK >&3
