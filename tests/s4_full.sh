#!/bin/bash
set -euo pipefail
[[ $RUNNER_ENVIRONMENT = github-hosted && $GITHUB_ACTIONS = true && $EUID = 0 ]]
umask 077
export PRODUCT=931deccec9daa42f78f0bfc7224127d14bf183c7 PRIOR=72af3e4257462a98f6af2e7c55ddae05adbcefed
export INV_PYTHON_NODE_IMAGE="sha256:$(printf '%064d' 1)"
export DRIVER=$PWD/tests
export GITHUB_WORKSPACE=/root/s4-repo
umask 022
chown -R root:root "$PWD"
bash tests/pc4.sh 3>&1 >/root/pc4-setup.log 2>&1 || { echo pc4-preparation-failed; exit 1; }
git worktree add --detach "$GITHUB_WORKSPACE" "$PRODUCT"
git worktree add --detach /root/old74 b9252b79
git worktree add --detach /root/restore "$PRODUCT"
umask 077
cd "$GITHUB_WORKSPACE"
mkdir -p apps/web/dist
export PYTHONPATH="$PYTHONPATH:$DRIVER"
export HOME=/root
python - <<'PY'
from pathlib import Path
s=Path('tests/release_journey.sh').read_text().replace('private=$(mktemp -d)','private=$(mktemp -d /root/s4.XXXXXX)')
s=s.replace('python -u tests/release_journey.py "$@"','python -u "$DRIVER/s4_full.py"')
s=s.replace('set -euo pipefail','set -Eeuo pipefail\ntrap \'echo "0.0 setup-line $LINENO" >&3\' ERR')
s=s.replace('UPDATE inv.tenant_controls SET kill_switch=true','UPDATE inv.tenant_controls SET kill_switch=false')
s=s.replace('export SAINTVISION_DEV_CERT_DIR=', '''if [[ $INV_MINIO_IMAGE == docker.io/* ]]; then
  digests=$(docker image inspect --format '{{json .RepoDigests}}' "$INV_MINIO_IMAGE")
  if ! jq -e --arg pin "$INV_MINIO_IMAGE" 'index($pin)!=null' <<< "$digests" >/dev/null; then
    INV_MINIO_IMAGE=${INV_MINIO_IMAGE#docker.io/}
    jq -e --arg pin "$INV_MINIO_IMAGE" 'index($pin)!=null' <<< "$digests" >/dev/null
  fi
fi
export SAINTVISION_DEV_CERT_DIR=''')
Path('/root/launch').write_text(s)
PY
bash /root/launch full 3>&1 >/root/local-output 2>&1
