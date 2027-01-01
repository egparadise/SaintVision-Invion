( start || exit
RECEIPTS=(
'<노드 1의 NB-143 파일>'
'<노드 2의 NB-143 파일>'
'<노드 3의 NB-143 파일>'
'<노드 4의 NB-143 파일>'
'<노드 5의 NB-143 파일>'
)
files "${RECEIPTS[@]}"; ARGS=(); for r in "${RECEIPTS[@]}"; do ARGS+=(--finalized-receipt "$r"); done
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" retire-leaf-rotation-batch --bundle "${BUNDLE:?}" "${ARGS[@]}"
)
