( start || exit
ACCOUNT='<PC3 전용 반출 계정>'
KIT='<NB-163a 전달 폴더의 절대 경로>'
SOURCE='<이번 원본 백업 폴더의 절대 경로>'
OUT='<NB-191a 반출 폴더 바로 아래의 아직 없는 새 폴더 절대 경로>'
MODE='<163b 또는 178>'
PARENT='<NB-191a 승인 기록의 OUT 절대 경로>'
TAR_SHA='<NB-163a verify.tar SHA256>'
LAUNCHER_SHA='<NB-163a pc4_restore.py SHA256>'
FOUNDING_SHA='<NB-163a pc4_founding_restore.py SHA256. 178은 none>'
MANIFEST_SHA='<백업이 출력한 manifestSha256>'
ARCHIVE_SHA='<백업이 출력한 archiveSha256>'
filled "$PARENT" "$TAR_SHA" "$LAUNCHER_SHA" "$FOUNDING_SHA" "$MANIFEST_SHA" "$ARCHIVE_SHA"
filled "$ACCOUNT" "$KIT" "$SOURCE" "$OUT" "$MODE"
[[ $EUID == 0 && $MODE =~ ^(163b|178)$ ]] || exit 2
umask 077
/usr/bin/python3 -I -B - "$ACCOUNT" "$KIT" "$SOURCE" "$OUT" "$MODE" "$PARENT" "$TAR_SHA" "$LAUNCHER_SHA" "$FOUNDING_SHA" "$MANIFEST_SHA" "$ARCHIVE_SHA" <<'PY'
import hashlib, os, pwd, stat, sys
account, kit, source, out, mode, approved, tar, launcher, founding, manifest, archive = sys.argv[1:]
user = pwd.getpwnam(account)
def require(ok):
    if not ok:
        raise SystemExit("중단: 경로, 소유권, 권한 또는 해시가 다릅니다")
def folder(path):
    require(path.startswith("/") and not path.startswith("//") and os.path.normpath(path) == path)
    fd = os.open("/", os.O_DIRECTORY)
    for part in path.split("/")[1:]:
        child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        os.close(fd)
        fd = child
    return fd
def secure(fd, uid, perm):
    s = os.fstat(fd)
    require(s.st_uid == uid and stat.S_IMODE(s.st_mode) == perm)
def digest(f):
    f.seek(0)
    return hashlib.file_digest(f, "sha256").hexdigest()
require(user.pw_uid > 0 and mode in ("163b", "178"))
parent, name = os.path.split(out)
require(parent == approved and name not in ("", ".", ".."))
base = folder(parent)
secure(base, user.pw_uid, 0o700)
tools, backup = folder(kit), folder(source)
for fd in (tools, backup):
    secure(fd, 0, 0o700)
names = ["verify.tar", "pc4_restore.py"]
if mode == "163b":
    names.append("pc4_founding_restore.py")
items = [(tools, n) for n in names] + [(backup, "manifest.json"), (backup, "snapshot.dump")]
pins = dict(zip(["verify.tar", "pc4_restore.py", "pc4_founding_restore.py", "manifest.json", "snapshot.dump"],
                [tar, launcher, founding, manifest, archive]))
require(mode == "163b" or founding == "none")
os.mkdir(name, 0o700, dir_fd=base)
dest = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=base)
secure(dest, 0, 0o700)
require(not os.listdir(dest))
for src, filename in items:
    with os.fdopen(os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0 and
                info.st_uid == 0 and not info.st_mode & 0o022)
        before = digest(f)
        require(before == pins[filename])
        print("ORIGINAL", before, filename, flush=True)
        f.seek(0)
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(filename, flags, 0o600, dir_fd=dest), "w+b") as copy:
            while chunk := f.read(1024 * 1024):
                copy.write(chunk)
            copy.flush()
            os.fsync(copy.fileno())
            require(before == digest(copy) == digest(f))
            secure(copy.fileno(), 0, 0o600)
            print("COPY", before, filename)
for _, filename in items:
    with os.fdopen(os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dest), "rb") as copy:
        os.fchown(copy.fileno(), user.pw_uid, user.pw_gid)
        secure(copy.fileno(), user.pw_uid, 0o600)
os.fsync(dest)
require(os.path.samestat(os.fstat(dest), os.fstat(folder(out))))
os.fchown(dest, user.pw_uid, user.pw_gid)
secure(dest, user.pw_uid, 0o700)
require(os.path.samestat(os.fstat(dest), os.fstat(folder(out))))
print("BACKUP_OUT_READY", mode, len(items))
PY
)
