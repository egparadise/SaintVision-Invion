( start || exit
set +x; umask 077
ACTION='<prepare 또는 clean>'
filled "$ACTION" "${PRIVATE:?}" "${REPO:?}" "${APPROVED_SHA:?}" "${PYTHON_BIN:?}"
tooldir "$REPO"
S="$PRIVATE/screen"
[[ -d "$S" && ! -L "$S" && -O "$S" && "$(stat -c %a "$S")" = 700 ]] || { echo '중단: screen 폴더의 소유자나 권한이 다릅니다' >&2; exit 2; }
inputs=(manifest.json approval.json approval.pub http-approval.json operator.json policy-body.json read.dsn)
case "$ACTION" in
  prepare) what='합성 초안을 만들어 시간 관측'; why='읽기, 정책, 이벤트 시간 기록과 초안 취소'
    inputs+=(inventory.json release.json health.json pc5.json release.dsn)
    [[ ! -e "$S/draft-journal" && ! -L "$S/draft-journal" ]] || { echo '중단: 이미 시작한 관측입니다. 다시 재지 말고 clean으로 정리만 하세요.' >&2; exit 2; }
    "$PYTHON_BIN" -I -B -c 'import playwright.sync_api' 2>/dev/null || { echo '중단: Playwright가 없습니다. 세 값 모두 미측정입니다.' >&2; exit 2; };;
  clean) what='남은 합성 초안 취소'; why='중단된 관측의 초안 정리';;
  *) echo '중단: ACTION은 prepare 또는 clean입니다' >&2; exit 2;;
esac
for f in "${inputs[@]}"; do
  files "$S/$f"
  [[ -O "$S/$f" && "$(stat -c %a "$S/$f")" = 600 && -s "$S/$f" ]] || { echo "중단: 소유자나 권한이 다르거나 빈 파일입니다: $f" >&2; exit 2; }
done
unset INV_RELEASE_INSPECTION_DSN
INV_PLACEMENT_READ_DSN="$(<"$S/read.dsn")"
[[ "$INV_PLACEMENT_READ_DSN" =~ [^[:space:]] ]] || { echo '중단: read.dsn이 비었습니다' >&2; exit 2; }
export INV_PLACEMENT_READ_DSN
if [ "$ACTION" = prepare ]; then
  INV_RELEASE_INSPECTION_DSN="$(<"$S/release.dsn")"
  [[ "$INV_RELEASE_INSPECTION_DSN" =~ [^[:space:]] ]] || { echo '중단: release.dsn이 비었습니다' >&2; exit 2; }
  export INV_RELEASE_INSPECTION_DSN
fi
run_id="$("$PYTHON_BIN" -I -B -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["runId"])' "$S/manifest.json" 2>/dev/null)" || { echo '중단: manifest.json을 읽지 못했습니다' >&2; exit 2; }
out="$(umask 077; mktemp "$S/.this-run.XXXXXX" 2>/dev/null)" || { echo '중단: 결과를 받을 파일을 만들지 못했습니다' >&2; exit 2; }
screen_drafts() {
  trap : INT
  "$PYTHON_BIN" -I -B tools/run_five_node_release_load.py --execute --manifest "$S/manifest.json" \
    --approval-file "$S/approval.json" --approval-public-key "$S/approval.pub" --confirm-run "$run_id" \
    --screen-field "$S" --journal "$S/draft-journal" --output "$S/summary.json" --screen-drafts "$ACTION" >"$out" 2>/dev/null
}
rc=0
sure "$what" "$run_id" "$why" screen_drafts || rc=$?
"$PYTHON_BIN" -I -B - "$S" "$APPROVED_SHA" "$rc" "$ACTION" "$out" <<'PY'
import json, os, sys
S, sha, rc, clean = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] == "clean"
J, out = os.path.join(S, "draft-journal"), sys.argv[5]
def broken(*_):
    print("중단: 이번 실행의 결과를 읽거나 지우지 못했습니다. 측정과 정리 모두 미확인입니다.", flush=True)
    os._exit(2)
