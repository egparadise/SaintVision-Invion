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
  close) SEEN="$(shown)" || { echo '중단: 통로의 상태를 읽지 못했습니다. 바꾸지 않았습니다. 화면과 관측이 모두 끝났는지 본 뒤 sudo sv-screen off를 합니다' >&2; exit 2; }
    printf '%s\n' "$SEEN"; [[ $SEEN != 'SCREEN CLOSED'* ]] || exit 0
    [[ $SEEN = 'WATCH OPEN. '* ]] || { echo '중단: 관측용이 아니라 화면용으로 열려 있습니다. 닫지 않았습니다' >&2; exit 2; }
    sure '관측용 통로 닫기' sv-screen '관측이 끝났거나 시작하지 않습니다. 관측 중에 닫으면 그 관측은 통과하지 못합니다' "$T" off;;
  *) echo '중단: STEP을 고칩니다' >&2; exit 2;;
esac
)
