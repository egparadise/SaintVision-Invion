( start || exit
STEP='<open, check, close 중 하나>'
KEY='<open이면 PC5의 NB-336이 낸 ssh-ed25519로 시작하는 한 줄. 나머지는 none>'
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
T=/usr/local/sbin/sv-screen; [[ -f $T && ! -L $T && $(stat -c %u:%a "$T") = 0:755 ]] || { echo '중단: sv-screen이 설치되어 있지 않습니다' >&2; exit 2; }
shown() { "$T" check; }
enough() { # 관측 24시간과 제품의 연장 한도 1시간에 10분을 더한 1510분이 남아 있어야 한다
  local seen left; seen="$(shown)" || return 2; printf '%s\n' "$seen"
  [[ $seen =~ ^'WATCH OPEN. 127.0.0.1:8080 한 곳만'.*\ ([0-9]+)분\ [0-9]+초\ 뒤 ]] || { echo '중단: 관측용 통로가 열려 있지 않습니다' >&2; return 3; }
  left="${BASH_REMATCH[1]}"; [ "$left" -ge 1510 ] || { echo "중단: ${left}분만 남아 24시간 관측을 시작할 수 없습니다. 관측 중이 아니면 close를 하고 다시 open 합니다" >&2; return 3; }
  echo "WATCH_READY 남은 시간 ${left}분"; }
case "$STEP" in
  open) [[ $KEY =~ ^ssh-ed25519\ [A-Za-z0-9+/]{68}$ ]] || { echo '중단: KEY에 NB-336이 낸 공개 열쇠 한 줄을 붙입니다' >&2; exit 2; }
    D="$(mktemp -d)"; trap 'rc=$?; rm -rf -- "$D"; echo "종료 코드 $rc"' EXIT; printf '%s\n' "$KEY" > "$D/watch.pub"; "$T" watch "$D/watch.pub"; enough;;
  check) enough;;
  close) state() { SEEN="$(shown)" || { echo '중단: 통로의 상태를 읽지 못했습니다. 닫혔다고 보지 말고 알려 주세요' >&2; return 2; }; printf '%s\n' "$SEEN"; }
    state; [[ $SEEN != 'SCREEN CLOSED'* ]] || { echo WATCH_CLOSED; exit 0; }
    [[ $SEEN = 'WATCH OPEN. '* ]] || { echo '중단: 관측용이 아니라 화면용으로 열려 있습니다. 닫지 않았습니다' >&2; exit 2; }
    read -r ID _ _ MODE < /run/sv-screen/window; [[ $ID =~ ^[0-9a-f]{32}$ && $MODE = watch && $SEEN = *" 창 ${ID:0:8}, "* ]] || { echo '중단: 그사이 창이 바뀌었습니다. 닫지 않았습니다. 다시 붙입니다' >&2; exit 2; }
    # off는 그때 열린 것을 무엇이든 닫는다. expire는 sv-screen의 잠금 안에서 이 번호의 창일 때만 닫고, 새로 열린 다른 창은 그대로 둔다
    sure '관측용 통로 닫기' sv-screen '관측이 끝났거나 시작하지 않습니다. 관측 중에 닫으면 그 관측은 통과하지 못합니다' timeout 120 "$T" expire "$ID" 0
    state; [[ $SEEN = 'SCREEN CLOSED'* || $SEEN != *" 창 ${ID:0:8}, "* ]] || { echo '중단: 닫히지 않았습니다. 알려 주세요' >&2; exit 2; }
    systemctl stop "sv-screen-close-$ID.service" 2>/dev/null || true   # 닫은 창의 시간을 재던 일
    [[ $SEEN = 'SCREEN CLOSED'* ]] || { echo '그사이 새로 열린 다른 창이 있습니다. 그 창은 닫지 않았습니다. 위의 상태를 봅니다'; [[ $SEEN = 'SCREEN OPEN. '* ]] || exit 3; }
    echo WATCH_CLOSED;;
  *) echo '중단: STEP을 고칩니다' >&2; exit 2;;
esac
)
