set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 perl libldap2 libgssapi-krb5-2 libreadline8t64 libssl3t64 liblz4-1 libzstd1 zlib1g >/dev/null
cd /in
sha256sum -c SHA256SUMS
cp ./*.deb /root/client.deb
pin=$(awk '{print $1}' SHA256SUMS)
trial() { python3 -ISB /src/tests/check_field_additions.py pc3pg "$1" /root/client.deb "$pin"; }
trial preview | tee /tmp/preview
trial "$(awk '/^CHECK_ADDITIONS/{print $3}' /tmp/preview)"
bash /src/tests/version_gate.sh
runuser -u nobody -- bash /src/tests/version_gate.sh
apt-get -y --no-remove --no-install-recommends install postgresql-client-18 >/dev/null
if trial preview > /tmp/stop 2>&1; then exit 1; fi
grep 'STOP: other PG client' /tmp/stop
