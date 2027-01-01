( start || exit
FINALIZE_APPROVED='<첫 마감 명령의 승인 기록. 없으면 여기서 멈춘다>'
MOVED='<이 노드로 옮긴 묶음 폴더>' PERMIT='<이 노드로 옮긴 permit 파일>'
filled "$FINALIZE_APPROVED" "$MOVED"; files "$PERMIT" "$MOVED/nodes/$THIS_NODE/rotation.json"
save "$THIS_NODE.json" "$PY" "${NORMAL:?}/deploy/lan/worker_leaf_rotation.py" install --worker-root "${ROOT:?}" --bundle "$MOVED/nodes/$THIS_NODE" --fleet-check "$PERMIT"
)