sys.excepthook = broken
def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None
r = load(out)  # 이번 호출의 출력만 읽는다. 예전 summary.json은 보지 않는다.
os.unlink(out)
def cleaned(c):
    if not os.path.lexists(J):
        print("초안 정리: 미확인. draft-journal이 없습니다. 담당에게 넘기세요." if clean else "관측이 시작되지 않았습니다. draft-journal이 없고 만든 초안도 없습니다.")
        return False
    if any(load(os.path.join(J, n)) is None for n in ("intent.json", "progress.json")):
        print("초안 정리: 미확인. draft-journal의 기록이 없거나 읽히지 않습니다. 더 실행하지 말고 담당에게 넘기세요.")
        return False
    if isinstance(c, dict) and c.get("status") == "CLEANED" and c.get("unconfirmed") == [] and (rc == 0 or not clean):
        print("초안 정리: 끝남")
        return True
    print("초안 정리: 미확인. 순번:", (c.get("unconfirmed") if isinstance(c, dict) else None) or "모름", "| clean으로 정리하세요.")
    return False
if rc not in (0, 1, 3) or r is None or not isinstance(r.get("status"), str):
    print(f"이번 실행의 결과가 없습니다(종료 코드 {rc}).", "" if clean else "세 값 모두 미측정입니다.")
    cleaned(None)
    raise SystemExit(2)
done = cleaned(r if clean else r.get("cleanup"))
if clean:
    if not done:
        print("오류 종류:", r.get("failureClass", "없음"), "| 이유:", r.get("reason", "없음"))
    print("정리 결과일 뿐입니다. 중단된 측정은 그대로 미측정입니다.")
    raise SystemExit(0 if done else 3)
def stop(why):
    print(why, "세 값 모두 미측정이며 부분 자료를 쓰지 마세요.")
    raise SystemExit(3)
if r.get("complete") is not True:
    print("중단된 단계:", r.get("interruptedAt", "관측 전"), "| 오류 종류:", r.get("failureClass", "없음"), "| 이유:", r.get("reason", "없음"))
    stop("끝까지 관측하지 못했습니다.")
if not done:
    stop("초안 정리가 확인되지 않았습니다.")
names = {"read": "읽기", "policy": "정책", "event": "이벤트"}
codes = {"MEETS_TARGET": 0, "TARGET_EXCEEDED": 1, "UNMEASURED": 3}
words = {"MEETS_TARGET": "목표 안", "TARGET_EXCEEDED": "목표 초과", "UNMEASURED": "미측정"}
show = lambda x: "없음" if x is None else f"{x:.3f} ms"
try:
    m = r["metrics"]
    if (r["schemaVersion"] != "screen-observation:2" or r["sourceSha"] != sha or r["formalAcceptance"] is not False
            or "referenceOnly" in r or set(m) != set(names)
            or any((v["p95Ms"] is None) != (v["status"] == "UNMEASURED") for v in m.values())):
        raise ValueError
    worst = max((v["status"] for v in m.values()), key=codes.__getitem__)
    lines = [f'{name}: {words[m[k]["status"]]} | 표본 {m[k]["observed"]}/{m[k]["expected"]} | P95 {show(m[k]["p95Ms"])} | 목표 {m[k]["targetMs"]} ms | 참고값 {show(m[k]["referenceP95Ms"])}' for k, name in names.items()]
    lines.append("미측정 이유: " + (", ".join(r["reasons"]) or "없음"))
except (KeyError, TypeError, ValueError, AttributeError):
    stop("결과의 형식이나 커밋이 다릅니다.")
if r["status"] != worst or codes[worst] != rc:
    stop("도구의 종료 코드와 결과가 다릅니다.")
print("\n".join(lines))
print("전체 인수의 합격 판정이 아닙니다.")
raise SystemExit(rc)
PY
)
