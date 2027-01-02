( start || exit
TENANT='<조직 UUID>'
WEB='<vf-desktop-browser-ci.json의 절대 경로. 없으면 none>'
ONSITE='<NB-410의 원자료 폴더. 복구 훈련을 하지 않았으면 none>'
MANIFEST='<NB-410에 쓴 승인 선언서. ONSITE가 none이면 none>'
filled "$TENANT" "$WEB" "$ONSITE" "$MANIFEST"
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
[[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
[[ -z ${GITHUB_ACTIONS-}${CI-} ]] || { echo '중단: 자동 시험용 환경 변수가 있습니다. 새 창에서 합니다' >&2; exit 2; }
S=/opt/saintvision/s12-source; E=/root/SaintVision-Private-Evidence-825de23c; umask 077
[[ -d $S && ! -L $S && $(stat -c %u:%a "$S") = 0:700 && $(git -C "$S" rev-parse HEAD) = 825de23c349467ee959921bf426ded0194bdb7a8 ]] || { echo '중단: NB-402의 사본이 없습니다' >&2; exit 2; }
[[ -d $E && ! -L $E && $(stat -c %u:%a "$E") = 0:700 && -f $E/SHA256SUMS && ! -L $E/SHA256SUMS ]] || { echo '중단: NB-400의 폴더가 없습니다' >&2; exit 2; }
[[ ! -e $E/D8-s12 && ! -L $E/D8-s12 ]] || { echo '중단: 이미 수집을 시작했습니다. 끝났든 끊겼든 다시 하지 않고 알립니다' >&2; exit 2; }
MORE=(); if [ "$WEB" != none ]; then files "$WEB"; echo "061a80366dc2df23e4c1a8344cef08a90b679f1d9b84911c4b48a259d99ec361  $WEB" | sha256sum -c --quiet; MORE=(--web-smoke-proof "$WEB" --web-smoke-sha 825de23c349467ee959921bf426ded0194bdb7a8); fi
if [ "$ONSITE$MANIFEST" != nonenone ]; then files "$MANIFEST" "$ONSITE/real-pitr-target-time-recovery.json"
  [[ $ONSITE = /* && ! -L $ONSITE && $(stat -c %u:%a "$ONSITE") = 0:700 ]] || { echo '중단: 원자료 폴더는 root만 읽는 폴더여야 합니다' >&2; exit 2; }
  MORE+=(--on-site-evidence "$ONSITE" --release-manifest "$MANIFEST"); fi
PITR="$("$PYTHON_BIN" -I -c 'import json, os, sys
c = json.load(open("/etc/saintvision/pitr.json")); v = [c["archive"], c["backups"]]
if not all(isinstance(p, str) and os.path.isabs(p) and "\n" not in p and os.path.isdir(p) for p in v): sys.exit("중단: pitr.json의 보관 폴더가 없습니다")
print("\n".join(v))')"; mapfile -t P <<<"$PITR"
usedb install
DSN="$INV_PROVISION_DSN options='-c default_transaction_read_only=on'"; unset INV_PROVISION_DSN
"$PYTHON_BIN" -I -c 'import psycopg, sys
with psycopg.connect(sys.argv[1], connect_timeout=5) as c:
    if c.execute("SHOW transaction_read_only").fetchone()[0] != "on": sys.exit("중단: 읽기 전용 접속이 아닙니다")
    if c.execute("SELECT count(*) FROM public.tenants WHERE tenant_id=%s", (sys.argv[2],)).fetchone()[0] != 1: sys.exit("중단: 그 조직이 없습니다")' "$DSN" "$TENANT"
# 이 폴더를 만든 한 번만 수집한다. 끊기거나 실패해도 지우지 않으므로 둘째 실행은 여기서 막힌다
# Ubuntu 26.04의 mkdir 명령은 두 창이 겹치면 둘 다 성공할 수 있어 쓰지 않는다
N="$E/D8-s12"; "$PYTHON_BIN" -I -c 'import os, sys; os.mkdir(sys.argv[1], 0o700)' "$N" 2>/dev/null || { echo '중단: 다른 창에서 이미 수집을 시작했습니다. 다시 하지 않고 알립니다' >&2; exit 2; }; echo "시작한 시각(UTC) $(date -u +%FT%TZ)" >"$N/started.txt"; sync -- "$N/started.txt" "$N" "$E"; RC=0
( cd "$S" && INV_READINESS_DSN="$DSN" INV_PITR_DSN="$DSN" PYTHONDONTWRITEBYTECODE=1 "$PYTHON_BIN" -B tools/collect_s12_acceptance_evidence.py --tenant "$TENANT" --executor site-owner --pitr-archive "${P[0]}" --pitr-backups "${P[1]}" "${MORE[@]}" --out-dir "$N" >/dev/null 2>&1 ) || RC=$?
LINE="$("$PYTHON_BIN" -I - "$N" "$RC" <<'PY'
import json, sys
from pathlib import Path
home, code = Path(sys.argv[1]), int(sys.argv[2]); found = list(home.glob("s12-acceptance-*.json"))
if len(found) != 1 or code not in (0, 1, 3): raise SystemExit(1)
doc = json.loads(found[0].read_text("utf-8")); v, s = doc["verdict"], doc["scope"]
if {"FAIL": 1, "NOT_OBSERVED": 3, "PASS": 0, "PASS_MEASURED_PARTIAL": 0}.get(v) != code: raise SystemExit(1)
print("S12_RECORDED", v, *(f"{k}={len(s.get(k) or [])}" for k in ("PASS", "FAIL", "NOT_OBSERVED", "BLOCKED_EXTERNAL")))
for k in ("database-recovery-drill-passed-with-targets", "operational-rpo-rto-measured", "real-pitr-target-time-recovery"): print("S12_ITEM", k, doc.get("items", {}).get(k, {}).get("status", "없음"))
PY
)" || LINE=''
{ echo "${LINE:-S12_NOT_COLLECTED}"; echo "도구의 종료값 $RC"; echo "끝난 시각(UTC) $(date -u +%FT%TZ)"; } >"$N/result.txt"
(cd "$E" && sha256sum -- D8-s12/* >>SHA256SUMS); sync -- "$N"/* "$E/SHA256SUMS"
[ -n "$LINE" ] || { echo "중단: 수집하지 못했습니다(도구의 종료값 $RC). 기록은 $N 에 있습니다. 다시 하지 말고 알립니다" >&2; exit 2; }
echo "$LINE"
[[ $LINE = 'S12_RECORDED PASS PASS='* ]] || echo '이 결과는 통과가 아닙니다. 나온 그대로 적습니다'
)
