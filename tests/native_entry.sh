set -euo pipefail
export REPO=/opt/saintvision/repo PYTHON_BIN=/opt/saintvision/venv/bin/python PYTHONDONTWRITEBYTECODE=1
unset PYTHONPATH
cp -R repo/services/control-plane /tmp/
"$PYTHON_BIN" -I -m pip --isolated install --no-index --find-links /wheels --only-binary=:all: -r repo/requirements-backend.txt >/dev/null
"$PYTHON_BIN" -I -m pip --isolated install --no-index --find-links /wheels --no-deps /tmp/control-plane >/dev/null
"$PYTHON_BIN" -I -m pip check
cd /tmp
"$PYTHON_BIN" -B - "$REPO/tools" <<'PY'
import sys, os, subprocess, json
assert os.getuid()==0 and sys.version_info[:3]==(3,14,4) and "PYTHONPATH" not in os.environ
for tool in ("provision_node_execution.py","provision_project_execution.py","founding_execution.py"):
    cmd=[sys.executable,"-B",sys.argv[1]+"/"+tool]
    x=subprocess.run(cmd+["--help"],capture_output=True)
    assert x.returncode==0 and b"usage:" in x.stdout
    print(tool,"native entry ok",flush=True)
    if tool=="provision_node_execution.py":
        x=subprocess.run(cmd+["--check","--tenant","sample","--node","sample","--ca","missing","--cert","missing","--key","missing","--limits","missing"],capture_output=True,env=dict(os.environ,INV_API_CONFIG="/tmp/missing"))
        assert x.returncode==2 and "refused" in json.loads(x.stdout)
        print("missing inputs refused")
PY
cd "$REPO"
"$PYTHON_BIN" -B -m pytest --noconftest -p no:cacheprovider -q tests/core/test_provision_observation.py --tb=no
