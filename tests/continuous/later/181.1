( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<create, check, revoke 중 하나>' DBA='<직접 접속할 DBA 계정 이름>'
filled "$STEP" "$DBA"
case "$STEP" in create|check) DO=create REASON=renew WANT=active WHAT='정지 허가 로그인을 만들고 접속을 시험합니다. 이미 있으면 그대로 다시 시험합니다';;
  revoke) DO=revoke REASON=retire WANT=retired WHAT='정지 허가 로그인을 영구히 거둡니다. 같은 자리에 다시 만들 수 없습니다';; *) echo '중단: STEP은 create, check, revoke 중 하나입니다' >&2; exit 2;; esac
cd "${REPO:?}"; [ "$(git rev-parse HEAD)" = "${APPROVED_SHA:?}" ] && git diff --quiet HEAD -- tools || { echo '중단: 후보 저장소의 커밋이나 tools가 다릅니다' >&2; exit 2; }
TOOL=tools/provision_renewal_login.py; files "$REPO/$TOOL"; F=/etc/saintvision/stop-permit
[ "$STEP" != create ] || [ -e "$F" ] || install -d -o root -g root -m 0700 -- "$F"
[ -d "$F" ] && [ ! -L "$F" ] && [ "$(stat -c %u:%a -- "$F")" = 0:700 ] || { echo "중단: root만 여는 폴더가 아닙니다: $F" >&2; exit 2; }
askdsn; export INV_PROVISION_DSN
"$PYTHON_BIN" -I -B - "$DBA" <<'PY'
import os, sys, psycopg
try:
    with psycopg.connect(os.environ["INV_PROVISION_DSN"], connect_timeout=5) as c:
        now, login, db, top = c.execute("SELECT current_user::text, session_user::text, current_database()::text, rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()
except psycopg.Error as e: raise SystemExit("중단: 접속하지 못했습니다 (" + type(e).__name__ + ")")
if not now == login == sys.argv[1] or not top: raise SystemExit("중단: 적은 DBA의 직접 접속이 아닙니다: " + login + " / " + now)
print("접속", login, db)
PY
call() { "$PYTHON_BIN" -B "$TOOL" "$DO" --dsn-file "$F/worker.dsn" "$@"; }
pick() { "$PYTHON_BIN" -I -c 'import json, sys
r = json.loads(sys.argv[1])
print(*(r[k] for k in sys.argv[2:]))' "$@"; }
plan="$(call --check)"; row="$(pick "$plan" worker state confirm database)"; read -r worker state confirm db <<<"$row"
echo "DB=$db 로그인=$worker 지금 상태=$state"
if [ "$STEP" = check ]; then [ "$state" = active ] || { echo '중단: 로그인이 아직 없습니다. create부터 합니다' >&2; exit 3; }; echo "STOP_LOGIN_READY $worker"; exit 0; fi
sure "$WHAT" "$worker" "$F/worker.dsn" true
done="$(call --apply --confirm "$confirm" --reason "$REASON")"
[ "$(pick "$done" worker state applied)" = "$worker $WANT True" ] || { echo '중단: 결과가 다릅니다. check부터 다시 합니다' >&2; exit 1; }
[ "$STEP" = create ] && echo "STOP_LOGIN_READY $worker" || echo "STOP_LOGIN_RETIRED $worker"
)
