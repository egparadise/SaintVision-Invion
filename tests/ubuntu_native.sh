set -euo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
apt-get -qq update
case "$1" in
  download)
    cd /out
    apt-get download postgresql-client-16
    deb=$(find . -name 'postgresql-client-16_*_amd64.deb')
    version=$(dpkg-deb -f "$deb" Version)
    sha=$(apt-cache show "postgresql-client-16=$version" | awk '/^SHA256:/ {print $2;exit}')
    echo "$sha  $deb" | tee SHA256SUMS | sha256sum -c -
    echo "client release $version"
    ;;
  venv)
    apt-get install -qq --no-install-recommends -y python3 >/dev/null
    apt-get -s --no-install-recommends --no-remove install python3-pip-whl | tee /tmp/sim
    ! grep -Eq '^Remv |^Inst [^ ]+ \[' /tmp/sim || exit 1
    apt-get install -qq --no-install-recommends --no-remove --no-upgrade -y python3-pip-whl >/dev/null
    python3 -I -m venv --without-pip /tmp/check
    set -- /usr/share/python-wheels/pip-*.whl
    test "$#" = 1
    /tmp/check/bin/python -I -B -c 'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("pip",run_name="__main__")' "$1" --isolated install --no-index --no-deps "$1"
    /tmp/check/bin/python -Im pip check
    /tmp/check/bin/python -Im pip --version
    ;;
  pg)
    apt-get -qq -y install --no-install-recommends libreadline8t64 libssl3t64 liblz4-1 libzstd1 zlib1g perl >/dev/null
    cd /in
    sha256sum -c SHA256SUMS
    apt-cache policy postgresql-client-16 postgresql-client-18 libpq5 postgresql-client-common
    apt-get -s --no-install-recommends --no-remove install ./postgresql-client-16_*_amd64.deb | tee /tmp/sim
    ! grep -Eq '^Remv |^Inst [^ ]+ \[' /tmp/sim || exit 1
    apt-get -y --no-upgrade --no-remove --no-install-recommends install ./postgresql-client-16_*_amd64.deb >/dev/null
    for p in /usr/lib/postgresql/16/bin/pg_dump /usr/bin/{psql,pg_dump,pg_dumpall,pg_restore,pg_isready}; do
      "$p" --version | grep ' 16\.'
      runuser -u nobody -- "$p" --version | grep ' 16\.'
    done
    echo "16 native versions passed"
    apt-get -y --no-upgrade --no-remove --no-install-recommends install postgresql-client-18 >/dev/null
    for p in /usr/lib/postgresql/16/bin/pg_dump /usr/bin/{psql,pg_dump,pg_dumpall,pg_restore,pg_isready}; do
      echo "$p" "$("$p" --version)"
    done
    ;;
esac
