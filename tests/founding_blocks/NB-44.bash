( start || exit; umask 077; set -o noclobber
EXTRA=('<미설치 중단: --previous-archive 파일. 자동 격리: --automatic-cause 사유. 없으면 비움>')
filled "${EXTRA[@]}"; echo "추가 인자: ${EXTRA[*]:-없음}"
doc="$(run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" authorize-renewal-departure --bundle "${BUNDLE:?}" --departure "${DIR:?}" --revocations "${REG:?}" --inspect --requester '<요청자 UUID>' "${LIVE[@]:?NB-41b를 먼저 하세요}" "${EXTRA[@]}" </dev/tty)"
"$PYTHON_BIN" -I -c 'import json,sys; print("이탈 노드:", json.loads(sys.argv[1])["removedNodeId"])' "$doc"
printf '%s' "$doc" > "$DIR/approval.json"
sha256sum "$DIR/approval.json"
)
