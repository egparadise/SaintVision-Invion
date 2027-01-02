( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
TENANT='<조직 UUID>' EPOCH='<복구 세대 UUID>' OUT='<NB-136b의 OUT>' PIN='<NB-136b가 낸 해시>'
filled "$TENANT" "$EPOCH"; files "$OUT/stopped.json" "$OUT/stopped.sig"
for v in "$TENANT" "$EPOCH"; do [[ $v =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: UUID 형식이 아닙니다' >&2; exit 2; }; done
[ "$(sha256sum <"$OUT/stopped.json")" = "$PIN  -" ] || { echo '중단: 원문 해시가 다릅니다' >&2; exit 2; }
[ "$(stat -c %s -- "$OUT/stopped.sig")" = 64 ] || { echo '중단: 서명 파일의 길이가 다릅니다' >&2; exit 2; }
ROOT=/etc/saintvision/node-transition-approval/writer-windows; HERE="$ROOT/$TENANT/$EPOCH"
install -d -m 0700 -- "$ROOT" "$ROOT/$TENANT" "$HERE"
if [ -e "$HERE/stopped.json" ] || [ -e "$HERE/stopped.sig" ]; then
  OLD="$ROOT/$TENANT/$EPOCH.old-$(date -u +%Y%m%dT%H%M%SZ)"; mv -T -- "$HERE" "$OLD"; install -d -m 0700 -- "$HERE"; echo "앞의 증거 보관: $OLD"
fi
install -m 0600 -- "$OUT/stopped.json" "$OUT/stopped.sig" "$HERE/"
"$PYTHON_BIN" -B - "${REPO:?}/tools" "$TENANT" "$EPOCH" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from node_transition_approval import TRUST
from node_writer_window import load_window
spec = load_window(TRUST, sys.argv[2], sys.argv[3])
print("STOP_EVIDENCE_READY writers=%d" % len(spec["writers"]))
PY
)
