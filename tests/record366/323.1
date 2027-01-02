( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<old, new, close-old, close-new 가운데 하나>'
DB='<old일 때 NB-230에 적는 옛 DB의 전체 번호 64자. 나머지는 none>'
DB_NAME='<old일 때 NB-230에 적는 옛 DB 이름. 나머지는 none>'
OUT='<new일 때 NB-231의 새 자료 폴더. 나머지는 none>'
PIN='<new일 때 NB-231이 낸 data-services.json의 SHA256. 나머지는 none>'
filled "$STEP" "$DB" "$DB_NAME" "$OUT" "$PIN"
case "$STEP" in old) [[ $DB =~ ^[0-9a-f]{64}$ && $DB_NAME =~ ^[A-Za-z_][A-Za-z0-9_]*$ && "$OUT $PIN" = 'none none' ]];; new) [[ "$DB $DB_NAME" = 'none none' && $OUT = /* && $PIN =~ ^[0-9a-f]{64}$ ]];; close-old|close-new) [ "$DB $DB_NAME $OUT $PIN" = 'none none none none' ];; *) false;; esac || { echo '중단: STEP에 맞는 칸만 적습니다' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$STEP" "$DB" "$DB_NAME" "$OUT" "$PIN" <<'PY'
import hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path


def need(ok, why):
    if not ok:
        raise SystemExit("중단: " + why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def above(path):
    need(path.is_absolute() and ".." not in path.parts, "절대 경로가 아닙니다: " + str(path))
    for up in path.parents:
        s = up.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, "위의 폴더가 링크이거나 다른 계정이 바꿀 수 있습니다: " + str(up))


def safe(path, folder=False, mode=None, uid=0):
    above(path)
    s = path.lstat()
    want = mode or (0o40700 if folder else 0o100600)
    need((s.st_mode, s.st_uid) == (want, uid) and (folder or s.st_nlink == 1), "소유자나 권한이 정한 것과 다릅니다. 고치지 말고 알립니다: " + str(path))


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def make(folder, names=None):
    """A folder that is already there is used only as it is. With names, nothing else may be in it."""
    above(folder)
    if not os.path.lexists(folder):
        folder.mkdir(mode=0o700)
        sync(folder.parent)
    safe(folder, True)
    if names is not None:
        more = {p.name for p in folder.iterdir()} - set(names)
        need(not more, "모르는 것이 있습니다. 지우지 말고 알립니다: " + str(folder / min(more, default="")))


def agree(files, mode=0o100600):
    """Look at every place first, so that a refusal changes nothing."""
    for path, data in files.items():
        if os.path.lexists(path):
            safe(path, mode=mode)
            need(path.read_bytes() == data, "내용이 다른 파일이 이미 있습니다. 지우지 말고 알립니다: " + str(path))


def place(files, mode=0o100600):
    """The file gets its name only when it is whole, and never over another one. A cut leaves nothing behind."""
    agree(files, mode)
    for path, data in files.items():
        if not os.path.lexists(path):
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=parent)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fchmod(fd, stat.S_IMODE(mode))
                    os.fsync(fd)
                    # With dst_dir_fd Python calls linkat and follows the link to the open file.
                    os.link(f"/proc/self/fd/{fd}", path.name, dst_dir_fd=parent, follow_symlinks=True)
            finally:
                os.close(parent)
        agree({path: data}, mode)
        sync(path.parent)


def take(path, limit, pin=None):
    """Read a carried file once. Only the bytes that were checked are used afterwards."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        need(stat.S_ISREG(os.fstat(fd).st_mode), "보통 파일이 아닙니다: " + str(path))
        data = f.read(limit + 1)
    need(0 < len(data) <= limit, "비었거나 너무 큰 파일입니다: " + str(path))
    need(pin is None or sha(data) == pin, "해시가 승인한 값과 다릅니다: " + str(path))
    return data


def docker(*args, text=None):
    done = subprocess.run(["docker", *args], input=text, stdin=subprocess.DEVNULL if text is None else None, capture_output=True, timeout=60, text=True)
    need(done.returncode == 0, "Docker가 대답하지 않거나 없는 대상입니다: " + " ".join(args[:2]))
    return done.stdout.strip()


def say(**values):
    for k, v in values.items():
        print(f"{k}='{v}'")

import getpass
import psycopg

step, box_id, name, out, pin = sys.argv[1:]
which = step.removeprefix("close-")
TOP = Path("/run/sv-move-db")
HOME, RECORD = TOP / which, TOP / (which + ".json")
SEEN = "SELECT pg_read_file('postmaster.pid')"
ASK = "SELECT system_identifier::text||':'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()"


def texts(port, db, word):
    escaped = word.replace("\\", "\\\\").replace(":", "\\:")
    return {HOME / "service": f"[move]\nhost=127.0.0.1\nport={port}\ndbname={db}\nuser=postgres\n".encode(), HOME / "pass": f"127.0.0.1:{port}:{db}:postgres:{escaped}\n".encode()}


def way(box):
    """Which folder, port and socket the old database uses, from the record its first process keeps."""
    mark = docker("exec", "-u", "postgres", box, "cat", "/proc/1/cwd/postmaster.pid")
    row = mark.split("\n")
    need(len(row) == 8 and row[0] == "1" and re.fullmatch("[1-9][0-9]{1,4}", row[3]) and re.fullmatch("/[A-Za-z0-9._/-]+", row[4]) and row[7] == "ready", "옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다")
    return mark, row[3], ["-h", row[4], "-p", row[3]]


def unasked(port, db):
    """True only when this database lets this PC in without a password."""
    try:
        with psycopg.connect(host="127.0.0.1", port=port, dbname=db, user="postgres", passfile="/nonexistent", connect_timeout=5):
            return True
    except psycopg.OperationalError as error:
        if "no password supplied" in str(error):
            return False
        raise


def target():
    """The running container, its port on this PC, and for the new database the password that belongs to it."""
    if step == "old":
        box, db, word = json.loads(docker("inspect", "--type", "container", box_id))[0], name, None
        need(box["Id"] == box_id and box["State"]["Running"] is True, "옛 DB가 켜져 있지 않습니다")
        mark, inside, at = way(box_id)
        if box["HostConfig"]["NetworkMode"] == "host":  # nothing is published: the port is this PC's own
            return box_id, inside, db, word, mark, at
    else:
        home = Path(out)
        safe(home, True)
        for n in ("data-services.json", "server.env"):
            safe(home / n)
        raw = (home / "data-services.json").read_bytes()
        need(sha(raw) == pin, "data-services.json이 승인한 것이 아닙니다")
        pg, db = json.loads(raw)["postgres"], "saintvision"
        words = re.findall(r"(?m)^POSTGRES_PASSWORD=(.*)$", (home / "server.env").read_text())
        need(len(words) == 1 and re.fullmatch("[0-9a-f]{64}", words[0]), "server.env의 암호가 정한 모양이 아닙니다")
        mark, inside, at = None, "5432", []
        word, box = words[0], json.loads(docker("inspect", "--type", "container", "saintvision-postgres"))[0]
        volumes = [m.get("Name") for m in box["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"]
        need([box["Id"], box["Image"], volumes, box["State"]["Running"]] == [pg["container"], pg["image"], [pg["volume"]], True], "켜진 DB가 승인한 새 DB가 아닙니다")
    rows = box["NetworkSettings"]["Ports"].get(inside + "/tcp") or []
    ports = {r["HostPort"] for r in rows if r["HostIp"] in ("127.0.0.1", "0.0.0.0")}
    need(len(ports) == 1, "이 DB가 이 PC의 127.0.0.1에 열어 둔 포트를 하나로 정하지 못했습니다")
    return box["Id"], ports.pop(), db, word, mark, at


def same(box, port, db, word, mark, at):
    """Only a login that reaches this very database is written down."""
    with psycopg.connect(host="127.0.0.1", port=port, dbname=db, user="postgres", password=word, connect_timeout=5) as c:
        c.read_only = True
        need(c.execute("SELECT session_user='postgres' AND current_user='postgres' AND rolsuper AND NOT pg_is_in_recovery() AND current_setting('server_version_num')::int/10000=16 FROM pg_roles WHERE rolname=current_user").fetchone()[0], "PostgreSQL 16의 postgres 계정이 아닙니다")
        mine = c.execute(ASK).fetchone()[0]
        need(mark is None or c.execute(SEEN).fetchone()[0].strip() == mark, "접속한 DB가 그 컨테이너의 DB가 아닙니다")
    need(docker("exec", box, "psql", *at, "-XAtw", "-U", "postgres", "-d", db, "-c", ASK) == mine, "컨테이너 안의 DB와 접속한 DB가 다릅니다")


def expected(box, port, db, files):
    """Written before the two files. Closing removes only what is exactly in here."""
    return (json.dumps(dict(container=box, port=port, database=db, files={p.name: sha(d) for p, d in files.items()}), sort_keys=True) + "\n").encode()


def close():
    need(os.path.lexists(RECORD) or not os.path.lexists(HOME), "만든 기록이 없는 접속 폴더가 있습니다. 지우지 말고 알립니다: " + str(HOME))
    if os.path.lexists(RECORD):
        safe(RECORD)
        want = json.loads(RECORD.read_bytes())["files"]
        need(set(want) == {"service", "pass"}, "만든 기록의 모양이 다릅니다. 지우지 말고 알립니다: " + str(RECORD))
        left = []
        if os.path.lexists(HOME):
            make(HOME, want)
            left = sorted(HOME.iterdir())
            for path in left:
                safe(path)
                need(sha(path.read_bytes()) == want[path.name], "이 블록이 놓은 내용이 아닙니다. 지우지 말고 알립니다: " + str(path))
            for path in left:
                path.unlink()
            HOME.rmdir()
        RECORD.unlink()
        sync(TOP)
    print("MOVE_DB_CLOSED", which)


def main():
    os.umask(0o077)
    if step.startswith("close"):
        return close()
    box, port, db, word, mark, at = target()
    above(TOP)
    need(os.path.lexists(RECORD) or not os.path.lexists(HOME), "만든 기록이 없는 접속 폴더가 있습니다. 지우지 말고 알립니다: " + str(HOME))
    if os.path.lexists(RECORD):
        safe(RECORD)
        known = json.loads(RECORD.read_bytes())
        need([known["container"], known["port"], known["database"]] == [box, port, db], "다른 DB의 접속 파일이 이미 있습니다. close-" + which + "로 닫은 뒤 다시 붙입니다")
    if os.path.lexists(HOME / "pass"):
        safe(HOME / "pass")
        need(sha((HOME / "pass").read_bytes()) == known["files"]["pass"], "이 블록이 놓은 내용이 아닙니다. 지우지 말고 알립니다: " + str(HOME / "pass"))
        held = re.sub(r"\\(.)", r"\1", (HOME / "pass").read_text()[len(f"127.0.0.1:{port}:{db}:postgres:"):-1])
        need(word is None or word == held, "접속 파일의 암호가 이 자료의 것이 아닙니다. 지우지 말고 알립니다")
        word = held
    if word is None and unasked(port, db):
        word = "not-asked"  # the product's reader wants some word in the file; this database does not look at it
        print("옛 DB가 이 PC 안에서는 암호를 묻지 않습니다. 암호를 치지 않습니다")
    if word is None:
        word = getpass.getpass("옛 DB의 postgres 암호(화면에 나오지 않음): ")
        need(word and "\n" not in word and "\0" not in word, "암호가 비었습니다")
    same(box, port, db, word, mark, at)
    files = texts(port, db, word)
    make(TOP)
    place({RECORD: expected(box, port, db, files)})
    make(HOME, ("service", "pass"))
    place(files)
    print(f"service='{HOME}/service'")
    print(f"pass='{HOME}/pass'")
    print("MOVE_DB_OPEN", which, db)

try:
    main()
except psycopg.Error as error:
    raise SystemExit("중단: DB에 접속하지 못했습니다. 암호를 다시 확인합니다. 파일은 놓지 않았습니다 (" + type(error).__name__ + ")") from None
except (EOFError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
