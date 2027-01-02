set -Eeuo pipefail
[[ $RUNNER_ENVIRONMENT = github-hosted && $GITHUB_ACTIONS = true && $GITHUB_REF = refs/heads/ci/codex/field-linkage ]]
sudo bash deploy/release/prepare-workspace-data.sh
P="$RUNNER_TEMP/py/bin/python"
export INV_CONFIG_VOLUME=trial-api INV_WORKER_CONFIG_VOLUME=trial-worker INV_POSTGRES_VOLUME=trial-db INV_MINIO_VOLUME=trial-store
export INV_WEB_AUTH_CONFIG=/root/unused SAINTVISION_DEV_CERT_DIR=/root INV_RUNTIME_DSN=unused INV_BUSINESS_DSN=unused
export INV_UPLOAD_CA_BUNDLE=/root/direct-ca.pem INV_UPLOAD_PROOF_DIR=/root/direct
export INV_RELEASE_SOURCE_SHA="$SOURCE"
INV_RECOVERY_EPOCH=$(cat /proc/sys/kernel/random/uuid)
INV_MINIO_IMAGE=$(python3 tools/ci_images.py --ref coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629)
POSTGRES_PASSWORD=$(openssl rand -hex 28)
MINIO_ROOT_USER=$(openssl rand -hex 10)
MINIO_ROOT_PASSWORD=$(openssl rand -hex 28)
export INV_RECOVERY_EPOCH INV_MINIO_IMAGE POSTGRES_PASSWORD MINIO_ROOT_USER MINIO_ROOT_PASSWORD
for vol in trial-db trial-store trial-api trial-worker trial-worker-observer; do docker volume create "$vol" >/dev/null; done
C=(docker compose --project-name trial -f docker-compose.prod.yml)
"${C[@]}" config --quiet
"${C[@]}" config --hash '*' >/dev/null
"${C[@]}" config --services | grep -Fx observer >/dev/null
"${C[@]}" config --format json | python3 -c 'import json,sys;assert "observer" in json.load(sys.stdin)["services"]'
for role in postgres minio; do "${C[@]}" config --images "$role" >/dev/null; done
"${C[@]}" up -d --no-build --pull never postgres minio
printf '%s\n' 'FROM python:3.12-slim' 'CMD ["python","-c","import time; time.sleep(900)"]' | docker build --network none --pull=false --label "org.opencontainers.image.revision=$SOURCE" -t trial-control-plane - >/dev/null
for target in worker observer; do docker tag trial-control-plane "trial-$target"; done
sudo install -d -m700 /root/c19-inputs
sudo install -m600 tests/direct/site_inputs.py /root/c19-inputs/
# The runner may use /opt mode 0777. Use a private mount namespace for this test only.
sudo install -d -m755 /root/check-opt
sudo cp -a /opt/saintvision /root/check-opt/
sudo --preserve-env=SOURCE,INV_MINIO_IMAGE,INV_RECOVERY_EPOCH unshare --mount --propagation private bash -ec '
  mount --bind /root/check-opt /opt
  "$1" -IB -c "import sys; assert sys.version_info >= (3,12)"
  exec "$1" -B tests/direct/test_candidate.py
' check "$P"
"${C[@]}" -f deploy/release/pc3-upload-client.compose.yml run --no-deps --pull never --rm -T control-plane python -B - <<'PY'
from pathlib import Path
assert Path('/run/upload-trust/ca.pem').is_file()
print('COMPOSE_OVERLAY_RUN_OK')
PY
# Only the service processes are synthetic. No application readiness claim.
echo 'services:
  worker:
    command: ["python","-c","import time; time.sleep(900)"]
  observer:
    command: ["python","-c","import time; time.sleep(900)"]' > "$RUNNER_TEMP/test.yml"
"${C[@]}" up -d --no-build --pull=never --no-deps control-plane
"${C[@]}" -f "$RUNNER_TEMP/test.yml" up -d --no-build --no-deps --pull never worker observer
"${C[@]}" ps control-plane worker observer >/dev/null
for n in control-plane worker observer; do test -n "$("${C[@]}" ps -q "$n")"; done
"${C[@]}" run --rm --no-deps -T --pull never observer python -B -c 'print("COMPOSE_OBSERVER_RUN_OK")'
for n in 1 2; do
  before=$(docker inspect -f '{{.Id}}' saintvision-control-plane)
  "${C[@]}" up -d --no-deps --no-build --pull never --force-recreate control-plane
  test "$before" != "$(docker inspect -f '{{.Id}}' saintvision-control-plane)"
done
"${C[@]}" stop control-plane
"${C[@]}" stop worker observer
for n in control-plane worker observer; do test "$(docker inspect -f '{{.State.Status}}' saintvision-$n)" = exited; done
"${C[@]}" start observer
test "$(docker inspect -f '{{.State.Running}}' saintvision-observer)" = true
"${C[@]}" stop control-plane worker observer
"${C[@]}" up -d --no-build --pull=never --no-deps --wait --wait-timeout 90 postgres minio
"${C[@]}" stop observer
"${C[@]}" stop control-plane worker observer postgres minio
echo COMPOSE_570_SYNTHETIC_SERVICES_OK
