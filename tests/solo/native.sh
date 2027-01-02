set -euo pipefail
test "$RUNNER_ENVIRONMENT" = github-hosted
d=$(mktemp -d)
mkdir "$d/in" "$PWD/out"
docker run --rm -v "$PWD/client:/src:ro" -v "$d/in:/out" ubuntu:24.04 bash /src/tests/ubuntu_native.sh download
cat "$d/in/SHA256SUMS"
umask 077
openssl rand -hex 32 > "$d/in/secret"
for port in 35161 35162 35163 35164 35165 35166 35167; do
  image=postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93
  if [[ $port = 35161 || $port = 35165 ]]; then image="postgres@$(cat client/tests/public_pg_pin)"; fi
  docker run -d --name "ref$port" -p "127.0.0.1:$port:5432" --mount "type=bind,src=$d/in/secret,dst=/run/secret,readonly" -e POSTGRES_DB=saintvision -e POSTGRES_PASSWORD_FILE=/run/secret "$image" >/dev/null
  docker inspect -f '{{.Image}}' "ref$port"
done
sed '/^\/v\/bin\/python -B tests\/db_native.py/,$d' client/tests/db_native.sh > "$d/install"
cat >>"$d/install" <<'CMD'
export PATH=/usr/lib/postgresql/16/bin:$PATH
export PYTHONPATH=/src:/src/deploy/lan:$PYTHONPATH
git config --global --add safe.directory /src
/v/bin/pip install -q pytest pexpect
/v/bin/python -B /driver/native.py 3>&1
CMD
docker run --rm --network host -e RUNNER_ENVIRONMENT -v "$PWD/product:/src:ro" -v "$PWD/former:/legacy:ro" -v "$PWD/tests/solo:/driver:ro" -v "$d/in:/in:ro" -v "$d/install:/install:ro" -v "$PWD/out:/out" ubuntu:26.04 bash /install
sudo chown "$(id -u):$(id -g)" out/ref.json
sha256sum out/ref.json
