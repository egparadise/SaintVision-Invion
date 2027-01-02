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
        more = {p.name for p in folder.iterdir()} - set(names) - {"." + n + ".part" for n in names}
        need(not more, "모르는 것이 있습니다. 지우지 말고 알립니다: " + str(folder / min(more, default="")))


def agree(files, mode=0o100600):
    """Look at every place first, so that a refusal changes nothing."""
    for path, data in files.items():
        if os.path.lexists(path):
            safe(path, mode=mode)
            need(path.read_bytes() == data, "내용이 다른 파일이 이미 있습니다. 지우지 말고 알립니다: " + str(path))
        part = path.with_name("." + path.name + ".part")
        if os.path.lexists(part):
            safe(part)
            need(data.startswith(part.read_bytes()), "쓰다 만 파일의 내용이 이 블록의 것이 아닙니다. 지우지 말고 알립니다: " + str(part))


def place(files, mode=0o100600):
    """Whole or not at all; the same bytes again change nothing."""
    agree(files, mode)
    for path, data in files.items():
        part = path.with_name("." + path.name + ".part")
        if os.path.lexists(part):
            part.unlink()
        if not os.path.lexists(path):
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as f:
                f.write(data)
                f.flush()
                os.fchmod(f.fileno(), stat.S_IMODE(mode))
                os.fsync(f.fileno())
            subprocess.run(["mv", "-T", "-n", "--", part, path], check=True)
            need(not os.path.lexists(part), "그사이 다른 파일이 생겼습니다: " + str(path))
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
HOME = TOP / which
ASK = "SELECT system_identifier::text||':'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()"


def texts(port, db, word):
    escaped = word.replace("\\", "\\\\").replace(":", "\\:")
    return {HOME / "service": f"[move]\nhost=127.0.0.1\nport={port}\ndbname={db}\nuser=postgres\n".encode(), HOME / "pass": f"127.0.0.1:{port}:{db}:postgres:{escaped}\n".encode()}


def target():
    """The running container, its port on this PC, and for the new database the password that belongs to it."""
    if step == "old":
        box, db, word = json.loads(docker("inspect", "--type", "container", box_id))[0], name, None
        need(box["Id"] == box_id and box["State"]["Running"] is True, "옛 DB가 켜져 있지 않습니다")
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
        word, box = words[0], json.loads(docker("inspect", "--type", "container", "saintvision-postgres"))[0]
        volumes = [m.get("Name") for m in box["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"]
        need([box["Id"], box["Image"], volumes, box["State"]["Running"]] == [pg["container"], pg["image"], [pg["volume"]], True], "켜진 DB가 승인한 새 DB가 아닙니다")
    rows = box["NetworkSettings"]["Ports"].get("5432/tcp") or []
    ports = {r["HostPort"] for r in rows if r["HostIp"] in ("127.0.0.1", "0.0.0.0")}
    need(len(ports) == 1, "이 DB가 이 PC의 127.0.0.1에 열어 둔 포트를 하나로 정하지 못했습니다")
    return box["Id"], ports.pop(), db, word


def same(box, port, db, word):
    """Only a login that reaches this very database is written down."""
    with psycopg.connect(host="127.0.0.1", port=port, dbname=db, user="postgres", password=word, connect_timeout=5) as c:
        c.read_only = True
        need(c.execute("SELECT session_user='postgres' AND current_user='postgres' AND rolsuper AND NOT pg_is_in_recovery() AND current_setting('server_version_num')::int/10000=16 FROM pg_roles WHERE rolname=current_user").fetchone()[0], "PostgreSQL 16의 postgres 계정이 아닙니다")
        mine = c.execute(ASK).fetchone()[0]
    need(docker("exec", box, "psql", "-XAtw", "-U", "postgres", "-d", db, "-c", ASK) == mine, "컨테이너 안의 DB와 접속한 DB가 다릅니다")


def main():
    os.umask(0o077)
    names = ("service", "pass")
    if step.startswith("close"):
        if os.path.lexists(HOME):
            make(HOME, names)
            left = sorted(HOME.iterdir())
            for path in left:
                safe(path)
                shape = r"127\.0\.0\.1:\d+:\w+:postgres:.+\n" if "pass" in path.name else r"\[move\]\nhost=127\.0\.0\.1\nport=\d+\ndbname=\w+\nuser=postgres\n"
                need(path.name.endswith(".part") or re.fullmatch(shape, path.read_text()), "이 블록이 놓은 내용이 아닙니다. 지우지 말고 알립니다: " + str(path))
            for path in left:
                path.unlink()
            HOME.rmdir()
            sync(TOP)
        print("MOVE_DB_CLOSED", which)
        return
    box, port, db, word = target()
    above(TOP)
    if os.path.lexists(HOME / "pass"):
        safe(HOME / "pass")
        kept = (HOME / "pass").read_text()
        head = f"127.0.0.1:{port}:{db}:postgres:"
        need(kept.startswith(head) and kept.endswith("\n"), "다른 DB의 접속 파일이 이미 있습니다. close-" + which + "로 닫은 뒤 다시 붙입니다")
        held = re.sub(r"\\(.)", r"\1", kept[len(head):-1])
        need(word is None or word == held, "접속 파일의 암호가 이 자료의 것이 아닙니다. 지우지 말고 알립니다")
        word = held
    if word is None:
        word = getpass.getpass("옛 DB의 postgres 암호(화면에 나오지 않음): ")
        need(word and "\n" not in word and "\0" not in word, "암호가 비었습니다")
    same(box, port, db, word)
    make(TOP, ("old", "new"))
    make(HOME, names)
    place(texts(port, db, word))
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
