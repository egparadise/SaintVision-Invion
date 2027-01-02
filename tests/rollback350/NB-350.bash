( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<look 또는 release>'
FOUNDING='<begin에 준 것과 같은 founding.json의 절대 경로>'
PIN='<S10 화면에서 적은 그 파일의 SHA-256 64자>'
[[ $STEP =~ ^(look|release)$ && $PIN =~ ^[0-9a-f]{64}$ ]] || { echo '중단: STEP이나 PIN을 고치세요' >&2; exit 2; }
STATE=/etc/saintvision/founding-server; LOCK="$STATE/leaf-rotation.lock"; TOOL=tools/node_fleet_founding.py
files "$FOUNDING" "$STATE/admin.dsn"; unset "${!PG@}"; cd -- "${REPO:?}"
[ "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}" ] && git diff --quiet HEAD -- tools services/control-plane/src || { echo '중단: 승인된 도구가 아닙니다' >&2; exit 2; }
[ "$(sha256sum <"$FOUNDING" | cut -d' ' -f1)" = "$PIN" ] || { echo '중단: 적은 해시의 founding.json이 아닙니다' >&2; exit 2; }
OP="$("${PYTHON_BIN:?}" -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["operation"])' "$FOUNDING")"
[[ $OP =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: 작업 번호를 읽지 못했습니다' >&2; exit 2; }
held() { [ -e "$LOCK" ] || [ -L "$LOCK" ]; }
ours() { local rc=0 n l h
  pgrep -f 'node_fleet_founding\.py' >/dev/null || rc=$?
  [ $rc = 1 ] || { echo '중단: 창설 명령이 돌고 있거나 확인하지 못했습니다. 그 명령이 끝날 때까지 기다립니다' >&2; return 3; }
  [ -f "$LOCK" ] && [ ! -L "$LOCK" ] && [ "$(stat -c %u -- "$LOCK")" = 0 ] || { echo '중단: 잠금이 root의 일반 파일이 아닙니다. 그대로 두고 알립니다' >&2; return 3; }
  n="$(stat -c %i -- "$LOCK")" && [[ $n =~ ^[0-9]+$ ]] && l="$(cat /proc/locks)" && h="$(awk -v i=":$n" '$2 == "FLOCK" && substr($6, length($6)-length(i)+1) == i {f=1} END {print f ? "held" : "free"}' <<<"$l")" || { echo '중단: 이 잠금을 쥔 프로그램이 있는지 읽지 못했습니다. 잠금은 그대로 두고 알립니다' >&2; return 3; }
  [ "$h" = free ] || { echo '중단: 이 잠금을 쥔 프로그램이 살아 있습니다. 끄지 말고 알립니다' >&2; return 3; }
  [ "$(head -c 300 -- "$LOCK")" = "node-transition/v1 $OP/$PIN" ] || { echo '중단: 이 창설 원문의 잠금이 아닙니다. begin에 준 파일을 적었는지 봅니다. 잠금은 그대로 두고 알립니다' >&2; return 3; }; }
phase() { local s; s="$("$PYTHON_BIN" -B "$TOOL" status --approval "$FOUNDING" --state "$STATE" --dsn-file "$STATE/admin.dsn" 2>/dev/null)" || { echo '중단: 제품의 status가 거절했습니다. 잠금은 그대로 두고 알립니다' >&2; return 3; }
  "$PYTHON_BIN" -I -B -c 'import json,sys; p=json.loads(sys.argv[1])["predecessor"]; print(p["phase"] if p else "none")' "$s"; }
if ! held; then P="$(phase)"; echo "FOUNDING_LOCK_NONE $P"; exit 0; fi
ours; P="$(phase)"; echo "FOUNDING_LOCK_LEFT $P"
case "$P" in
  none) echo '  DB에 창설 기록이 없습니다. 이어 갈 수 있으면 같은 원문으로 begin을 다시 합니다. 그만두거나 새로 시작하면 release로 풉니다';;
  prepared) echo '  begin이 DB에 기록됐습니다. 풀지 않습니다. 이어 가면 같은 원문으로 enroll을 합니다. 그만두면 NB-137b 뒤에 이 블록을 look부터 다시 붙입니다';;
  switched) echo '  enroll이 DB에 기록됐습니다. 풀지 않습니다. 같은 원문으로 resume을 하거나 SEQUENCE 4.4절의 switched 줄을 따릅니다';;
  complete) echo '  마감이 끝났습니다. release로 풉니다';;
  *) echo '중단: 모르는 단계입니다. 잠금은 그대로 두고 알립니다' >&2; exit 3;;
esac
[ "$STEP" = release ] || exit 0
[[ $P =~ ^(none|complete)$ ]] || { echo '중단: 이 단계에서는 잠금을 풀지 않습니다' >&2; exit 3; }
sure '끊긴 창설 명령이 남긴 잠금을 제품 명령으로 풉니다. DB와 키는 바꾸지 않습니다' "$(hostname)" "DB의 창설 단계 $P" ours
"$PYTHON_BIN" -B "$TOOL" release-lock --approval "$FOUNDING" --state "$STATE" --dsn-file "$STATE/admin.dsn" || { echo '중단: 제품이 풀기를 거절했습니다. 잠금을 손으로 지우지 말고 알립니다' >&2; exit 3; }
! held || { echo '중단: 잠금이 아직 있습니다. 손으로 지우지 말고 알립니다' >&2; exit 3; }
echo "FOUNDING_LOCK_RELEASED $P"
)
