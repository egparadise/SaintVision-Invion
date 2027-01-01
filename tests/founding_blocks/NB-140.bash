( start || exit
RECEIPT='<NB-139가 남긴 그 노드의 installed.json을 옮긴 파일>'
files "$RECEIPT"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" stage-leaf-rotation-batch --bundle "${BUNDLE:?}" --node-receipt "$RECEIPT"
)
