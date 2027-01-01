( start || exit
RECEIPTS=(
'<노드 1의 NB-143 파일>'
'<노드 2의 NB-143 파일>'
'<노드 3의 NB-143 파일>'
'<노드 4의 NB-143 파일>'
'<노드 5의 NB-173 attest-finalized.json>'
)
ARGS=(); for r in "${RECEIPTS[@]}"; do [ "$r" != - ] || continue; files "$r"; ARGS+=(--finalized-receipt "$r"); done
[ "${#ARGS[@]}" -ge 4 ] || { echo '중단: 마감 파일이 두 개보다 적습니다' >&2; exit 2; }
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" retire-leaf-rotation-batch --bundle "${BUNDLE:?}" "${ARGS[@]}"
if ! "$PYTHON_BIN" /opt/saintvision/owner_custody.py close; then
  echo 'WARNING: RECOVERY ON HOLD. Keep all original ledger files.' >&2
fi
)
