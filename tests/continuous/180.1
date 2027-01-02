( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<read, swap, check, restore 중 하나>' STATE='<창설 상태 폴더의 절대 경로>'
TENANT='<조직 UUID>' EPOCH='<복구 세대 UUID>' OWNER='<NB-138의 창설 표 계정 이름. read면 none>' BEFORE='<지금 파일의 해시. read와 check면 none>'
SERVICE='<swap이면 DBA의 PGSERVICE, 나머지는 none>' SERVICE_FILE='<swap이면 서비스 파일, 나머지는 none>' PASS_FILE='<swap이면 암호 파일, 나머지는 none>'
filled "$STEP" "$STATE" "$TENANT" "$EPOCH" "$OWNER" "$BEFORE" "$SERVICE" "$SERVICE_FILE" "$PASS_FILE"; files "$STATE/admin.dsn"
case "$STEP" in
  read) [ "$OWNER:$BEFORE" = none:none ];; check) [ "$OWNER" != none ] && [ "$BEFORE" = none ];;
  swap|restore) [ "$OWNER" != none ] && [[ $BEFORE =~ ^[0-9a-f]{64}$ ]];; *) false;;
esac || { echo '중단: STEP에 맞는 칸만 적습니다' >&2; exit 2; }
if [ "$STEP" = swap ]; then files "$SERVICE_FILE" "$PASS_FILE"; else [ "$SERVICE:$SERVICE_FILE:$PASS_FILE" = none:none:none ] || { echo '중단: DBA 접속은 swap에서만 적습니다' >&2; exit 2; }; fi
case "$STEP" in swap|restore)
  names="$(docker ps --format '{{.Names}}')" || { echo '중단: 켜진 컨테이너를 조회하지 못했습니다' >&2; exit 2; }
  ! grep -Exq 'saintvision-(control-plane|worker|observer)|control-plane-approval-only' <<<"$names" || { echo '중단: 켜진 서버가 있습니다' >&2; exit 2; }
  sure "창설 접속 파일을 바꿉니다: $STEP" "$OWNER" "$STATE/admin.dsn" true;;
