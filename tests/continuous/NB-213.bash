( start || exit
CONTAINER='<운영 PostgreSQL 컨테이너 이름>'
filled "$CONTAINER"; : "${PYTHON_BIN:?}"
ROW="$(docker exec -i -u postgres "$CONTAINER" psql -X -qAt -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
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
