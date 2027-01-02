( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>'
filled "$CONTAINER"; : "${PYTHON_BIN:?}"
way() { # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄. 새 DB는 그대로 둠
  local s p live; AT=(); s="$(docker inspect --type container --format '{{.Name}}' "$1")" || return 2; [ "$s" != /saintvision-postgres ] || return 0
  s="$(docker exec -u postgres "$1" cat /proc/1/cwd/postmaster.pid)" && mapfile -t p <<<"$s" && [[ ${#p[@]} = 8 && ${p[0]} = 1 && ${p[3]} =~ ^[1-9][0-9]{1,4}$ && ${p[4]} =~ ^/[A-Za-z0-9._/-]+$ && ${p[7]} =~ ^ready\ *$ ]] || { echo '중단: 옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다' >&2; return 2; }
  AT=(-h "${p[4]}" -p "${p[3]}")
  live="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$1" psql "${AT[@]}" -XAtw -v ON_ERROR_STOP=1 -U "$2" -d "$3" -c "SELECT pg_read_file('postmaster.pid')")" && [ "$live" = "$s" ] || { echo '중단: 답하는 DB가 이 컨테이너의 DB가 아닙니다' >&2; return 2; }; }
way "$CONTAINER" postgres postgres
ROW="$(docker exec -i -u postgres "$CONTAINER" psql "${AT[@]}" -X -qAt -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
SELECT json_build_object('bytes', wal_bytes::bigint, 'seconds', extract(epoch FROM clock_timestamp()-stats_reset), 'reset', to_char(stats_reset AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
  'started', to_char(pg_postmaster_start_time() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'), 'cluster', (SELECT sum(pg_database_size(oid)) FROM pg_database)) FROM pg_stat_wal;
SQL
)" || { echo '중단: 통계를 읽지 못했습니다' >&2; exit 2; }
"$PYTHON_BIN" -I - "$ROW" <<'PY'
import json, sys
row = json.loads(sys.argv[1]); hours = (row["seconds"] or 0) / 3600; gib = 1024 ** 3
print(f"통계 시작 {row['reset']} 지난 시간 {hours:.1f} DB 시작 {row['started']} DB 크기 {row['cluster'] / gib:.2f}GiB 쌓인 WAL {row['bytes'] / gib:.2f}GiB")
if hours < 60 / 3600:
    print(f"WAL_STATS_SHORT {24 - hours:.1f}시간 더 기다려야 합니다", file=sys.stderr); raise SystemExit(3)
print(f"WAL_STATS_OK 하루 평균 {row['bytes'] / hours * 24 / gib:.2f}GiB")
PY
)