esac
unset "${!PG@}"; umask 077
PGSERVICEFILE="$SERVICE_FILE" PGPASSFILE="$PASS_FILE" "$PYTHON_BIN" -I -B - "$STEP" "$STATE" "$TENANT" "$EPOCH" "$OWNER" "$BEFORE" "$SERVICE" <<'PY'
import hashlib, os, secrets, stat, subprocess, sys
from pathlib import Path
import psycopg
from psycopg import errors, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
step, state, tenant, epoch, owner, before, service = sys.argv[1:]
state = Path(state); live, new, old = (state / n for n in ("admin.dsn", "admin.dsn.new", "admin.dsn.before-founding"))
def stop(why): raise SystemExit("중단: " + why)
def digest(raw): return hashlib.sha256(raw).hexdigest()
def read(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid or s.st_nlink != 1 or s.st_mode & 0o077: stop("root만 읽는 파일이 아닙니다: " + str(path))
    return path.read_bytes()
def write(path, raw):  # written in full, then placed at once: a cut file would refuse the next try
    part = path.with_name(path.name + ".part-" + secrets.token_hex(6))
    with os.fdopen(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as f: f.write(raw); f.flush(); os.fsync(f.fileno())
    subprocess.run(["mv", "-T", "-n", "--", part, path], check=True)
    if os.path.lexists(part) or read(path) != raw: stop("이미 있거나 놓은 내용이 다릅니다: " + str(path))
def folder():
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
def connect(dsn):
    try: return psycopg.connect(dsn, connect_timeout=5)
    except psycopg.Error as e: stop(f"접속하지 못했습니다 ({type(e).__name__} {e.sqlstate or ''})")
def look(raw):
    with connect(raw.decode().strip()) as c:
        c.read_only = True
        c.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        role, login, db = c.execute("SELECT current_user::text, session_user::text, current_database()::text").fetchone()
        if role != login: stop("접속 계정과 실제 역할이 다릅니다")
        if c.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchall() != [(epoch,)]: stop("복구 세대가 다릅니다")
        if not c.execute("SELECT EXISTS (SELECT 1 FROM inv.nodes WHERE tenant_id=%s)", (tenant,)).fetchone()[0]: stop("그 조직의 노드 등록이 보이지 않습니다")
        c.rollback()
    return role, db
def founding(raw, want_db=None):
    role, db = look(raw)
    if role != owner: stop("창설 표 계정의 접속이 아닙니다: " + role)
    if want_db and db != want_db: stop("다른 DB입니다: " + db)
    with connect(raw.decode().strip()) as c:
        if any(c.execute("SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=current_user").fetchone()): stop("계정의 권한이 너무 큽니다")
        try: c.execute("SELECT 1 FROM sv_transition.operations LIMIT 0")
        except errors.InsufficientPrivilege: stop("창설 기록을 읽지 못합니다")
        c.execute("SELECT 1 FROM inv.node_channels LIMIT 0")
        stats, register, erase, change = c.execute("""SELECT pg_has_role(current_user,'pg_read_all_stats','USAGE'), has_function_privilege(current_user,'inv.register_single_document(uuid,text,uuid,bytea)','EXECUTE'),
            has_table_privilege(current_user,'sv_transition.operations','DELETE'), has_table_privilege(current_user,'sv_transition.fleet_foundings','UPDATE')""").fetchone()
        if not stats or not register: stop("창설에 필요한 권한이 모자랍니다: " + ("접속 조회" if not stats else "문서 등록"))
        if erase or change: stop("창설 기록을 지우거나 고칠 수 있는 계정입니다")
        try: c.execute("DELETE FROM sv_transition.operations WHERE false")
        except errors.InsufficientPrivilege: pass
        else: stop("금지된 명령이 거절되지 않았습니다")
        finally: c.rollback()
    return db
try:
    now = read(live)
    if step == "read":
        role, db = look(now)
        print(f"ADMIN_DSN 계정={role} DB={db} sha256={digest(now)}")
    elif step == "check":
        print(f"FOUNDING_LOGIN_OK 계정={owner} DB={founding(now)} sha256={digest(now)}")
    else:
        if digest(now) != before: stop("지금 파일의 해시가 적은 값과 다릅니다. 바꾸지 않았습니다")
        if (state / "private-state.json").exists(): stop("창설이 이미 시작됐습니다. 접속 파일을 바꾸지 않습니다")
        if step == "swap":
            parts = conninfo_to_dict(now.decode().strip())
            if "service" in parts or not parts.get("dbname"): stop("지금 파일이 DB 이름을 직접 적은 접속이 아닙니다")
            if parts.get("user") == owner: stop("이미 창설 표 계정입니다. check로 확인하세요")
            _, db = look(now)
            with connect(make_conninfo(service=service)) as dba:
                row = dba.execute("SELECT a.rolpassword IS NOT NULL, a.rolcanlogin, current_database()::text FROM pg_authid a WHERE rolname=%s", (owner,)).fetchone()
                if not row or not row[1]: stop("창설 표 계정이 없습니다. NB-138을 먼저 마칩니다")
                if row[2] != db: stop("DBA 접속의 DB가 다릅니다: " + row[2])
                if not os.path.lexists(new):
                    if row[0]: stop("그 계정에 이미 암호가 있습니다. 다른 곳에서 쓰는지 확인하세요")
                    parts.pop("passfile", None); parts.update(user=owner, password=secrets.token_urlsafe(32))
                    write(new, make_conninfo("", **parts).encode() + b"\n"); folder()
                fresh = read(new); made = conninfo_to_dict(fresh.decode().strip())
                if made.get("user") != owner or {k: made.get(k) for k in ("host", "port", "dbname")} != {k: parts.get(k) for k in ("host", "port", "dbname")}: stop("남아 있는 admin.dsn.new가 이 작업의 것이 아닙니다")
                hidden = dba.pgconn.encrypt_password(made["password"].encode(), owner.encode(), b"scram-sha-256").decode()
                for line in ("log_statement='none'", "log_min_error_statement='panic'", "log_min_duration_statement=-1"): dba.execute("SET LOCAL " + line)
                dba.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(owner), sql.Literal(hidden)))
            founding(fresh, db)
            if not os.path.lexists(old): write(old, now); folder()
            elif read(old) != now: stop("앞에서 남긴 다른 백업이 있습니다: " + str(old))
            if read(live) != now: stop("확인하는 동안 파일이 바뀌었습니다")
            os.replace(new, live); folder()
            now = read(live); print(f"FOUNDING_LOGIN_OK 계정={owner} DB={founding(now, db)} sha256={digest(now)}")
        else:
            back = read(old); role, db = look(back)
            if not os.path.lexists(new): write(new, now)
            elif read(new) != now: stop("남은 admin.dsn.new가 있습니다. 먼저 확인하세요")
            part = state / ("admin.dsn.back-" + secrets.token_hex(6)); write(part, back)
            os.replace(part, live); folder()
            print(f"ADMIN_DSN_RESTORED 계정={role} DB={db} sha256={digest(read(live))}")
except psycopg.Error as e: stop(f"DB 명령이 거절됐습니다 ({type(e).__name__} {e.sqlstate or ''})")
PY
)
