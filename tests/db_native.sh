set -euo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get -qq -y install --no-install-recommends ca-certificates python3-venv age git libreadline8t64 libssl3t64 liblz4-1 libzstd1 zlib1g >/dev/null
cd /in
sha256sum -c SHA256SUMS
apt-get -s --no-remove --no-install-recommends install ./postgresql-client-16_*_amd64.deb | tee /tmp/plan
if grep -Eq '^Remv |^Inst [^ ]+ \[' /tmp/plan; then exit 1; fi
apt-get -y --no-remove --no-upgrade --no-install-recommends install ./postgresql-client-16_*_amd64.deb >/dev/null
for tool in /usr/lib/postgresql/16/bin/pg_dump /usr/bin/{psql,pg_dump,pg_dumpall,pg_restore,pg_isready}; do
  "$tool" --version | grep ' 16\.'
  runuser -u nobody -- "$tool" --version | grep ' 16\.'
done
cd /src
python3 -Im venv /v
/v/bin/pip install -q -r requirements-backend.txt
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/src/tools:/src/src:/src/deploy/lan:/src/services/control-plane/src
/v/bin/python -B tests/db_native.py
