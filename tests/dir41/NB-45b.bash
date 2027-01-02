( start || exit
EXTRA=('<NB-45a와 같게>')
filled "${EXTRA[@]}"; echo "추가 인자: ${EXTRA[*]:-없음}"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" authorize-renewal-departure --bundle "${BUNDLE:?}" --departure "${DIR:?}" --revocations "${REG:?}" --apply --confirm '<NB-45a가 준 confirm>' "${LIVE[@]:?NB-41b를 먼저 하세요}" "${EXTRA[@]}" </dev/tty
WHAT="$("$PYTHON_BIN" -I -B - "$DIR/approval.json" "$STATE/leaf-rotation-batch.json" <<'PY'
import json, sys
try:
    doc, journal = (json.load(open(path, "rb")) for path in sys.argv[1:3])
    kind, phase = doc["purpose"], journal["phase"]
    if kind == "saintvision/renewal-revoked-abort/v1": print("abort")
    elif kind not in ("saintvision/renewal-revoked-install/v1", "saintvision/renewal-revoked-switched/v1") or doc["batchSHA256"] != journal["batchDigest"] or phase not in ("prepared", "staging", "staged", "switched", "finalized"): raise ValueError
    else: print("closed" if phase == "finalized" else "open")
except (OSError, ValueError, KeyError, TypeError) as e: raise SystemExit("읽지 못한 까닭: " + type(e).__name__) from None
PY
)" || { echo '중단: 이탈은 적용됐지만 승인 원문이나 갱신 기록을 읽지 못했거나 서로 다릅니다. 아무것도 기록하지 않았습니다' >&2; exit 2; }
case "$WHAT" in
  abort) echo '미설치 중단: 이어 갈 노드가 없어 기록하지 않습니다';;
  closed) echo 'DEPARTURE_CLOSED 이미 마감한 갱신이라 이 이탈도 함께 마감됐습니다. 이어 갈 일이 없어 기록하지 않습니다';;
  open) echo '5e80e6030a34af48939268305ef03ca13e8edec227f9d5935386dad686dd6f68  /opt/saintvision/repo/fieldtrial/departure_note.py' | sha256sum -c --quiet && run "$PYTHON_BIN" -B /opt/saintvision/repo/fieldtrial/departure_note.py write "$DIR" "$REG";;
  *) echo '중단: 이탈의 상태를 알 수 없습니다. 아무것도 기록하지 않았습니다' >&2; exit 2;;
esac
)
