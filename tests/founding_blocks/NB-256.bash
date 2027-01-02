( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<state, open, close, record, record-close 가운데 하나>'
OUT='<NB-231의 새 자료 폴더>'
PIN='<NB-231의 data-services.json 승인 SHA256>'
LEDGER='<open일 때 지금까지 정해서 만든 로그인 계정. NB-138 뒤에는 그 창설 표 계정. 여럿이면 한 칸씩. 나머지는 none>'
WHO='<record와 record-close일 때 백업 블록을 붙이는 Linux 계정. 나머지는 none>'
filled "$STEP" "$OUT" "$PIN" "$LEDGER" "$WHO"
[[ $PIN =~ ^[0-9a-f]{64}$ && $OUT = /* ]] && case "$STEP" in state|close) [ "$LEDGER:$WHO" = none:none ];; open) [[ $WHO = none && $LEDGER =~ ^[a-z][a-z0-9_]{0,62}( [a-z][a-z0-9_]{0,62})*$ && " $LEDGER" != *' postgres'* && " $LEDGER" != *' pg_'* && " $LEDGER" != *' inv_'* ]];; record|record-close) [[ $LEDGER = none && $WHO != none ]];; *) false;; esac || { echo '중단: STEP에 맞는 칸만 적습니다' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$STEP" "$OUT" "$PIN" "$LEDGER" "$WHO" <<'PY'
import hashlib, json, os, pwd, re, stat, subprocess, sys
from pathlib import Path
import psycopg
step, out, pin, ledger, who = sys.argv[1:]
HOME, STATE, WHERE = Path("/run/sv-install-db"), Path("/etc/saintvision/founding-server"), dict(host="127.0.0.1", port="5432", dbname="saintvision", user="postgres")

SERVICE = f"[sv_install]\nhost=127.0.0.1\nport=5432\ndbname=saintvision\nuser=postgres\npassfile={HOME}/pass\n"
RECORD = Path("/run/sv-record-db")


def need(ok, why):
    if not ok:
        raise SystemExit("중단: " + why)


def above(path):
    for up in path.parents:
        s = up.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "위의 폴더가 링크이거나 다른 계정이 바꿀 수 있습니다: " + str(up))


def safe(path, folder=False, uid=0, mode=0o40700):
    s = path.lstat()
    need(path.is_absolute() and path.resolve(strict=True) == path and s.st_uid == uid, "정한 계정이 소유한 바른 경로가 아닙니다: " + str(path))
    need(s.st_mode == mode if folder else s.st_mode == 0o100600 and s.st_nlink == 1, "주인만 여는 것이 아닙니다: " + str(path))
    above(path)


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ours(name):
    return {name, "." + name + ".part"}


def bare(folder, mode):
    """An empty folder of root that was cut off before its last mode was set. Nothing else is taken for that."""
    above(folder)
    s = folder.lstat()
    return mode != 0o40700 and (s.st_mode, s.st_uid) == (0o40700, 0) and not any(folder.iterdir())


def make(folder, names, mode=0o40700):
    """A folder that is already there counts only if this block alone could have left what is in it."""
    above(folder)
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
        sync(folder.parent)
    if bare(folder, mode):
        folder.chmod(mode & 0o777)
        sync(folder)
    safe(folder, True, mode=mode)
    need({p.name for p in folder.iterdir()} <= set().union(*map(ours, names)), "모르는 파일이 있습니다. 지우지 말고 알립니다: " + str(folder))


def place(path, data, uid=0):
    """Whole or not at all; the same bytes again change nothing."""
    part = path.with_name("." + path.name + ".part")
    if os.path.lexists(part):
        safe(part, uid=part.lstat().st_uid if part.lstat().st_uid in (0, uid) else 0)
        need(data.startswith(part.read_bytes()), "쓰다 만 파일의 내용이 이 블록의 것이 아닙니다. 지우지 말고 알립니다: " + str(part))
        part.unlink()
    if not os.path.lexists(path):
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
            f.write(data)
            f.flush()
            os.fchown(f.fileno(), uid, -1)
            os.fsync(f.fileno())
        subprocess.run(["mv", "-T", "-n", "--", part, path], check=True)
        need(not os.path.lexists(part), "그사이 다른 파일이 생겼습니다: " + str(path))
    safe(path, uid=uid)
    need(path.read_bytes() == data, "내용이 다른 파일이 이미 있습니다. 지우지 말고 알립니다: " + str(path))
    sync(path.parent)


def docker(*args):
    return subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30, text=True).stdout.strip()


def texts(word):
    if step.startswith("record"):
        return {RECORD / "pass": f"127.0.0.1:5432:saintvision:sv_business:{word}\n".encode()}
    return {HOME / "pass": f"127.0.0.1:5432:saintvision:postgres:{word}\n".encode(), HOME / "service.conf": SERVICE.encode(), HOME / "login": f"postgres\n{word}\n".encode()}


def stored():
    """The approved list of the two data services, and the installer's password in the server.env that belongs to it."""
    home = Path(out)
    safe(home, True)
    for name in ("data-services.json", "server.env"):
        safe(home / name)
    raw = (home / "data-services.json").read_bytes()
    need(hashlib.sha256(raw).hexdigest() == pin, "data-services.json이 승인한 것이 아닙니다")
    doc, lines = json.loads(raw), (home / "server.env").read_text().splitlines()
    pg = doc["postgres"]
    field = {k: [line[len(k) + 1:] for line in lines if line.startswith(k + "=")] for k in ("INV_RELEASE_COMPOSE_PROJECT", "INV_POSTGRES_VOLUME", "POSTGRES_PASSWORD", "INV_BUSINESS_DSN")}
    need(field["INV_RELEASE_COMPOSE_PROJECT"] == [doc["project"]] and field["INV_POSTGRES_VOLUME"] == [pg["volume"]], "server.env가 같은 자료의 것이 아닙니다")
    name, shape = ("INV_BUSINESS_DSN", r"postgresql\+psycopg://sv_business:([0-9a-f]{64})@postgres:5432/saintvision") if step.startswith("record") else ("POSTGRES_PASSWORD", "([0-9a-f]{64})")
    got = [re.fullmatch(shape, v) for v in field[name]]
    need(len(got) == 1 and got[0], "server.env의 암호가 정한 모양이 아닙니다")
    return pg, got[0][1]


def secret():
    """The password of the approved new database's installer or business login, after both ways to it reach the same one."""
    pg, word = stored()
    box = json.loads(docker("inspect", "--type", "container", "saintvision-postgres"))[0]
    volumes = [m.get("Name") for m in box["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"]
    need([box["Id"], box["Image"], volumes, box["State"]["Running"]] == [pg["container"], pg["image"], [pg["volume"]], True], "켜진 DB가 승인한 새 DB가 아닙니다")
    need(box["NetworkSettings"]["Ports"] == {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]}, "DB 포트가 이 PC 안에만 열려 있지 않습니다")
    ask = "SELECT system_identifier::text||':'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()"
    user = "sv_business" if step == "record" else "postgres"
    with psycopg.connect(**{**WHERE, "user": user}, password=word, connect_timeout=5) as c:
        mine = c.execute(ask).fetchone()[0]
        row = c.execute("SELECT session_user::text, current_user::text, rolsuper, rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls, (SELECT coalesce(string_agg(m.roleid::regrole::text || CASE WHEN m.admin_option THEN ' ADMIN' ELSE '' END, ' '), '') FROM pg_auth_members m WHERE m.member=r.oid), current_setting('transaction_read_only'), pg_is_in_recovery() FROM pg_roles r WHERE rolname=current_user").fetchone()
        need(row == ((user, user, True, True, "", "off", False) if user == "postgres" else (user, user, False, False, "inv_app", "off", False)), "정한 계정의 쓰기 접속이 아니거나 권한이 다릅니다: " + user)
        more = dict(c.execute("SELECT rolname::text,rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR EXISTS(SELECT FROM pg_auth_members m WHERE m.member=r.oid AND (m.admin_option OR m.roleid::regrole::text<>ALL(CASE WHEN rolname~'^sv_stop_[0-9a-f]{24}$' THEN ARRAY['inv_kernel','inv_renewal_worker'] ELSE ARRAY['pg_read_all_stats'] END))) FROM pg_roles r WHERE rolcanlogin AND rolname NOT IN ('postgres','sv_runtime','sv_business')").fetchall())
        # Two logins are named by the product itself: NB-181 makes one, and NB-138 one with this database's own number.
        asked = {n for n in more if not (re.fullmatch("sv_stop_[0-9a-f]{24}", n) or ledger != "none" and n == "sv_overlap_operator_" + mine.split(":")[1])}
        need(step == "record" or not any(more.values()) and asked == (set() if ledger == "none" else set(ledger.split())), "정하지 않은 로그인 계정이 있거나, 적은 계정이 없거나, 계정의 권한이 큽니다")
    need(docker("exec", pg["container"], "psql", "-XAtw", "-U", "postgres", "-d", "saintvision", "-c", ask) == mine, "컨테이너 안의 DB와 접속한 DB가 다릅니다")
    return word


def main():
    os.umask(0o077)
    home, files, uid, mode = HOME, [HOME / "service.conf", HOME / "pass", HOME / "login"], 0, 0o40700
    if step.startswith("record"):
        home, files, uid, mode = RECORD, [RECORD / "pass"], pwd.getpwnam(who).pw_uid, 0o40711  # the account reads its own file and changes nothing here
    if step.endswith("close"):
        if os.path.lexists(home) and bare(home, mode):
            home.rmdir()
            sync(home.parent)
        if os.path.lexists(home):
            safe(home, True, mode=mode)
            left = set(home.iterdir())
            parts = {home / ("." + p.name + ".part") for p in files}
            need(left <= {*files} | parts, "모르는 파일이 있습니다. 지우지 말고 알립니다: " + str(home))
            need(not left & parts, "쓰다 만 파일이 남았습니다. 지우지 않았습니다. 같은 값으로 놓는 STEP을 다시 붙여 정답을 본 뒤 닫습니다")
            mine = texts(stored()[1])
            for path in left:
                safe(path, uid=uid)
                need(path.read_bytes() == mine[path], "이 블록이 놓은 내용이 아닙니다. 지우지 말고 알립니다: " + str(path))
            for path in left:
                path.unlink()
            home.rmdir()
            sync(home.parent)
        print("RECORD_DB_CLOSED" if step == "record-close" else "INSTALL_DB_CLOSED")
        return
    if step == "state":
        need(not os.path.lexists(STATE / "private-state.json"), "창설이 이미 시작됐습니다")
        need(not any(os.path.lexists(STATE / n) for n in ("admin.dsn.new", "admin.dsn.before-founding")), "접속 파일을 바꾸는 일이 이미 시작됐습니다")
        safe(STATE, True)
        names, keys = {p.name for p in STATE.iterdir()}, {"control-key.pem", "signer-key.pem", "signer.pub"}
        need(keys | {"public"} <= names, "NB-195의 server가 만든 키와 공개 폴더가 모두 있지 않습니다: " + str(STATE))
        need(names <= keys | {"public"} | ours("admin.dsn"), "모르는 파일이 있습니다. 지우지 말고 알립니다: " + str(STATE))
        safe(STATE / "public", True)
        for name in keys:
            safe(STATE / name)
    word = secret()
    if step != "state":
        make(home, [p.name for p in files], mode)
        for path, data in texts(word).items():
            place(path, data, uid)
        if step == "record":
            print("RECORD_DB_OPEN", who, files[0])
            return
        print("INSTALL_DB_OPEN PGSERVICE=sv_install SERVICE_FILE=%s PASS_FILE=%s LOGIN_FILE=%s" % tuple(files))
        return
    place(STATE / "admin.dsn", (" ".join(f"{k}={v}" for k, v in {**WHERE, "password": word}.items()) + "\n").encode())
    print("ADMIN_DSN_PLACED", STATE, hashlib.sha256((STATE / "admin.dsn").read_bytes()).hexdigest())


try:
    main()
except psycopg.Error as error:
    raise SystemExit("중단: DB에 접속하거나 읽지 못했습니다 (" + type(error).__name__ + ")") from None
except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
