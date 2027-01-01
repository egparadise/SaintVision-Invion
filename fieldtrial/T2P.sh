export NORMAL='<대조한 정기갱신 패키지 폴더>'
export STATE='<state 폴더>'
export BUNDLE='<이번 묶음 폴더>'
ready NORMAL STATE BUNDLE
export PYTHONPATH="$NORMAL/deploy/lan:$NORMAL/tools:$REPO:$REPO/src:$REPO/services/control-plane/src"
( start || exit
run "$PYTHON_BIN" - "${REPO:?}/services/control-plane/src/inv" <<'PY'
import hashlib, pathlib, sys
import cryptography, psycopg, inv
def tree(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*.py") if "__pycache__" not in p.parts}
want, got = pathlib.Path(sys.argv[1]).resolve(), pathlib.Path(inv.__file__).resolve().parent
if not tree(want) or tree(want) != tree(got):
    raise SystemExit(f"inv 패키지가 후보와 다름: {got}")
print("GUARD_P_OK", sys.executable, got, len(tree(got)))
PY
)
