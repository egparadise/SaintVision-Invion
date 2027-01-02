( start || exit
EXTRA=('<NB-45a와 같게>')
filled "${EXTRA[@]}"; echo "추가 인자: ${EXTRA[*]:-없음}"
run "$PYTHON_BIN" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" authorize-renewal-departure --bundle "${BUNDLE:?}" --departure "${DIR:?}" --revocations "${REG:?}" --apply --confirm '<NB-45a가 준 confirm>' "${LIVE[@]:?NB-41b를 먼저 하세요}" "${EXTRA[@]}" </dev/tty
WHAT="$("$PYTHON_BIN" -I -B - "$DIR/approval.json" "$STATE" "$BUNDLE" <<'PY'
import hashlib, json, sys
from pathlib import Path
from cryptography import x509
from cryptography.exceptions import InvalidSignature
def sha(raw): return hashlib.sha256(raw).hexdigest()
def need(ok, why):
    if not ok: raise SystemExit("까닭: " + why)
def aborted(raw, doc, state, bundle, now):
    """An abort put the journal of the renewal before this one back. Its signed closing names both."""
    journal, batch = json.loads(now), (bundle / "batch.json").read_bytes()
    need(sha(batch) == doc["batchSHA256"] != journal["batchDigest"] and journal["phase"] == "finalized", "중단 앞의 마감한 갱신 기록으로 돌아가지 않았습니다")
    place = lambda manifest: state / "leaf-rotation-finalized" / (json.loads(manifest)["batchId"] + ".json")
    end = json.loads(place(batch).read_bytes()); signature = bytes.fromhex(end.pop("controlSignature"))
    body = (json.dumps(end, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    x509.load_pem_x509_certificate((state / "control-cert.pem").read_bytes()).public_key().verify(signature, body)
    need((end["schemaVersion"], end["batchManifest"].encode(), end["departureApprovalSHA256"]) == ("saintvision-lan-revoked-abort:1", batch, sha(raw)), "이 중단의 종료 증명이 아닙니다")
    before = (Path(journal["bundlePath"]) / "batch.json").read_bytes(); old = place(before).read_bytes()
    need(sha(before) == journal["batchDigest"] and sha(old) == end["previousArchiveSHA256"] and now == end["terminalJournalRaw"].encode() == json.loads(old)["terminalJournalRaw"].encode(), "돌아간 갱신 기록이 종료 증명과 다릅니다")
try:
    raw, state = Path(sys.argv[1]).read_bytes(), Path(sys.argv[2])
    doc, now = json.loads(raw), (state / "leaf-rotation-batch.json").read_bytes(); kind = doc["purpose"]
    if kind == "saintvision/renewal-revoked-abort/v1": aborted(raw, doc, state, Path(sys.argv[3]), now); print("abort")
    else:
        journal = json.loads(now); phase = journal["phase"]
        need(kind in ("saintvision/renewal-revoked-install/v1", "saintvision/renewal-revoked-switched/v1"), "승인 원문의 목적을 알 수 없습니다")
        need(doc["batchSHA256"] == journal["batchDigest"], "승인 원문과 갱신 기록의 묶음이 다릅니다")
        need(phase in ("prepared", "staging", "staged", "switched", "finalized"), "갱신 단계를 알 수 없습니다")
        print("closed" if phase == "finalized" else "open")
except (OSError, ValueError, KeyError, TypeError, AttributeError, InvalidSignature) as e: raise SystemExit("읽지 못한 까닭: " + type(e).__name__) from None
PY
)" || { echo '중단: 이탈은 적용됐지만 승인 원문이나 갱신 기록을 읽지 못했거나 서로 다릅니다. 아무것도 기록하지 않았습니다' >&2; exit 2; }
case "$WHAT" in
  abort) echo 'DEPARTURE_ABORTED 미설치 중단이 끝나 앞의 마감한 갱신으로 돌아갔습니다. 이어 갈 일이 없어 기록하지 않습니다';;
  closed) echo 'DEPARTURE_CLOSED 이미 마감한 갱신이라 이 이탈도 함께 마감됐습니다. 이어 갈 일이 없어 기록하지 않습니다';;
  open) echo '5e80e6030a34af48939268305ef03ca13e8edec227f9d5935386dad686dd6f68  /opt/saintvision/repo/fieldtrial/departure_note.py' | sha256sum -c --quiet && run "$PYTHON_BIN" -B /opt/saintvision/repo/fieldtrial/departure_note.py write "$DIR" "$REG";;
  *) echo '중단: 이탈의 상태를 알 수 없습니다. 아무것도 기록하지 않았습니다' >&2; exit 2;;
esac
)
