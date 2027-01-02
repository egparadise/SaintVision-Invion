( start || exit
TENANT='<조직 UUID>'
[[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
[ "$(q "SELECT count(*) FROM inv.tenants WHERE tenant_id='$TENANT'")" = 1 ] || { echo '중단: 그 조직이 없습니다' >&2; exit 2; }
[ "$(q "SELECT count(*) FROM public.tenants WHERE tenant_id='$TENANT'")" = 1 ] || { echo '중단: 화면 목록의 조직이 없습니다' >&2; exit 2; }
ROWS="SELECT kind, status, expires_at FROM (SELECT '실행 승인' AS kind, status, expires_at FROM inv.approval_requests WHERE tenant_id='$TENANT' AND status IN ('pending','approved') UNION ALL SELECT '운영 조작 승인', status, expires_at FROM inv.containment_approvals WHERE tenant_id='$TENANT' AND status IN ('pending','approved') UNION ALL SELECT 'Git 작업', phase, expires_at FROM inv.git_operations WHERE tenant_id='$TENANT' AND phase='pending') s"
echo "DB 시각: $(q "SELECT to_char(clock_timestamp() AT TIME ZONE 'Asia/Seoul','YYYY-MM-DD HH24:MI:SS') || ' KST'")"
q "SELECT concat_ws(' | ', kind, status, to_char(expires_at AT TIME ZONE 'Asia/Seoul','YYYY-MM-DD HH24:MI:SS') || ' KST', CASE WHEN expires_at>clock_timestamp() THEN '남음' ELSE '지남' END) FROM ($ROWS) r ORDER BY expires_at"
N="$(q "SELECT count(*) FROM ($ROWS) r WHERE expires_at>clock_timestamp()")"; [[ $N =~ ^[0-9]+$ ]] || { echo '중단: 조회하지 못했습니다' >&2; exit 2; }
echo "APPROVALS_OPEN $N"; [ "$N" = 0 ] || { echo '기한이 남은 승인이 있어 방식을 켤 수 없습니다. 기한까지 기다립니다' >&2; exit 3; }
AFTER_S4="$(q "SELECT to_regclass('sv_transition.operations') IS NOT NULL")" || AFTER_S4=; [[ $AFTER_S4 =~ ^[tf]$ ]] || { echo '중단: S4를 마쳤는지 DB에서 읽지 못했습니다. 로그인 공개키를 확인하지 않았습니다' >&2; exit 2; }
if [ "$AFTER_S4" = t ]; then # 로그인 공개키
  KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' '14f7b602bc20c74ab819ccd55eca6650c9e98503df616f1f4fcea7dfb04724a2' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다. 여기서 멈췄습니다' >&2; exit 2; } # 로그인 공개키
  "$PYTHON_BIN" -I -B "$KEYS" "${REPO:?}" need 72 # 로그인 공개키
fi # 로그인 공개키
)
