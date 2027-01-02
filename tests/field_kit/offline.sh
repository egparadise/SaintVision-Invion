# No network in this container: the wheels alone must be enough, in the way NB-194 installs them.
set -euo pipefail; export LC_ALL=C
cd /w; sha256sum -- *.whl | cmp - SHA256SUMS
python3 -IB -m venv /tmp/v; P=/tmp/v/bin/python; cp -R /src/services/control-plane /tmp/control-plane
"$P" -I -m pip --isolated -q install --no-index --find-links /w --only-binary=:all: -r /src/requirements-backend.txt
"$P" -I -m pip --isolated -q install --no-index --find-links /w --no-deps /tmp/control-plane
"$P" -I -m pip check; "$P" -IB -c 'import inv,cryptography,psycopg,sqlalchemy,alembic,sys;print("OFFLINE_OK",sys.version.split()[0],cryptography.__version__)'
"$P" -B /src/tools/founding_prepare.py --help >/dev/null; "$P" -B /src/tools/founding_execution.py --help >/dev/null
echo "WHEELS_READY $(ls /w/*.whl | wc -l) $(sha256sum </w/SHA256SUMS)"
