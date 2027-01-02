( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
WHO='<PC3에서 NB-82a와 NB-90b를 붙일 평소 Linux 계정>'
TOP='<DB와 다른 여유가 있는 디스크의 새 폴더. 예: /srv/sv-backup>'
RECIPIENT='<PC4 화면에서 적은 복구용 공개 키 age1>'
MIN_FREE='<DB 디스크에 꼭 남길 GiB. 정수. 모자라면 블록이 필요한 값을 알려 줌>'
filled "$WHO" "$TOP" "$RECIPIENT" "$MIN_FREE"
[[ $WHO =~ ^[a-z_][a-z0-9_-]*$ && $WHO != root && $TOP =~ ^(/[A-Za-z0-9][A-Za-z0-9._-]*){2,}$ && $RECIPIENT =~ ^age1[0-9a-z]{50,}$ && $MIN_FREE =~ ^[1-9][0-9]{0,3}$ ]] || { echo '중단: 계정, 폴더, 공개 키, 숫자의 형식을 고치세요' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$WHO" "$TOP" "$RECIPIENT" "$MIN_FREE" <<'PY'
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

import pwd

who, top, recipient, floor = sys.argv[1:]
TOP, MNT = Path(top), Path("/mnt")
SEEN = {"SEEN_WAL": MNT / "sv-wal", "SEEN_BASE": MNT / "sv-base"}
OWN = {n: TOP / n for n in ("wal", "base", "work")}


def mounted(path):
    return any(line.split()[4] == str(path) for line in Path("/proc/self/mountinfo").read_text().splitlines())


def look(path, uid, empty):
    """True when it has to be made. A folder that is there is never repaired."""
    above(path)
    if mounted(path):
        print("ALREADY_CONNECTED", path)
        return False
    if not os.path.lexists(path):
        return True
    safe(path, True, uid=uid)
    need(not empty or not any(path.iterdir()), "비어 있지 않습니다. 지우지 말고 알립니다: " + str(path))
    return False


def main():
    os.umask(0o077)
    user = pwd.getpwnam(who)
    need(user.pw_uid != 0, "WHO는 평소 계정입니다")
    need(not any((str(TOP) + "/").startswith(p) for p in ("/home/", "/root/", "/run/", "/tmp/", "/var/tmp/", "/mnt/")), "이 자리는 타이머가 읽지 못합니다. /home, /root, /run, /tmp, /mnt 밖에 둡니다")
    sizes = docker("exec", "saintvision-postgres", "psql", "-XAtw", "-U", "postgres", "-d", "postgres", "-c", "SELECT pg_size_bytes(current_setting('max_wal_size'))")
    least = -(-int(sizes) * 3 // (2 << 30))
    need(int(floor) >= least, f"MIN_FREE는 {least} 이상이어야 합니다")
    pitr = dict(container="saintvision-postgres", archive=str(OWN["wal"]), backups=str(OWN["base"]), offsite=str(SEEN["SEEN_WAL"] / "wal"), recipient=recipient, minFreeGiB=int(floor), keepDays=14)
    where = [("control-server", OWN["base"]), ("restore-host", SEEN["SEEN_BASE"])]
    domains = dict(schemaVersion="inv-off-site-failure-domains:2", domains=[dict(id=i, mounts=[dict(locationPrefix=i + "/base/", readRoot=str(p))]) for i, p in where])
    files = {TOP / n: (json.dumps(d, indent=1) + "\n").encode() for n, d in (("pitr.json", pitr), ("failure-domains.json", domains))}
    above(TOP)
    new = not os.path.lexists(TOP)
    if not new:
        s = TOP.lstat()
        if (s.st_mode, s.st_uid) == (0o40700, 0) and not any(TOP.iterdir()):  # cut off before its last mode was set
            TOP.chmod(0o755)
        safe(TOP, True, mode=0o40755)
        known = {*OWN, *(p.name for p in files), *("." + p.name + ".part" for p in files)}
        for p in TOP.iterdir():
            if re.fullmatch(r"\.sv-[0-9a-f]{12}", p.name) and stat.S_ISDIR(p.lstat().st_mode) and not any(p.iterdir()):
                p.rmdir()  # an empty one of this block that was cut off before it got its name
        need({p.name for p in TOP.iterdir()} <= known, "TOP에 모르는 것이 있습니다. 다른 새 폴더를 적습니다: " + str(TOP))
        agree(files, 0o100644)
    missing = [p for p in OWN.values() if new or look(p, user.pw_uid, False)] + [p for p in SEEN.values() if look(p, user.pw_uid, True)]
    if new:
        TOP.mkdir(mode=0o700)
        TOP.chmod(0o755)
        sync(TOP.parent)
    for path in missing:
        # Made beside its place and then given its name, so that a cut never leaves one with the wrong owner.
        draft = path.parent / f".sv-{os.urandom(6).hex()}"
        draft.mkdir(mode=0o700)
        os.chown(draft, user.pw_uid, user.pw_gid)
        subprocess.run(["mv", "-T", "-n", "--", draft, path], check=True)
        need(not os.path.lexists(draft), "그사이 다른 폴더가 생겼습니다: " + str(path))
        safe(path, True, uid=user.pw_uid)
        sync(path.parent)
    place(files, 0o100644)
    for path, data in files.items():
        print(f"--- {path} {sha(data)}")
        print(data.decode(), end="")
    say(CONFIG=TOP / "pitr.json", MAP=TOP / "failure-domains.json", KEEP=OWN["base"], WORK=OWN["work"])
    print(f"NB-90b SEEN='{SEEN['SEEN_WAL']}'")
    print(f"NB-82b SEEN='{SEEN['SEEN_BASE']}'")
    print("BACKUP_FOLDERS_READY", who)


try:
    main()
except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 계정, 폴더나 Docker를 읽지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
