( start || exit
EXTRA=('<NB-45a와 같게>')
filled "${EXTRA[@]}"; echo "추가 인자: ${EXTRA[*]:-없음}"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" authorize-renewal-departure --bundle "${BUNDLE:?}" --departure "${DIR:?}" --revocations "${REG:?}" --apply --confirm '<NB-45a가 준 confirm>' "${LIVE[@]:?NB-41b를 먼저 하세요}" "${EXTRA[@]}" </dev/tty
if grep -qF 'saintvision/renewal-revoked-abort/v1' "$DIR/approval.json"; then echo '미설치 중단: 이어 갈 노드가 없어 기록하지 않습니다'
elif [ "$("$PYTHON_BIN" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["phase"])' "${STATE:?}/leaf-rotation-batch.json")" = finalized ]; then echo 'DEPARTURE_CLOSED 이미 마감한 갱신이라 이 이탈도 함께 마감됐습니다. 이어 갈 일이 없어 기록하지 않습니다'
else echo '5e80e6030a34af48939268305ef03ca13e8edec227f9d5935386dad686dd6f68  /opt/saintvision/repo/fieldtrial/departure_note.py' | sha256sum -c --quiet && run "$PYTHON_BIN" -B /opt/saintvision/repo/fieldtrial/departure_note.py write "$DIR" "$REG"; fi
)
