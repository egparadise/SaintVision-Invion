( start || exit
BATCH='<따로 적어 둔 batch.json의 SHA-256 64자>' SLOT='<node1부터 node5 가운데 방금 설치한 자리>'
[[ $BATCH =~ ^[0-9a-f]{64}$ && $SLOT =~ ^node[1-5]$ ]] || { echo '중단: 해시나 자리를 고치세요' >&2; exit 2; }
RECEIPT="/etc/saintvision/s14-files/$BATCH/receipts/$SLOT.json"; files "$RECEIPT"; sha256sum -- "$RECEIPT"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" stage-leaf-rotation-batch --bundle "${BUNDLE:?}" --node-receipt "$RECEIPT"
)
