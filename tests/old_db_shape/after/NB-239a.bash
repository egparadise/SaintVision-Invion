( start || exit
STEP='<before 또는 after>'
DB='<DB 컨테이너의 전체 번호 또는 이름>'
DB_NAME='<DB 이름>'
DB_USER='<DB 관리자 이름>'
TENANT='<조직 UUID>'
NODES='<꺼진 노드의 번호. 여러 대면 한 칸 띄움>'
[[ $STEP =~ ^(before|after)$ && $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ && $NODES =~ ^nod_[0-9A-Z]{26}(\ nod_[0-9A-Z]{26})*$ && $DB =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ && $DB_NAME =~ ^[A-Za-z_][A-Za-z0-9_]*$ && $DB_USER =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo '중단: 값의 형식을 고치세요' >&2; exit 2; }
way() { # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄. 새 DB는 그대로 둠
  local s p live; AT=(); s="$(docker inspect --type container --format '{{.Name}}' "$1")" || return 2; [ "$s" != /saintvision-postgres ] || return 0
  s="$(docker exec -u postgres "$1" cat /proc/1/cwd/postmaster.pid)" && mapfile -t p <<<"$s" && [[ ${#p[@]} = 8 && ${p[0]} = 1 && ${p[3]} =~ ^[1-9][0-9]{1,4}$ && ${p[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${p[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다' >&2; return 2; }
  AT=(-h "${p[4]}" -p "${p[3]}")
  live="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$1" psql "${AT[@]}" -XAtw -v ON_ERROR_STOP=1 -U "$2" -d "$3" -c "SELECT pg_read_file('postmaster.pid')")" && [ "$live" = "$s" ] || { echo '중단: 답하는 DB가 이 컨테이너의 DB가 아닙니다' >&2; return 2; }; }
way "$DB" "$DB_USER" "$DB_NAME"
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$DB" psql "${AT[@]}" -U "$DB_USER" -d "$DB_NAME" -X -v ON_ERROR_STOP=1 -Atc "$1"; }
[ "$(timedatectl show -p NTPSynchronized --value)" = yes ] || { echo '중단: PC3의 시각이 맞춰지지 않았습니다' >&2; exit 3; }
[ -z "$(printf '%s\n' $NODES | sort | uniq -d)" ] || { echo '중단: 같은 노드를 두 번 적었습니다' >&2; exit 2; }
SINCE="$(q "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS.US')||'+00'")"; [[ $SINCE =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\ [0-9:.]{15}[+]00$ ]] || exit 2
GONE="$(q "SELECT to_regclass('inv.renewal_departures') IS NOT NULL")"; [[ $GONE =~ ^[tf]$ ]] || exit 2
closed() { [ "$(q "SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'")" = t ] || { echo '중단: 배정이 막혀 있지 않습니다. 비상 정지부터 누릅니다' >&2; exit 3; }; }
enrolled() {
  ROW="$(q "SELECT concat_ws(' ', c.recovery_epoch, c.certificate_sha256) FROM inv.node_channels c JOIN inv.nodes n USING(tenant_id,node_id) JOIN inv.control_epoch e ON e.singleton WHERE c.tenant_id='$TENANT' AND c.node_id='$1' AND c.enabled AND c.recovery_epoch=e.epoch AND n.recovery_epoch=e.epoch AND c.certificate_not_after>clock_timestamp()+interval '11 minutes'")"
  [[ $ROW =~ ^[0-9a-f-]{36}\ [0-9a-f]{64}$ ]] || { echo "중단: 등록이 꺼졌거나, 인증서가 끝났거나, 세대가 다릅니다: $1. 켜지 않습니다" >&2; exit 3; }
  [ "$GONE" = f ] || [ "$(q "SELECT count(*) FROM inv.renewal_departures WHERE tenant='$TENANT' AND removed_node='$1'")" = 0 ] || { echo "중단: 이탈한 노드입니다: $1. 켜지 않습니다" >&2; exit 3; }
}
closed; LINES=''
for n in $NODES; do enrolled "$n"; LINES+="RETURN_ALLOWED $n $TENANT $ROW $(date -u +%FT%TZ)"$'\n'; done
if [ "$STEP" = before ]; then closed; printf '%s' "$LINES"; exit 0; fi
for n in $NODES; do
  BACK=''; for i in $(seq 30); do
    BACK="$(q "SELECT 1 FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id) WHERE c.tenant_id='$TENANT' AND c.node_id='$n' AND n.status='online' AND n.observed_certificate=c.certificate_sha256 AND n.observed_version=c.version AND abs(n.clock_skew_seconds)<=5 AND n.probe_started_at>'$SINCE'::timestamptz AND n.heartbeat_at>'$SINCE'::timestamptz AND n.heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()")"
    [ "$BACK" != 1 ] || break; sleep 2; done
  [ "$BACK" = 1 ] || { echo "중단: 새 신호가 오지 않습니다: $n. 다시 켜지 말고 상태 미확인으로 알립니다" >&2; exit 3; }
done
closed; for n in $NODES; do enrolled "$n"; done
for n in $NODES; do echo "NODE_BACK $n"; done
)
