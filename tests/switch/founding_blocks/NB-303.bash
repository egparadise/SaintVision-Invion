( start || exit; umask 077
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
"${PYTHON_BIN:?}" -I -B - <<'PY'
import ctypes, hashlib, io, json, os, re, stat, subprocess, tarfile
from pathlib import Path
TRUST, STATE, HOME = Path("/etc/saintvision/node-transition-approval"), Path("/etc/saintvision/founding-server"), Path("/etc/saintvision/server-config")
CURRENT, NAMES = Path("/etc/saintvision/upload/current.env"), ("INV_CONFIG_VOLUME", "INV_WORKER_CONFIG_VOLUME")
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(*args, ok=(0,)):
    done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    need(done.returncode in ok, "Docker를 읽지 못했습니다: " + " ".join(args[:2])); return done.stdout
def box(name): return json.loads(docker("inspect", "--type", "container", "saintvision-" + name))[0]
def private(path, folder=False):
    path = Path(path); s = path.lstat()
    need((stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode) and s.st_nlink == 1) and path.resolve() == path and s.st_uid == 0 and not s.st_mode & 0o077, "root만 읽는 보통 파일이나 폴더가 아닙니다: " + str(path))
    return path if folder else path.read_bytes()
def line(name): return re.compile(rb"(?m)^([ \t]*(?:export[ \t]+)?" + name.encode() + rb"=[ \t]*)(['\"]?)([a-z][a-z0-9_-]{2,90})\2([ \t]*\r?)$")
def volumes(raw):
    found = [line(name).findall(raw) for name in NAMES]
    return tuple(f[0][2].decode() for f in found) if all(len(f) == 1 for f in found) else None
def running():  # the volumes the containers really have, whether they run or not
    def one(row, at):
        got = [m.get("Name") for m in row["Mounts"] if m["Destination"] == at and m["Type"] == "volume"]
        need(len(got) == 1, "지금 서버의 설정 볼륨을 읽지 못했습니다"); return got[0]
    api, worker = box("control-plane"), box("worker")
    return one(api, "/run/saintvision"), one(worker, "/run/saintvision-worker"), worker["State"]["Running"]
def environment(given):
    """The one environment file whose two volumes are those of the servers. After NB-219a only the API may have moved on."""
    api, worker, on = running()
    noted = [Path(json.loads(private(p))["environment"]) for p in sorted(HOME.glob("[a-z]*/record.json"))]
    places = [Path(given)] if given != "auto" else [*sorted(HOME.glob("[a-z]*/server.env")), *(p for p in dict.fromkeys([*noted, CURRENT]) if os.path.lexists(p))]
    rows = {p: private(p) for p in places}
    full = {p: raw for p, raw in rows.items() if volumes(raw) == (api, worker)}
    full = full or {p: raw for p, raw in rows.items() if not on and volumes(raw) and volumes(raw)[0] == api}
    need(full, "환경 파일의 볼륨이 지금 서버가 실제로 쓰는 볼륨과 다릅니다. 지금 서버를 켤 때 NB-155에 적은 환경 파일을 적습니다")
    need(len(set(full.values())) == 1, "지금 서버에 맞는 환경 파일이 둘 이상이고 내용이 다릅니다: " + " ".join(map(str, full)))
    return next(iter(full.items()))
def volume(name):
    docker("volume", "inspect", name)  # a missing volume must not be made by the next command
    raw = docker("run", "--rm", "--log-driver=none", "--pull=never", "--network", "none", "--read-only", "--user", "65532:65532", "--entrypoint", "tar", "--mount", f"type=volume,source={name},target=/c,readonly,volume-nocopy", box("postgres")["Image"], "-C", "/c", "-cf", "-", ".")
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar: return {m.name.removeprefix("./"): tar.extractfile(m).read() for m in tar if m.isfile()}
def made(path): return "sv-api-" + path.name, "sv-worker-" + path.name
def put(path, raw):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as out: out.write(raw); out.flush(); os.fsync(out.fileno())
def place(part, path):  # one rename that never replaces anything
    sync(path.parent); libc = ctypes.CDLL(None, use_errno=True); done = libc.renameat2(-100, os.fsencode(part), -100, os.fsencode(path), 1)
    need(done == 0, "그사이 같은 이름이 생겼거나 놓지 못했습니다: " + str(path)); sync(path.parent)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def sync(path):
    at = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(at)
    finally: os.close(at)
def main():
    env, raw = environment("auto"); need(all(box(n)["State"]["Running"] for n in ("control-plane", "worker", "observer")), "세 서버가 켜져 있지 않습니다. NB-155를 마친 뒤에 합니다")
    if not re.search(rb"(?m)^[ \t]*(?:export[ \t]+)?INV_UPLOAD_TLS=[ \t]*(['\"]?)1\1[ \t]*\r?$", raw): print("UPLOADS_OFF 파일 올리기를 켜지 않은 설정입니다. 바꿀 것이 없습니다"); return
    need(os.path.lexists(CURRENT), "current.env가 없습니다. NB-185a를 먼저 합니다")
    home = private(CURRENT.parent, True) if not CURRENT.parent.lstat().st_mode & 0o077 else CURRENT.parent; s = home.lstat()
    need(stat.S_ISDIR(s.st_mode) and home.resolve() == home and s.st_uid == 0 and not s.st_mode & 0o022, "폴더를 다른 계정이 바꿀 수 있습니다: " + str(home))
    now, known, at = private(CURRENT), [], env
    while at.parent.parent == HOME and os.path.lexists(at.parent / "record.json"):  # the environments NB-300 wrote down, each before the next
        need(len(known) < 200, "설정 기록이 끝나지 않습니다"); row = json.loads(private(at.parent / "record.json")); known.append(row["sha256"]); at = Path(row["environment"])
    if now != raw:
        need(sha(now) in known, "current.env가 앞의 서버 설정에서 쓴 환경 파일이 아닙니다. 바꾸지 않았습니다. 지우지 말고 알립니다")
        keep = home / ("current.env.before-" + sha(now)[:12])
        if os.path.lexists(keep): need(private(keep) == now, "내용이 다른 앞 파일이 이미 있습니다: " + str(keep))
        else: old = home / (".before-" + os.urandom(6).hex()); put(old, now); place(old, keep)
        sync(home); need(private(keep) == now, "앞 파일이 제대로 남지 않았습니다: " + str(keep)); part = home / (".current.env-" + os.urandom(6).hex()); put(part, raw); sync(home)
        need(private(CURRENT) == now and environment("auto")[1] == raw, "바꾸는 사이에 current.env나 서버 설정이 달라졌습니다. 바꾸지 않았습니다"); os.replace(part, CURRENT); print("앞의 파일", keep)
    sync(home)
    need(private(CURRENT) == raw, "놓인 파일이 다릅니다"); print("UPLOAD_ENV_READY", env)
try: main()
except (OSError, ValueError, KeyError, TypeError, StopIteration, tarfile.TarError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + " " + str(getattr(error, "filename", "") or "") + ")") from None
PY
)
