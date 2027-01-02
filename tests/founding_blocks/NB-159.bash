( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STATE='<창설에 쓴 상태 폴더의 절대 경로>'
IMAGES='<정식 이미지 기록 폴더의 절대 경로>'
IMAGES_SHA='<따로 적어 둔 images.json의 SHA-256 64자>'
LOGIN='<NB-138의 창설 표 계정 이름>'
filled "$LOGIN"; files "$STATE/private-state.json" "$IMAGES/images.json"; [[ $IMAGES_SHA =~ ^[0-9a-f]{64}$ ]] || { echo '중단: IMAGES_SHA는 소문자 16진수 64자입니다' >&2; exit 2; }
askdsn; export INV_PROVISION_DSN
"$PYTHON_BIN" -I -B - "$LOGIN" <<'PY'
import os, sys, psycopg
try:
    with psycopg.connect(os.environ["INV_PROVISION_DSN"], connect_timeout=5) as c:
        now, login, db, big = c.execute("SELECT current_user::text, session_user::text, current_database()::text, rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
except psycopg.Error as e: raise SystemExit("중단: 접속하지 못했습니다 (" + type(e).__name__ + ")")
if not now == login == sys.argv[1]: raise SystemExit("중단: 적은 계정의 직접 접속이 아닙니다: " + login + " / " + now)
if big: raise SystemExit("중단: 창설 표 계정이 아니라 큰 권한의 계정입니다: " + login)
print("접속", login, db)
PY
save bindings.json "$PYTHON_BIN" -B "${REPO:?}/tools/founding_execution.py" --state "$STATE" --images "$IMAGES" --revision "${APPROVED_SHA:?}" --images-sha256 "$IMAGES_SHA" --bindings
echo BINDINGS_READY
)
