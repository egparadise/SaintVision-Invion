set -euo pipefail
p=/v/bin/python
"$p" -Im pip install -q --no-index --find-links /wheels --only-binary=:all: -r requirements-backend.txt
"$p" -Im pip install -q --no-index --find-links /wheels --no-deps services/control-plane
"$p" -Im pip check
"$p" -IB -c 'import inv,cryptography,psycopg,sqlalchemy,alembic; print(cryptography.__version__)'
"$p" -B tools/founding_prepare.py --help >/dev/null
"$p" -B tools/founding_execution.py --help >/dev/null
export PYTHONPATH="/lab/tools:/lab/deploy/lan:/lab/src:/lab/services/control-plane/src"
export PYTHONDONTWRITEBYTECODE=1 DISPOSABLE_ISSUANCE_RUNNER=1
"$p" -B -m pytest --noconftest -q --tb=line tests/test_single_founding_issuance.py tests/test_founding_issuance.py tests/test_offline_issuance_commands.py tests/test_offline_renewal.py tests/test_node_founding_backup.py tests/test_node_founding_approval.py tests/test_node_founding_enroll.py
if test "$(python3 -c 'import sys;print(sys.version_info.minor)')" = 14; then
  export PYTHONPATH="$PYTHONPATH:/usr/lib/python3/dist-packages:/v/lib/python3.14/site-packages"
  /usr/bin/python3 -B -c 'import cryptography;print(cryptography.__version__);assert cryptography.__version__=="46.0.5"'
  time /usr/bin/python3 -B -m pytest --noconftest -q --tb=no tests/test_single_founding_issuance.py tests/test_founding_issuance.py tests/test_offline_issuance_commands.py tests/test_offline_renewal.py
fi
