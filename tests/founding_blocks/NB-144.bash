( start || exit
PROOFS='<첫 갱신: /etc/saintvision/s14-files/묶음 해시/proofs. 둘째부터: /etc/saintvision/renewal-relay/묶음 해시/finalize>'
filled "$PROOFS"; ARGS=()
for s in node1 node2 node3 node4 node5; do
  case "$PROOFS" in
    /etc/saintvision/s14-files/*/proofs) r="$PROOFS/$s.json" ;;
    /etc/saintvision/renewal-relay/*/finalize) [ -e "$PROOFS/$s" ] || { echo "묶음에 없던 자리로 봅니다: $s"; continue; }; r="$PROOFS/$s/issue/accepted.json" ;;
    *) echo '중단: PROOFS는 안내에 적힌 두 폴더 가운데 하나입니다' >&2; exit 2 ;;
  esac
  files "$r"; sha256sum -- "$r"; ARGS+=(--finalized-receipt "$r")
done
[ "${#ARGS[@]}" -ge 4 ] || { echo '중단: 마감 파일이 두 개보다 적습니다' >&2; exit 2; }
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" retire-leaf-rotation-batch --bundle "${BUNDLE:?}" "${ARGS[@]}"
if ! "$PYTHON_BIN" /opt/saintvision/owner_custody.py close; then
  echo 'WARNING: RECOVERY ON HOLD. Keep all original ledger files.' >&2
fi
)
