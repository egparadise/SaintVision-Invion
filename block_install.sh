filled() { local a; for a; do case "$a" in "") echo "중단: 빈 값이 있습니다" >&2; return 2;; *"<"*">"*) echo "중단: 채우지 않은 값: $a" >&2; return 2;; esac; done; }
start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
files() { local f; filled "$@" || return; for f; do [[ $f = /* && -f $f && ! -L $f ]] || { echo "중단: 절대 경로의 파일이 아닙니다: $f" >&2; return 2; }; done; }
( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
ROLE='<endpoint, observe, backup, gate, close, s14-check, s14-install, release 중 하나>'
TOOLS='<root 소유의 후보 tools 폴더>'
PY='<승인된 Python의 절대 경로>'
SSH_USER='<PC5가 이 PC에 접속할 때 쓰는 기존 계정. 접속 관문을 쓰면 none>'
STATE='<gate와 close면 창설 상태 폴더의 절대 경로. 나머지는 none>'
T=/etc/saintvision/node-transition-approval; HOME_DIR=/opt/saintvision
TREE="${TOOLS%/*}"; AT="env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8"; ARGS='""'
LIB="env -i HOME=/root PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$TREE/tools:$TREE/deploy/lan:$TREE/services/control-plane/src:$TREE/src:$TREE/contracts/proposed/fleet5-node-ca-r3 $PY -B"; PIN=''
case "$ROLE" in
  endpoint) NAME=layout-endpoint; TOOL="$TOOLS/node_layout_endpoint.py"; LINE="exec /usr/bin/$AT PYTHONPATH=$TREE/tools:$TREE/deploy/lan $PY -B $TOOL";;
  gate) NAME=layout-gate; TOOL="$TOOLS/node_layout_gate.py"; LINE="exec /usr/bin/$AT $PY -I -B $TOOL";;
  observe|close) NAME="s12-$ROLE"; TOOL="$TREE/fieldtrial/s12.py"; LINE="[ \$# -eq 0 ] || exit 1; cd $TREE && exec /usr/bin/$LIB $TOOL $ROLE"; PIN=f9605991db1ce5bd6f73d5794fe2d11612fdef64467911cc1ec61a1a632c627b;;
  s14-check|s14-install) NAME="$ROLE"; TOOL="$TREE/fieldtrial/s14.py"; LINE="[ \$# -eq 3 ] || exit 1; cd $TREE && exec /usr/bin/$LIB $TOOL ${ROLE#s14-} \"\$@\""; ARGS=''; PIN=e245f42ec656e30d15a346313ff6b35145ed51aa0e5b888cabd01f2d97ced5cf;;
  release) NAME=first-release-endpoint; TOOL="$TOOLS/first_release_relay.py"; LINE="[ \$# -eq 2 ] || exit 1; cd $TREE && exec /usr/bin/$LIB $TOOL \"\$@\""; ARGS='';;
  backup) NAME=founding-backup-endpoint; TOOL="$TOOLS/node_founding_backup.py"; LINE="export PGSERVICEFILE=/root/sv-backup-db/service.conf PGPASSFILE=/root/sv-backup-db/pass; exec $PY -EsB $TOOL \"\$@\""; ARGS='';;
  *) echo '중단: ROLE에는 표에 있는 것 하나만 적습니다' >&2; exit 2;;
esac
case "$ROLE" in gate|close) [[ $STATE = /* && -d $STATE ]] && files "$STATE/admin.dsn";; *) [ "$STATE" = none ] || { echo '중단: 이 ROLE에는 STATE를 적지 않습니다' >&2; exit 2; };; esac
files "$TOOL"; [ -z "$PIN" ] || [ "$(sha256sum <"$TOOL")" = "$PIN  -" ] || { echo "중단: 검토된 파일과 다릅니다: $TOOL" >&2; exit 2; }
[ "$SSH_USER" = none ] || { [[ $SSH_USER =~ ^[a-z_][a-z0-9_-]*$ ]] && [ "$SSH_USER" != root ] && id -u "$SSH_USER" >/dev/null || { echo '중단: SSH_USER는 이 PC에 있는 일반 계정이어야 합니다' >&2; exit 2; }; }
[[ $PY =~ ^/[A-Za-z0-9/._-]+$ && -x $PY && $TOOLS =~ ^/[A-Za-z0-9/._-]+$ ]] || { echo '중단: PY나 TOOLS를 고치세요' >&2; exit 2; }
owned() { local p="$1"; while :; do [ "$(stat -c %u -- "$p")" = 0 ] && [ $(( 8#$(stat -c %a -- "$p") & 8#022 )) = 0 ] || { echo "중단: root만 바꿀 수 있는 경로가 아닙니다: $p" >&2; return 2; }; [ "$p" != / ] || return 0; p="$(dirname -- "$p")"; done; }
owned "$TOOL"; owned "$(dirname -- "$PY")"; owned "$(readlink -f -- "$PY")"; owned "$T"; [ "$ROLE" != endpoint ] || { files "$TREE/deploy/lan/peer_policy_phase.py" && owned "$TREE/deploy/lan/peer_policy_phase.py"; }; [[ $ROLE != s14-* ]] || owned /opt/saintvision/normal/deploy/lan/worker_leaf_rotation.py
[ -d "$HOME_DIR" ] || install -d -o root -g root -m 0755 -- "$HOME_DIR"; owned "$HOME_DIR"
ENTRY="$HOME_DIR/$NAME"; RULE="/etc/sudoers.d/saintvision-$NAME"; MORE=()
if [ "$ROLE" = s14-install ]; then
  [ "$TOOLS $PY" = '/opt/saintvision/repo/tools /opt/saintvision/venv/bin/python' ] || { echo '중단: 접속 관문이 쓰는 TOOLS나 PY와 다릅니다' >&2; exit 2; }
  STEP="$TREE/fieldtrial/renewal_step.py"; files "$STEP" "$TOOLS/renewal_endpoint.py"; owned "$STEP"; owned "$TOOLS/renewal_endpoint.py"
  [ "$(sha256sum <"$STEP")" = 'e9ccef758b504c90dfe06f03edb25e9894a9c90b8645426d4044738f3121c3fe  -' ] || { echo '중단: renewal_step.py가 승인된 파일과 다릅니다' >&2; exit 2; }
  CUT="$TREE/fieldtrial/cut_stop.py"; files "$CUT"; owned "$CUT"
  [ "$(sha256sum <"$CUT")" = 'f5bf98ecd4ca65419cd7c243ef32660a9493c52f597b9ef811df5b5f1e9ca455  -' ] || { echo '중단: cut_stop.py가 승인된 파일과 다릅니다' >&2; exit 2; }
  MORE=("$HOME_DIR/renewal-endpoint" "$HOME_DIR/renewal-step"); ALL="${LIB/PYTHONPATH=/PYTHONPATH=$TREE:}"
fi
if [ "$ROLE" = s14-check ]; then
  [ "$TOOLS $PY" = '/opt/saintvision/repo/tools /opt/saintvision/venv/bin/python' ] || { echo '중단: 접속 관문이 쓰는 TOOLS나 PY와 다릅니다' >&2; exit 2; }
  LEFT="$TREE/fieldtrial/departure_note.py"; files "$LEFT"; owned "$LEFT"
  [ "$(sha256sum <"$LEFT")" = '5e80e6030a34af48939268305ef03ca13e8edec227f9d5935386dad686dd6f68  -' ] || { echo '중단: departure_note.py가 승인된 파일과 다릅니다' >&2; exit 2; }
fi
place() { local s; s="$(sha256sum <"$1")" && sync -- "$1" && mv -T -n -- "$1" "$2" && [ ! -e "$1" ] && [ "$(sha256sum <"$2")" = "$s" ] && sync -- "$(dirname -- "$2")" || { echo "중단: 파일을 제자리에 놓지 못했습니다: $2" >&2; return 1; }; } # 다 쓴 파일만 한 번에 놓음
TMP="$(mktemp -d)"; printf '#!/bin/sh\n%s\n' "$LINE" >"$TMP/entry"; sh -n "$TMP/entry"
printf '%s ALL=(root) NOPASSWD: %s%s\n' "$SSH_USER" "$ENTRY" "${ARGS:+ $ARGS}" >"$TMP/rule"; visudo -cqf "$TMP/rule" || { echo '중단: sudo 규칙이 맞지 않습니다' >&2; exit 2; }
if [ "$STATE" != none ]; then
  owned "$STATE"; if [ -e "$T/layout-state" ]; then [ "$(cat -- "$T/layout-state")" = "$STATE" ] || { echo '중단: 다른 상태 폴더가 이미 고정돼 있습니다' >&2; exit 2; }
  else N="$(mktemp "$T/layout-state.new-XXXXXX")"; printf '%s\n' "$STATE" >"$N"; place "$N" "$T/layout-state"; fi
fi
if [ "${#MORE[@]}" != 0 ]; then
  printf '#!/bin/sh\ncd %s && exec /usr/bin/%s %s "$@"\n' "$TREE" "$ALL" "$TOOLS/renewal_endpoint.py" >"$TMP/renewal-endpoint"
  printf '#!/bin/sh\n[ $# -eq 5 ] || exit 64\ncd %s && exec /usr/bin/%s %s "$@"\n' "$TREE" "$ALL" "$STEP" >"$TMP/renewal-step"
  for f in renewal-endpoint renewal-step; do sh -n "$TMP/$f"; done
fi
SET=(); for f in "${MORE[@]}"; do SET+=("0755 ${f##*/} $f"); done; SET+=("0755 entry $ENTRY"); [ "$SSH_USER" = none ] || SET+=("0440 rule $RULE")
[ "$SSH_USER" != none ] || { [ ! -e "$RULE" ] && [ ! -L "$RULE" ]; } || { echo "중단: 이미 있습니다: $RULE" >&2; exit 2; }
HAVE=0; for row in "${SET[@]}"; do read -r mode from to <<<"$row"; [ -e "$to" ] || [ -L "$to" ] || continue
  [ ! -L "$to" ] && cmp -s -- "$TMP/$from" "$to" && [ "$(stat -c '%u:%g:%a' -- "$to")" = "0:0:${mode#0}" ] || { echo "중단: 다른 내용이 이미 있습니다: $to" >&2; exit 2; }; HAVE=$((HAVE+1)); done
[ "$HAVE" != "${#SET[@]}" ] || { echo "중단: 이미 있습니다: $ENTRY" >&2; exit 2; }
for row in "${SET[@]}"; do read -r mode from to <<<"$row"; [ ! -e "$to" ] || continue
  N="$(mktemp "$to.new-XXXXXX")"; install -o root -g root -m "$mode" -- "$TMP/$from" "$N"; place "$N" "$to"; done
rm -r -- "$TMP"; [ "${#MORE[@]}" = 0 ] || echo 'RENEWAL_COMMANDS_READY renewal-endpoint renewal-step'
[ "$SSH_USER" = none ] || sudo -l -U "$SSH_USER" | grep -F "$ENTRY" >/dev/null || { echo '중단: 허용한 명령이 보이지 않습니다' >&2; exit 1; }
echo "LAYOUT_COMMAND_READY $ROLE"
)
