( start || exit
MOVED='<이 노드로 옮긴 묶음 폴더>'
files "$MOVED/nodes/$THIS_NODE/rotation.json"
save "$THIS_NODE.json" "$PY" "${NORMAL:?}/deploy/lan/worker_leaf_rotation.py" attest-finalized --worker-root "${ROOT:?}" --bundle "$MOVED/nodes/$THIS_NODE"
)
