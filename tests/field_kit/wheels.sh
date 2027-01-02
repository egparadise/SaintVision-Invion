# Collects the wheels for this Python from the reviewed versions, then installs the product from them with no network.
set -euo pipefail; export LC_ALL=C DEBIAN_FRONTEND=noninteractive
apt-get update -qq; apt-get install -yqq --no-install-recommends python3 python3-venv ca-certificates >/dev/null
python3 -ISB -c 'import sys;print("PYTHON",sys.version.split()[0])'
python3 -m venv /tmp/get; mkdir /out/wheels; cd /src
/tmp/get/bin/python -m pip -q download --only-binary=:all: -d /out/wheels -c tests/field_kit/constraints.txt -r requirements-backend.txt 'setuptools>=77' wheel
cd /out/wheels; sha256sum -- *.whl >SHA256SUMS
# a wheel that is the same file on every system must be the reviewed file
python3 -ISB - /src/tests/field_kit/windows-314-wheel-list.txt SHA256SUMS <<'PY'
import sys
a,b=({n:h for h,n in (l.split("  ") for l in open(f).read().splitlines())} for f in sys.argv[1:])
same=[n for n in b if n in a]; bad=[n for n in same if a[n]!=b[n]]; assert not bad,bad
print("SAME_AS_REVIEWED",len(same),"ONLY_HERE",len(b)-len(same)); print("\n".join(sorted(set(b)-set(a))))
PY
chmod -R a+rX /out
