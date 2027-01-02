( start || exit
DOCUMENT='<NB-49가 만든 퇴역 문서>'
files "$DOCUMENT"
mode="$("$PYTHON_BIN" -I -B -c 'import sys,pathlib; sys.path.insert(0,sys.argv[1]); from node_departure_receipt import single_document; print("single-operator" if single_document(pathlib.Path(sys.argv[2]).read_bytes()) else "independent-two")' "${NORMAL:?}/tools" "$DOCUMENT")"
case "$mode" in
  single-operator) SIG=() ;;
  independent-two) SIG=(--signatures '<서명 파일>'); files "${SIG[1]}" ;;
  *) exit 2 ;;
esac
node="$("$PYTHON_BIN" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["receipt"]["removedNodeId"])' "$DOCUMENT")"
sure '영구 퇴역 기록. 되돌릴 수 없음' "$node" "승인 문서 $DOCUMENT ($mode)" "${PYTHON_BIN:?}" "${NORMAL:?}/tools/node_withdrawal_command.py" record --state "${STATE:?}" --commits '<COMMITS 폴더>' --approval "$DOCUMENT" "${SIG[@]}" --first-probe '<첫 접속 확인 JSON>' --second-probe '<두 번째 접속 확인 JSON>' --onsite-evidence '<현장 정지 증거 JSON>'
)
