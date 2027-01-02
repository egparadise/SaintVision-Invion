( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC4의 root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
DISK='<PC4에서 영수증을 보관할 별도 디스크의 연결 폴더. 예: /srv>'
USE='<이번에 쓸 새 이름. 예: S4-new-1, S4-api-1, S12-1>'
ACCEPT='none'  # 소유자가 승인한 때만 화면에 나온 판정 same 또는 unknown을 적습니다
filled "$DISK" "$USE"; [[ $ACCEPT =~ ^(none|same|unknown)$ ]] || { echo '중단: ACCEPT는 none, same, unknown 가운데 하나입니다' >&2; exit 2; }
[[ $DISK =~ ^(/[A-Za-z0-9][A-Za-z0-9._-]*)+$ && $USE =~ ^(S4|S4-new|S4-api|S12)-[1-9][0-9]?$ ]] || { echo '중단: 폴더나 이름의 형식을 고치세요' >&2; exit 2; }
env -i PATH=/usr/bin:/bin /usr/bin/python3 -IB - "$DISK" "$USE" "$ACCEPT" <<'PY'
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

disk, use = Path(sys.argv[1]), sys.argv[2]
HOME = disk / "sv-receipts"
STORE = HOME / use


def drives(path):
    """The physical drives under a folder, through partitions, LVM, RAID, encryption and loop files. Empty means not known."""
    seen, todo = set(), [os.stat(path).st_dev]
    while todo:
        dev = todo.pop()
        node = Path(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}")
        if not node.exists():
            return set()
        node = node.resolve()
        if (node / "partition").exists():
            node = node.parent
        under = list((node / "slaves").iterdir()) if (node / "slaves").is_dir() else []
        if (node / "loop/backing_file").exists():
            file = Path((node / "loop/backing_file").read_text().rstrip("\n"))
            if not file.exists():
                return set()
            todo.append(file.stat().st_dev)
        elif under:
            todo += [os.makedev(*map(int, (d / "dev").read_text().split(":"))) for d in under]
        elif node.name.startswith(("dm-", "md", "nbd", "zram")):
            return set()
        else:
            seen.add(node.name)
    return seen


def judge(path):
    here, system = drives(path), drives("/")
    return "unknown" if not here or not system else "same" if here & system else "separate"


def main():
    os.umask(0o077)
    above(STORE.parent)
    first = next(p for p in (STORE, HOME, disk) if os.path.lexists(p))
    verdict = judge(first)
    print("DISK", verdict)
    need(verdict in ("separate", sys.argv[3]), {"same": "운영체제와 같은 물리 디스크입니다.", "unknown": "물리 디스크를 알아낼 수 없습니다."}.get(verdict, "") + " 별도 디스크를 적습니다. 없으면 소유자의 승인을 받습니다")
    made = Path("/root/sv-archive/made")
    safe(made)
    top = Path(made.read_text().splitlines()[0])
    need(top.is_absolute() and top != STORE and top not in STORE.parents, "기록 보관 계정의 폴더 안에는 두지 않습니다: " + str(top))
    make(HOME)
    make(STORE)
    need(not any(STORE.iterdir()), "이미 쓴 폴더입니다. 지우지 말고 USE에 다음 번호를 적습니다: " + str(STORE))
    free = os.statvfs(STORE)
    need(judge(STORE) == verdict, "만든 폴더의 디스크가 앞의 판정과 다릅니다. 쓰지 말고 알립니다")
    print("FREE_GIB", free.f_bavail * free.f_frsize >> 30)
    say(STORE=STORE)
    print("RECEIPT_STORE_READY", use)


try:
    main()
except (OSError, ValueError, IndexError) as error:
    raise SystemExit("중단: 폴더를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
