( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC4의 root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<up 또는 stop>'
NAME='<새 이름. 예: sv-move-check-1. 컨테이너, 볼륨, /root 아래 폴더가 모두 이 이름을 씀>'
PACKAGE='<PC3 NB-222 화면의 PACKAGE>'
OLD_DB_BYTES='<PC3 NB-276a 화면의 OLD_DB_BYTES>'
filled "$STEP" "$NAME" "$PACKAGE" "$OLD_DB_BYTES"
[[ $STEP =~ ^(up|stop)$ && $NAME =~ ^sv-move-[a-z0-9][a-z0-9-]{0,30}$ && $PACKAGE =~ ^16\.[0-9]+(-[A-Za-z0-9.+~_-]+)?$ && $OLD_DB_BYTES =~ ^[1-9][0-9]{0,14}$ ]] || { echo '중단: 이름, PACKAGE, 바이트 수의 형식을 고치세요' >&2; exit 2; }
env -i PATH=/usr/lib/postgresql/16/bin:/usr/bin:/bin HOME=/root "${PYTHON_BIN:?}" -IB - "$STEP" "$NAME" "$PACKAGE" "$OLD_DB_BYTES" "${REPO:?}" <<'PY'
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

import secrets, shutil, time

step, name, package, size, repo = sys.argv[1:]
DIGEST = "postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
KIT = Path("/root/sv-tools/db-move")
MOVE_SHA = "86abdcf9c87d2c1182d386a98c729cb40965a89320e3f0287bc36e8dedb63b95"
HOME = Path("/root") / name
SOCKET, LABEL = HOME / "socket", "saintvision.move-check"
DATA = "/var/lib/postgresql/data"
INIT = f"""set -eu; umask 077
[ -z "$(ls -A {DATA})" ]
cat >/tmp/word
initdb -D {DATA} --username=postgres --pwfile=/tmp/word --auth-local=scram-sha-256 --auth-host=scram-sha-256 >/dev/null
rm /tmp/word
echo 'CREATE DATABASE saintvision;' | postgres --single -j -D {DATA} postgres >/dev/null
"""


def listed(kind, *more):
    return docker(kind, "ls", *more, "--filter", f"name=^/?{name}$", "--format", "{{.Name}}" if kind == "volume" else "{{.Names}}").splitlines()


def the_image():
    """Already on this PC or nothing. This block never downloads."""
    done = subprocess.run(["docker", "image", "inspect", DIGEST], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    need(done.returncode == 0, "승인한 DB 이미지가 이 PC에 없습니다. 내려받지 않았습니다. NB-223을 DIGEST=" + DIGEST.split("@")[1] + "로 먼저 붙입니다")
    row = json.loads(done.stdout)[0]
    need((row["Os"], row["Architecture"]) == ("linux", "amd64") and "PG_VERSION=" + package in row["Config"]["Env"], "이미지의 PostgreSQL 판이 PC3과 다릅니다")
    return row["Id"]


def ours(image):
    """The container this block made, and still exactly as it made it."""
    box = json.loads(docker("inspect", "--type", "container", name))[0]
    host = box["HostConfig"]
    mounts = {m["Destination"]: m.get("Name") or m["Source"] for m in box["Mounts"]}
    need(box["Config"]["Labels"].get(LABEL) == name and box["Image"] == image and mounts == {DATA: name, "/var/run/postgresql": str(SOCKET)}
         and (host["NetworkMode"], host["RestartPolicy"]["Name"], host["PortBindings"] or {}) == ("none", "no", {}), "같은 이름의 다른 컨테이너가 있습니다. 건드리지 않았습니다. 새 NAME을 적습니다")
    return box


def empty():
    """The very conditions NB-229b puts to an empty target, from the approved move68.py."""
    need(sha((KIT / "move68.py").read_bytes()) == MOVE_SHA, "move68.py가 승인한 것이 아닙니다: " + str(KIT))
    os.chdir(repo)
    sys.path[:0] = [str(KIT), *(str(Path(repo) / p) for p in ("tools", "src", "services/control-plane/src"))]
    os.environ.update(PGSERVICE="move", PGSERVICEFILE=str(HOME / "service"), PGPASSFILE=str(HOME / "pass"))
    import move68, psycopg
    for _ in range(60):
        try:
            move68.connect().close()
            break
        except psycopg.OperationalError:
            time.sleep(1)
    try:
        with move68.connect() as c:
            c.execute("set transaction isolation level repeatable read read only")
            move68.settings(c)
            move68.identity(c)
            need(move68.one(c, "select current_database()='saintvision'") and not move68.extras(c) and move68.pc.inventory(c) == dict(tables=[], sequences=[]), "빈 DB가 아닙니다. 이미 복원한 것입니다. 지우지 말고 새 NAME을 적습니다")
    except psycopg.Error as error:
        raise SystemExit("중단: 새 DB에 접속하지 못했습니다 (" + type(error).__name__ + "). 지우지 말고 알립니다") from None


def main():
    os.umask(0o077)
    image = the_image()
    safe(KIT / "move68.py")
    boxes, volumes = listed("container", "-a"), listed("volume")
    if step == "stop":
        need(boxes == [name], "이 이름의 컨테이너가 없습니다")
        if ours(image)["State"]["Running"]:
            docker("stop", "--time", "50", name)
        need(ours(image)["State"]["Running"] is False, "멈추지 않았습니다")
        print("VOLUME_KEPT", name, "DB 내용이 그대로 남아 있습니다. 지우지 않았습니다")
        print("PC4_MOVE_DB_STOPPED", name)
        return
    above(HOME)
    if not os.path.lexists(HOME):
        need(not boxes and not volumes, "같은 이름의 컨테이너나 볼륨이 이미 있습니다. 건드리지 않았습니다. 새 NAME을 적습니다")
    if not boxes:
        root = docker("info", "--format", "{{.DockerRootDir}}")
        need(shutil.disk_usage(root).free > int(size) * 2 + (1 << 30), f"Docker 디스크가 모자랍니다. {(int(size) * 2 >> 30) + 2} GiB가 필요합니다")
    make(HOME, ("service", "pass", "made", "socket"))
    if not os.path.lexists(HOME / "pass"):
        need(not boxes and not volumes, "암호 파일 없이 같은 이름의 컨테이너나 볼륨이 있습니다. 새 NAME을 적습니다")
        part = HOME / ".pass.part"
        if os.path.lexists(part):  # cut off while writing; nothing was made with it yet
            safe(part)
            part.unlink()
        place({HOME / "pass": f"{SOCKET}:5432:saintvision:postgres:{secrets.token_hex(32)}\n".encode()})
    safe(HOME / "pass")
    held = re.fullmatch(re.escape(f"{SOCKET}:5432:saintvision:postgres:") + "([0-9a-f]{64})\n", (HOME / "pass").read_text())
    need(held, "암호 파일의 모양이 다릅니다. 지우지 말고 알립니다")
    place({HOME / "service": f"[move]\nhost={SOCKET}\nport=5432\ndbname=saintvision\nuser=postgres\n".encode()})
    if not volumes:
        need(not boxes and not os.path.lexists(HOME / "made"), "앞에서 만든 볼륨이 없어졌습니다. 새 NAME을 적습니다")
        docker("volume", "create", "--label", f"{LABEL}={name}", name)
    need(json.loads(docker("volume", "inspect", name))[0]["Labels"] == {LABEL: name}, "같은 이름의 다른 볼륨이 있습니다. 건드리지 않았습니다. 새 NAME을 적습니다")
    if not os.path.lexists(HOME / "made"):
        # The password goes in through a pipe: not in an argument, an environment or docker inspect.
        done = subprocess.run(["docker", "run", "--rm", "-i", "--pull=never", "--network", "none", "--user", "postgres", "--tmpfs", "/tmp:mode=1777", "-v", f"{name}:{DATA}", "--entrypoint", "sh", image, "-c", INIT],
                              input=held[1], capture_output=True, text=True, timeout=300)
        need(done.returncode == 0, "빈 DB를 만들지 못했습니다. 중간에 끊긴 볼륨일 수 있습니다. 지우지 말고 새 NAME을 적습니다")
        place({HOME / "made": f"{name}\n{image}\n".encode()})
    safe(HOME / "made")
    need((HOME / "made").read_text() == f"{name}\n{image}\n", "앞에서 만든 기록이 다릅니다. 새 NAME을 적습니다")
    if not boxes:
        SOCKET.mkdir(mode=0o700, exist_ok=True)
        docker("run", "-d", "--pull=never", "--name", name, "--label", f"{LABEL}={name}", "--network", "none", "--restart", "no", "--shm-size", "256m",
               "-v", f"{name}:{DATA}", "-v", f"{SOCKET}:/var/run/postgresql", image, "postgres", "-c", "listen_addresses=")
    elif not ours(image)["State"]["Running"]:
        docker("start", name)
    need(ours(image)["State"]["Running"], "켜지지 않았습니다")
    empty()
    print(f"service='{HOME}/service'")
    print(f"pass='{HOME}/pass'")
    print("PC4_MOVE_DB_READY", name)


try:
    main()
except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
