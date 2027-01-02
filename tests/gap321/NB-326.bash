( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC4의 root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
DISK='<PC4에서 영수증을 보관할 별도 디스크의 연결 폴더. 예: /srv>'
USE='<이번에 쓸 새 이름. 예: S4-new-1, S4-api-1, S12-1>'
SAME_DISK='no'  # 운영체제와 같은 디스크에 두는 것을 소유자가 승인한 때만 approved
filled "$DISK" "$USE"; [[ $SAME_DISK =~ ^(no|approved)$ ]] || { echo '중단: SAME_DISK는 no 또는 approved입니다' >&2; exit 2; }
[[ $DISK =~ ^(/[A-Za-z0-9][A-Za-z0-9._-]*)+$ && $USE =~ ^(S4|S4-new|S4-api|S12)-[1-9][0-9]?$ ]] || { echo '중단: 폴더나 이름의 형식을 고치세요' >&2; exit 2; }
env -i PATH=/usr/bin:/bin /usr/bin/python3 -IB - "$DISK" "$USE" "$SAME_DISK" <<'PY'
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

disk, use = Path(sys.argv[1]), sys.argv[2]
HOME = disk / "sv-receipts"
STORE = HOME / use


def main():
    os.umask(0o077)
    above(STORE.parent)
    same = disk.stat().st_dev == os.stat("/").st_dev
    need(not same or sys.argv[3] == "approved", "운영체제와 같은 디스크입니다. 별도 디스크를 적습니다. 별도 디스크가 없으면 소유자의 승인을 받습니다")
    made = Path("/root/sv-archive/made")
    safe(made)
    top = Path(made.read_text().splitlines()[0])
    need(top.is_absolute() and top != STORE and top not in STORE.parents, "기록 보관 계정의 폴더 안에는 두지 않습니다: " + str(top))
    make(HOME)
    make(STORE)
    need(not any(STORE.iterdir()), "이미 쓴 폴더입니다. 지우지 말고 USE에 다음 번호를 적습니다: " + str(STORE))
    free = os.statvfs(STORE)
    print("DISK", "same-as-system" if same else "separate")
    print("FREE_GIB", free.f_bavail * free.f_frsize >> 30)
    say(STORE=STORE)
    print("RECEIPT_STORE_READY", use)


try:
    main()
except (OSError, ValueError, IndexError) as error:
    raise SystemExit("중단: 폴더를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
