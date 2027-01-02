( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STATE=/etc/saintvision/founding-server # NB-256과 NB-180이 쓰는 그 폴더
IMAGES='<정식 이미지 기록 폴더의 절대 경로>'
IMAGES_SHA='<따로 적어 둔 images.json의 SHA-256 64자>'
LOGIN='<NB-138의 창설 표 계정 이름>'
[[ $LOGIN =~ ^[a-z_][a-z0-9_]{0,62}$ ]] || { echo '중단: LOGIN은 계정 이름입니다' >&2; exit 2; }; files "$STATE/private-state.json" "$IMAGES/images.json"; [[ $IMAGES_SHA =~ ^[0-9a-f]{64}$ ]] || { echo '중단: IMAGES_SHA는 소문자 16진수 64자입니다' >&2; exit 2; }
ledger() { "$PYTHON_BIN" -I -B - "$LOGIN" "$STATE" "$@" <<'PY'
import os, stat, subprocess, sys, psycopg
from pathlib import Path
from psycopg.conninfo import conninfo_to_dict
login, state, *tool = sys.argv[1:]; path = Path(state) / "admin.dsn"
HERE = "SELECT (SELECT system_identifier::text FROM pg_control_system()) || ':' || (SELECT oid::text FROM pg_database WHERE datname=current_database())"
ROLE = "SELECT (SELECT string_agg(ledger_operator::text, ' ') FROM sv_transition.installation_authority), (SELECT coalesce(string_agg(m.roleid::regrole::text || CASE WHEN m.admin_option THEN ' ADMIN' ELSE '' END, ' '), '') FROM pg_auth_members m WHERE m.member=r.oid) FROM pg_roles r WHERE rolname=:'login'"
def inside(text): # DB 컨테이너 안의 관리자로 읽기만
    return subprocess.run(["docker", "exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "saintvision-postgres", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-v", "login=" + login, "-U", "postgres", "-d", "saintvision"], input=text, capture_output=True, check=True, timeout=30, text=True).stdout.strip()
try:
    for p, mode in ((path, 0o100600), (path.parent, 0o40700)):
        s = p.lstat()
        if (s.st_mode, s.st_uid) != (mode, 0) or stat.S_ISREG(s.st_mode) and s.st_nlink != 1: raise SystemExit("중단: root만 여는 접속 파일이 아닙니다: " + str(p))
    if path.resolve(strict=True) != path: raise SystemExit("중단: 접속 파일의 경로에 링크가 있습니다: " + str(path))
    for p in path.parent.parents:
        s = p.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid or s.st_mode & 0o022: raise SystemExit("중단: 위의 폴더를 다른 계정이 바꿀 수 있습니다: " + str(p))
    dsn = path.read_text().strip(); part = conninfo_to_dict(dsn)
    if {k: v for k, v in part.items() if k != "password"} != dict(host="127.0.0.1", port="5432", dbname="saintvision", user=login): raise SystemExit("중단: 접속 파일의 대상이나 계정이 다릅니다")
    for k in [k for k in os.environ if k.startswith("PG")]: del os.environ[k]
    with psycopg.connect(dsn, connect_timeout=5) as c:
        now, seen, db, big = c.execute("SELECT current_user::text, session_user::text, current_database()::text, rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()
        mine = c.execute(HERE).fetchone()[0]
    if inside(HERE) != mine: raise SystemExit("중단: 접속한 DB가 saintvision-postgres 컨테이너의 DB가 아닙니다")
    if inside(ROLE) != login + "|pg_read_all_stats": raise SystemExit("중단: NB-138이 창설 기록에 적은 계정이 아니거나 속한 역할이 다릅니다: " + login)
except (OSError, psycopg.Error, subprocess.SubprocessError) as e: raise SystemExit("중단: 접속 파일을 읽거나 접속하지 못했습니다 (" + type(e).__name__ + ")") from None
if not now == seen == login: raise SystemExit("중단: 적은 계정의 직접 접속이 아닙니다: " + seen + " / " + now)
if big: raise SystemExit("중단: 창설 표 계정이 아니라 큰 권한의 계정입니다: " + login)
print("접속", login, db, file=sys.stderr)
os.environ["INV_PROVISION_DSN"] = dsn; os.execv(sys.executable, [sys.executable, "-B", *tool]) # 도구의 환경에만 있음
PY
}
save bindings.json ledger "${REPO:?}/tools/founding_execution.py" --state "$STATE" --images "$IMAGES" --revision "${APPROVED_SHA:?}" --images-sha256 "$IMAGES_SHA" --bindings
echo BINDINGS_READY
)
