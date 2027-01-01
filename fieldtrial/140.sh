( start || exit
RECEIPT='<NB-139가 저장한 노드 ID.json>'
files "$RECEIPT"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" stage-leaf-rotation-batch --bundle "${BUNDLE:?}" --node-receipt "$RECEIPT"
)
