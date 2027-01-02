( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
FROM='<옮겨 온 폴더의 절대 경로. search.md, ca.pem, devices.pem, signer.pub, login-ca.pem 다섯 개>'
SEARCH_SHA='<원장 탐색 보고서 search.md의 승인 해시>'
CA_SHA='<옛 보관자가 따로 알려 준 ca.pem의 해시>'
DEV_SHA='<옛 보관자가 따로 알려 준 devices.pem의 해시>'
SIGN_SHA='<옛 보관자가 따로 알려 준 signer.pub의 해시>'
LOGIN_SHA='<로그인 담당이 따로 알려 준 login-ca.pem의 해시>'
filled "$FROM"; for h in "$SEARCH_SHA" "$CA_SHA" "$DEV_SHA" "$SIGN_SHA" "$LOGIN_SHA"; do [[ $h =~ ^[0-9a-f]{64}$ ]] || { echo '중단: 해시는 소문자 16진수 64자 다섯 개입니다' >&2; exit 2; }; done
env -i PATH=/usr/bin:/bin "${PYTHON_BIN:?}" -IB - "$FROM" "$SEARCH_SHA" "$CA_SHA" "$DEV_SHA" "$SIGN_SHA" "$LOGIN_SHA" <<'PY'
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

from cryptography import x509

HOME = Path("/root/s0-legacy")
OLD = HOME / "public"
CERT = rb"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----"


def certificates(name, data):
    """Public certificates and nothing else. A private key is refused here and is not copied."""
    need(b"PRIVATE KEY" not in data, "개인 키가 들어 있습니다. 놓지 않았습니다. 보관자에게 알립니다: " + name)
    need(not re.sub(CERT, b"", data).strip(), "인증서 말고 다른 내용이 있습니다: " + name)
    x509.load_pem_x509_certificates(data)


def main():
    source, *pins = sys.argv[1:]
    source = Path(source)
    need(source.is_absolute() and HOME != source and HOME not in source.parents, "FROM은 옮겨 온 폴더입니다")
    names = ("search.md", "ca.pem", "devices.pem", "signer.pub", "login-ca.pem")
    limits = (65536, 65536, 1 << 20, 32, 1 << 20)
    got = {n: take(source / n, size, pin) for n, size, pin in zip(names, limits, pins)}
    need(got["search.md"].decode("utf-8").strip(), "탐색 보고서가 비었습니다")
    need(len(got["signer.pub"]) == 32, "signer.pub는 32바이트 공개 키입니다")
    for name in ("ca.pem", "devices.pem", "login-ca.pem"):
        certificates(name, got[name])
    put = {HOME / "search.md": got["search.md"], HOME / "login-ca.pem": got["login-ca.pem"], **{OLD / n: got[n] for n in ("ca.pem", "devices.pem", "signer.pub")}}
    above(HOME)
    if os.path.lexists(HOME):
        make(HOME, ("search.md", "login-ca.pem", "public"))
        if os.path.lexists(OLD):
            make(OLD, ("ca.pem", "devices.pem", "signer.pub"))
        agree(put)
    make(HOME, ("search.md", "login-ca.pem", "public"))
    make(OLD, ("ca.pem", "devices.pem", "signer.pub"))
    place(put)
    say(SEARCH=HOME / "search.md", SEARCH_SHA=pins[0], LEGACY_DIR=OLD, CA_SHA=pins[1], DEV_SHA=pins[2], SIGN_SHA=pins[3], LOGIN_CA=HOME / "login-ca.pem", LOGIN_SHA=pins[4])
    print("S0_LEGACY_READY", HOME)


try:
    main()
except (OSError, ValueError, subprocess.SubprocessError) as error:
    raise SystemExit("중단: 파일을 읽거나 놓지 못했습니다 (" + type(error).__name__ + ")") from None
PY
)
