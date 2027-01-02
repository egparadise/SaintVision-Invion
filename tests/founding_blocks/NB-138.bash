( start || exit
SERVICE='<원본 DB의 PGSERVICE>' SERVICE_FILE='<서비스 파일>' PASS_FILE='<암호 파일>'
OWNER='<창설 표 계정 이름>'
filled "$SERVICE" "$OWNER"; files "$SERVICE_FILE" "$PASS_FILE"
[[ $OWNER =~ ^[a-z][a-z0-9_]{0,62}$ && $OWNER != postgres && $OWNER != pg_* && $OWNER != inv_* ]] || { echo '중단: 계정 이름을 쓸 수 없습니다' >&2; exit 2; }
cd "${REPO:?}"; [ "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}" ] || { echo '중단: 후보 저장소의 커밋이 다릅니다' >&2; exit 2; }
echo '{{C19_INSTALL_GUARDS_SHA256}}  tools/install_transition_guards.py' | sha256sum -c
names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
! grep -Exq 'saintvision-(control-plane|worker|observer)' <<<"$names" || { echo '중단: 켜진 서버가 있습니다' >&2; exit 2; }
unset "${!PG@}"; export PGSERVICE="$SERVICE" PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE"
ask() { psql -X -qAt -v ON_ERROR_STOP=1 -v owner="$OWNER"; }
state="$(ask <<'SQL'
SELECT concat_ws('|', current_database(), (SELECT string_agg(version_num,',') FROM public.alembic_version),
 CASE WHEN to_regnamespace('sv_transition') IS NULL THEN 'absent' ELSE 'installed' END,
 (SELECT count(*) FROM pg_roles WHERE rolname=:'owner'),
 (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()))
SQL
)"
IFS='|' read -r db rev schema role others <<<"$state"
echo "DB=$db 판=$rev 창설표=$schema 계정=$role 다른접속=$others"
[ "$rev" = 0091_single_operator_approval ] && [ "$others" = 0 ] || { echo '중단: DB 판이 0091이 아니거나 다른 접속이 있습니다' >&2; exit 2; }
[ "$schema" = absent ] || { echo '중단: 창설 표가 이미 있습니다. 다시 설치하지 않습니다. 앞의 결과를 확인하세요' >&2; exit 2; }
sure '창설 표와 보호 장치를 설치합니다' "$db" "창설 표 계정 $OWNER" true
[ "$role" = 1 ] || ask <<'SQL'
CREATE ROLE :"owner" LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
SQL
ask <<'SQL'
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', current_database(), :'owner') \gexec
SQL
run "$PYTHON_BIN" tools/install_transition_guards.py install --ledger-owner "$OWNER" || { echo '다음에 할 일: 다시 붙이지 않습니다. 서버를 켜지 말고 총괄에게 알립니다. 돌아갈 때는 rollback-01b.md로 S4 직전 백업까지 갑니다' >&2; exit 3; }
result="$(ask <<'SQL'
SELECT concat_ws('|', (SELECT count(*) FROM sv_transition.installation_authority WHERE ledger_operator=:'owner'),
 has_database_privilege(:'owner', current_database(), 'CREATE'), to_regprocedure('sv_transition.renewal_departure_read(uuid,uuid,text)') IS NOT NULL)
SQL
)"
[ "$result" = '1|f|t' ] || { echo "중단: 설치 결과가 다릅니다: $result" >&2; exit 2; }
echo FOUNDING_TABLES_INSTALLED
)
