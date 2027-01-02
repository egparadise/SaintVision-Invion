( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
WHO='<PC3에서 NB-82a와 NB-90b를 붙일 평소 Linux 계정>'
TOP='<DB와 다른 여유가 있는 디스크의 새 폴더. 예: /srv/sv-backup>'
RECIPIENT='<PC4 화면에서 적은 복구용 공개 키 age1>'
MIN_FREE='<DB 디스크에 꼭 남길 GiB. 정수. 모자라면 블록이 필요한 값을 알려 줌>'
FAR_HOST='sv-archive@<PC4의 주소>'
FAR_TOP='<PC4에서 NB-259b에 적은 TOP>'
filled "$WHO" "$TOP" "$RECIPIENT" "$MIN_FREE" "$FAR_HOST" "$FAR_TOP"
[[ $WHO =~ ^[a-z_][a-z0-9_-]*$ && $WHO != root && $TOP =~ ^(/[A-Za-z0-9][A-Za-z0-9._-]*){2,}$ && $RECIPIENT =~ ^age1[0-9a-z]{50,}$ && $MIN_FREE =~ ^[1-9][0-9]{0,3}$ && $FAR_HOST =~ ^sv-archive@([0-9]{1,3}\.){3}[0-9]{1,3}$ && $FAR_TOP =~ ^(/[A-Za-z0-9][A-Za-z0-9._-]*)+$ ]] || { echo '중단: 계정, 폴더, 공개 키, 숫자, PC4 주소의 형식을 고치세요' >&2; exit 2; }
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$WHO" "$TOP" "$RECIPIENT" "$MIN_FREE" "$FAR_HOST" "$FAR_TOP" <<'PY'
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

import pwd

who, top, recipient, floor, far_host, far_top = sys.argv[1:]
TOP, MNT, RECORD = Path(top), Path("/mnt"), Path("/root/sv-backup-folders.json")
DONE = Path("/root/sv-backup-folders.done")
SEEN = {"SEEN_WAL": MNT / "sv-wal", "SEEN_BASE": MNT / "sv-base"}
OWN = {n: TOP / n for n in ("wal", "base", "work")}


def connected(path, uid):
    """Only the approved folder of the approved PC4, connected by this very account. Any other mount is refused."""
    rows = [line.split() for line in Path("/proc/self/mountinfo").read_text().splitlines() if line.split()[4] == str(path)]
    if not rows:
        return False
    kind, source, options = rows[-1][rows[-1].index("-") + 1:][:3]
    need(len(rows) == 1 and kind == "fuse.sshfs" and source == f"{far_host}:{far_top}/{path.name[3:]}"
         and f"user_id={uid}" in options.split(","), "모르는 것이 연결돼 있습니다. 풀지 말고 알립니다: " + str(path))
    return True


def look(path, user, mode, begun, empty):
    """What is still to be done: make, finish or nothing. Only a folder this block wrote down beforehand is finished."""
    above(path)
    if not os.path.lexists(path):
        return "make"
    s = path.lstat()
    if str(path) in begun and (s.st_mode, s.st_uid) == (0o40700, 0) and (user, mode) != (0, 0o40700) and not any(path.iterdir()):
        return "finish"
    safe(path, True, mode=mode, uid=user)
    need(not empty or not any(path.iterdir()), "비어 있지 않습니다. 지우지 말고 알립니다: " + str(path))
    return None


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
    want = {TOP: (0, 0o40755, False), **{p: (user.pw_uid, 0o40700, False) for p in OWN.values()}, **{p: (user.pw_uid, 0o40700, True) for p in SEEN.values()}}
    plan, begun = dict(who=who, top=str(TOP), farHost=far_host, farTop=far_top), []
    if os.path.lexists(RECORD):
        safe(RECORD)
        kept = json.loads(RECORD.read_bytes())
        begun = kept.pop("made")
        need(kept == plan, "앞에서 다른 계정, 폴더, PC4 값으로 만들었습니다. 바꾸지 말고 알립니다: " + str(RECORD))
    ended = os.path.lexists(DONE) or any(os.path.lexists(f) for f in files)
    todo = {}
    for path, (uid, mode, empty) in want.items():
        if path in SEEN.values() and connected(path, uid):
            need(os.path.lexists(RECORD), "만든 기록 없이 이미 연결돼 있습니다. 풀지 말고 알립니다: " + str(path))
            print("ALREADY_CONNECTED", path)
        elif path.parent == TOP and todo.get(TOP) == "make":
            todo[path] = "make"
        else:
            todo[path] = look(path, uid, mode, [] if ended else begun, empty)
    if todo[TOP] is None:
        need({p.name for p in TOP.iterdir()} <= {*OWN, *(p.name for p in files)}, "TOP에 모르는 것이 있습니다. 지우지 말고 알립니다: " + str(TOP))
        agree(files, 0o100644)
    # Written outside TOP when all was done. After that, what is missing was lost and is not replaced by an empty one.
    finished = (json.dumps(dict(plan, files={p.name: sha(d) for p, d in files.items()}), sort_keys=True) + "\n").encode()
    agree({DONE: finished})
    need(os.path.lexists(RECORD) or not os.path.lexists(DONE), "만든 기록이 없어졌습니다. 알립니다: " + str(RECORD))
    lost = [str(p) for p, what in todo.items() if what and ended] + [str(f) for f in files if os.path.lexists(DONE) and not os.path.lexists(f)]
    need(not lost, "다 만든 뒤에 없어졌습니다. 새로 만들지 않았습니다. 알립니다: " + " ".join(lost))
    if not os.path.lexists(RECORD):
        place({RECORD: (json.dumps(dict(plan, made=[str(p) for p, what in todo.items() if what == "make"]), indent=1) + "\n").encode()})
    for path, what in todo.items():
        uid, mode, _ = want[path]
        if what == "make":
            need(str(path) in json.loads(RECORD.read_bytes())["made"], "앞에서 있던 폴더가 없어졌습니다. 새로 만들지 않고 멈춥니다. 알립니다: " + str(path))
            path.mkdir(mode=0o700)
        if what:
            os.chown(path, uid, user.pw_gid if uid else 0)
            path.chmod(stat.S_IMODE(mode))
            sync(path.parent)
            safe(path, True, mode=mode, uid=uid)
    place(files, 0o100644)
    place({DONE: finished})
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
