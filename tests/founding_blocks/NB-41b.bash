installlogin() { usedb install || return 2; local rc=0; "${PYTHON_BIN:?}" -I -B - "$1" <<'PY' || rc=2
import json, os, stat, sys
import psycopg
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def read(path, private=True):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        s = os.fstat(f.fileno()); need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1 and (s.st_mode & 0o7777 == 0o600 if private else not s.st_mode & 0o022), "소유자나 권한이 다른 파일입니다: " + path)
        return f.read().decode()
ASK = "SELECT (SELECT system_identifier::text FROM pg_control_system()), d.oid::text, (SELECT pg_get_userbyid(nspowner)::text FROM pg_namespace WHERE nspname='sv_transition') FROM pg_database d WHERE datname=current_database()"
try:
    need(read("/run/sv-install-db/login") == "postgres\n" + read("/run/sv-install-db/pass").rsplit(":", 1)[1], "login 파일이 확인한 접속 파일과 다릅니다. NB-256을 close, open으로 다시 붙입니다")
    saved = json.loads(read(sys.argv[1] + "/private-state.json", False))["adminDSN"]
    with psycopg.connect(os.environ["INV_PROVISION_DSN"], connect_timeout=5) as c: mine = c.execute(ASK).fetchone()
    with psycopg.connect(saved, connect_timeout=5) as c: need(c.execute(ASK).fetchone() == mine, "state 폴더가 가리키는 DB가 확인한 DB와 다릅니다")
    need(mine[2] == "postgres", "창설 스키마 sv_transition의 주인이 설치 계정이 아닙니다")
except FileNotFoundError as e: raise SystemExit("중단: 파일이 없습니다: " + str(e.filename)) from None
except psycopg.Error as e: raise SystemExit("중단: DB에 접속하거나 읽지 못했습니다 (" + type(e).__name__ + ")") from None
except (OSError, ValueError, KeyError, IndexError, TypeError) as e: raise SystemExit("중단: 접속 파일이나 state 폴더를 읽지 못했습니다 (" + type(e).__name__ + ")") from None
print("INSTALL_LOGIN_OK")
PY
  unset INV_PROVISION_DSN; return $rc; } # 암호는 파일에만 있고 인자, 환경, 화면에 나오지 않음
unset LIVE; GONE='<꺼진 것을 본 노드 ID>'
if [ "$(id -u)" = 0 ] && [[ $GONE =~ ^nod_[0-9A-HJKMNP-TV-Z]{26}$ ]] && [[ ${STATE-} = /* ]] && installlogin "$STATE"; then LIVE=(--installation-login /run/sv-install-db/login --stopped-node "$GONE"); echo "STOPPED_NODE $GONE"; else echo '중단: 위의 까닭을 먼저 보세요. 까닭이 없으면 root 셸, NB-T2의 STATE, 노드 ID를 고쳐 다시 붙이세요' >&2; fi
