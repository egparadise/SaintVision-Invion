( start || exit
set +x; umask 077
DRAFT_OPTION='<합성 초안 기능: 구현 승인 뒤 기입>'
filled "$DRAFT_OPTION"
filled "${PRIVATE:?}" "${REPO:?}" "${APPROVED_SHA:?}" "${PYTHON_BIN:?}"
tooldir "$REPO"
[ -f tools/screen_load.py ] || { echo '중단: 이 후보에 관측 도구가 없습니다. 세 값 모두 미측정입니다.' >&2; exit 2; }
"$PYTHON_BIN" -I -B -c 'import playwright.sync_api' 2>/dev/null || { echo '중단: Playwright가 없습니다. 세 값 모두 미측정입니다.' >&2; exit 2; }
S="$PRIVATE/screen"
for dir in "$PRIVATE" "$S"; do
  [[ "$dir" = /* && "$dir" != /tmp/* && -d "$dir" && ! -L "$dir" && -O "$dir" && "$(stat -c %a "$dir")" = 700 ]] || { echo '중단: 비공개 폴더의 위치나 권한이 다릅니다' >&2; exit 2; }
  [[ "$(realpath "$dir")/" != "$PWD/"* ]] || { echo '중단: 비공개 폴더가 저장소 안에 있습니다' >&2; exit 2; }
done
for f in manifest.json inventory.json release.json http-approval.json token.json health.json pc5.json approval.json approval.pub read.dsn release.dsn; do
  files "$S/$f"
  [[ -O "$S/$f" && "$(stat -c %a "$S/$f")" = 600 && -s "$S/$f" ]] || { echo "중단: 파일의 소유자나 권한이 다릅니다: $f" >&2; exit 2; }
done
INV_PLACEMENT_READ_DSN="$(<"$S/read.dsn")"; INV_RELEASE_INSPECTION_DSN="$(<"$S/release.dsn")"
[[ -n "$INV_PLACEMENT_READ_DSN" && -n "$INV_RELEASE_INSPECTION_DSN" ]] || exit 2
export INV_PLACEMENT_READ_DSN INV_RELEASE_INSPECTION_DSN
run_id="$("$PYTHON_BIN" -I -B - "$S/manifest.json" "$APPROVED_SHA" "$S/token.json" <<'PY'
import json, re, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
s = m.get("screen") or {}
if (m["sourceSha"] != sys.argv[2] or not re.fullmatch("[A-Za-z0-9_.-]+", m["runId"])
        or len(s.get("runs", [])) != 10 or len(s.get("policyRuns", [])) != 30 or not 1 <= len(s.get("eventRuns", [])) <= 30
        or len(set(s["runs"] + s["policyRuns"] + s["eventRuns"])) != 40 + len(s["eventRuns"])):
    raise SystemExit("중단: 커밋, runId, 작업 열 개 또는 초안 목록이 다릅니다")
if not json.load(open(sys.argv[3], encoding="utf-8")).get("expiresAt"):
    raise SystemExit("중단: token.json에 만료 시각이 없습니다")
print(m["runId"])
PY
)"
out="$(mktemp -d "$PRIVATE/screen-out.XXXXXX")"
echo "작업 폴더: $out"
screen_observe() {
  "$PYTHON_BIN" -B -m tools.run_five_node_release_load --manifest "$S/manifest.json" --output "$out/summary.json" \
    --screen-field "$S" --execute --approval-file "$S/approval.json" --approval-public-key "$S/approval.pub" \
    --journal "$out/journal" --confirm-run "$run_id" 2>/dev/null
}
rc=0
sure '읽기 전용 시간 관측' "$run_id" '작업 열 개 실행 중의 읽기, 정책, 이벤트 시간 기록' screen_observe || rc=$?
[ -f "$out/summary.json" ] || { echo '관측하지 않았습니다. 세 값 모두 미측정입니다.' >&2; exit 2; }
echo "보관할 폴더: $out"
"$PYTHON_BIN" -I -B - "$out/summary.json" "$APPROVED_SHA" "$rc" <<'PY'
import json, sys
r, rc = json.load(open(sys.argv[1], encoding="utf-8")), int(sys.argv[3])
names = {"read": "읽기", "policy": "정책", "event": "이벤트"}
codes = {"MEETS_TARGET": 0, "TARGET_EXCEEDED": 1, "UNMEASURED": 3}
words = {"MEETS_TARGET": "목표 안", "TARGET_EXCEEDED": "목표 초과", "UNMEASURED": "미측정"}
m = r.get("metrics", {})
def stop(why):
    if r.get("complete") is not True:
        print("중단된 단계:", r.get("interruptedAt", "시작 전"), "| 오류 종류:", r.get("failureClass", "없음"))
    print(why, "세 값 모두 미측정이며 부분 자료를 쓰지 마세요.")
    raise SystemExit(3)
if r.get("complete") is not True:
    stop("끝까지 관측하지 못했습니다.")
if (r.get("schemaVersion") != "screen-observation:2" or r.get("sourceSha") != sys.argv[2]
        or r.get("formalAcceptance") is not False or "referenceOnly" in r or set(m) != set(names)
        or any(v["status"] not in codes or (v["p95Ms"] is None) != (v["status"] == "UNMEASURED") for v in m.values())):
    stop("결과의 형식이나 커밋이 다릅니다.")
worst = max((v["status"] for v in m.values()), key=codes.get)
if r["status"] != worst or codes[worst] != rc:
    stop("도구의 종료 코드와 결과가 다릅니다.")
show = lambda x: "없음" if x is None else f"{x:.3f} ms"
for key, name in names.items():
    v = m[key]
    print(f'{name}: {words[v["status"]]} | 표본 {v["observed"]}/{v["expected"]} | P95 {show(v["p95Ms"])} | 목표 {v["targetMs"]} ms | 참고값 {show(v["referenceP95Ms"])}')
print("미측정 이유:", ", ".join(r["reasons"]) or "없음")
print("전체 인수의 합격 판정이 아닙니다.")
raise SystemExit(rc)
PY
)
