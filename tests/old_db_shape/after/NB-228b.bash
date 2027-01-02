( start || exit
DB='<DB 컨테이너의 전체 번호 또는 이름>'
DB_NAME='<DB 이름>'
DB_USER='<DB 관리자 이름>'
TENANT='<조직 UUID>'
NODES='<멈출 노드의 번호. 여러 대면 한 칸 띄움>'
[[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ && $NODES =~ ^nod_[0-9A-Z]{26}(\ nod_[0-9A-Z]{26})*$ && $DB =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ && $DB_NAME =~ ^[A-Za-z_][A-Za-z0-9_]*$ && $DB_USER =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo '중단: 값의 형식을 고치세요' >&2; exit 2; }
way() { # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄. 새 DB는 그대로 둠
  local s p live; AT=(); s="$(docker inspect --type container --format '{{.Name}}' "$1")" || return 2; [ "$s" != /saintvision-postgres ] || return 0
  s="$(docker exec -u postgres "$1" cat /proc/1/cwd/postmaster.pid)" && mapfile -t p <<<"$s" && [[ ${#p[@]} = 8 && ${p[0]} = 1 && ${p[3]} =~ ^[1-9][0-9]{1,4}$ && ${p[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${p[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다' >&2; return 2; }
  AT=(-h "${p[4]}" -p "${p[3]}")
  live="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$1" psql "${AT[@]}" -XAtw -v ON_ERROR_STOP=1 -U "$2" -d "$3" -c "SELECT pg_read_file('postmaster.pid')")" && [ "$live" = "$s" ] || { echo '중단: 답하는 DB가 이 컨테이너의 DB가 아닙니다' >&2; return 2; }; }
way "$DB" "$DB_USER" "$DB_NAME"
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$DB" psql "${AT[@]}" -U "$DB_USER" -d "$DB_NAME" -X -v ON_ERROR_STOP=1 -Atc "$1"; }
HAS="$(q "SELECT to_regclass('inv.execution_sessions') IS NOT NULL")"; [[ $HAS =~ ^[tf]$ ]] || { echo '중단: DB를 읽지 못했습니다' >&2; exit 2; }
LEFT=0
for n in $NODES; do
  W="tenant_id='$TENANT' AND node_id='$n'"; S=0
  [ "$(q "SELECT count(*) FROM inv.nodes WHERE $W")" = 1 ] || { echo "중단: 등록되지 않은 노드입니다: $n" >&2; exit 2; }
  [ "$HAS" = f ] || S="(SELECT count(*) FROM inv.execution_sessions WHERE $W AND node_state<>'stopped')"
  ROW="$(q "SELECT concat_ws(' ', (SELECT count(*) FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id) WHERE l.released_at IS NULL AND r.tenant_id='$TENANT' AND r.node_id='$n'), (SELECT count(*) FROM inv.execution_deliveries WHERE $W AND phase<>'stopped'), $S)")"
  [[ $ROW =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || { echo '중단: 건수를 읽지 못했습니다' >&2; exit 2; }
  echo "${n: -6} 반납하지 않은 예약, 끝나지 않은 전달, 끝나지 않은 작업 창: $ROW, 마지막 신호 $(q "SELECT coalesce(to_char(heartbeat_at AT TIME ZONE 'Asia/Seoul','MM-DD HH24:MI:SS'),'없음') FROM inv.nodes WHERE $W")"
  [ "$ROW" = '0 0 0' ] || LEFT=1
done
[ "$LEFT" = 0 ] || { echo '중단: 진행 중이거나 결과를 기다리는 일이 있습니다. 노드를 멈추지 않고 알립니다' >&2; exit 3; }
echo "NODE_WORK_NONE $(date -u +%FT%TZ)"
)
