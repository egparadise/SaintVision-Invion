( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
BAD=(); N=0; IDS="$(docker ps -aq --no-trunc)" || { echo '중단: 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
for id in $IDS; do
  ROW="$(docker inspect --format '{{.Path}}|{{.State.Status}}|{{.HostConfig.RestartPolicy.Name}}|{{.Name}}' "$id")" || { echo "중단: 컨테이너를 읽지 못했습니다: $id" >&2; exit 2; }
  IFS='|' read -r PROGRAM STATUS POLICY NAME <<<"$ROW"; [ "${PROGRAM##*/}" = inv-node ] || continue; N=$((N+1))
  case "$STATUS" in exited|created|dead) ;; *) BAD+=("켜져 있는 노드 컨테이너: $NAME ($STATUS)");; esac
  case "$POLICY" in no|'') ;; *) BAD+=("자동 시작이 켜진 노드 컨테이너: $NAME ($POLICY)");; esac
done
if pgrep -x inv-node >/dev/null; then BAD+=('노드 프로그램이 돌고 있음'); fi
UNITS="$(systemctl list-unit-files --type=service,timer --no-legend --plain | awk '$2 ~ /^enabled/ {print $1}')"; [ -n "$UNITS" ] || { echo '중단: 자동 시작 목록을 읽지 못했습니다' >&2; exit 2; }
for u in $UNITS; do case "$u" in *@.*) continue;; esac
  TEXT="$(systemctl cat -- "$u" 2>/dev/null || true)"; if grep -Eq 'inv-node|node_host_boot|start-node\.sh' <<<"$TEXT"; then BAD+=("자동 시작이 켜진 서비스: $u"); fi; done
if systemctl is-active --quiet saintvision-node.service; then BAD+=('saintvision-node.service가 켜져 있음'); fi
[ "${#BAD[@]}" = 0 ] || { printf '  %s\n' "${BAD[@]}" >&2; echo '중단: 옛 노드가 꺼지지 않았거나 스스로 다시 켜질 수 있습니다' >&2; exit 3; }
echo "OLD_NODES_OFF $N $(date -u +%FT%TZ)"
)
