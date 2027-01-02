( start || exit; umask 077
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<처음이면 make. NB-154가 실패했거나 이탈 뒤 네 대로 새로 만들면 again>'
ENV_FILE='<S13이면 NB-231이 만든 server.env의 절대 경로. 그 뒤에는 auto>'
SOURCE='<S13이면 NB-232에 적은 DIR의 절대 경로. 그 뒤에는 auto>'
filled "$STEP" "$ENV_FILE" "$SOURCE"; [[ $STEP =~ ^(make|again)$ && $ENV_FILE =~ ^(auto$|/) && $SOURCE =~ ^(auto$|/) ]] || { echo '중단: STEP은 make나 again, 나머지는 auto나 절대 경로입니다' >&2; exit 2; }
"${PYTHON_BIN:?}" -I -B - "$STEP" "$ENV_FILE" "$SOURCE" <<'PY'
import ctypes, hashlib, io, json, os, re, shutil, stat, subprocess, sys, tarfile, tempfile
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
def both(pair):
    first, second = volume(pair[0]), volume(pair[1]); need(not set(first) & set(second), "두 볼륨에 같은 이름의 파일이 있습니다")
    return {**first, **second}
def keys(held): return json.loads(held["api.json"])["identity"]["jwks_file"].rsplit("/", 1)[1]  # refreshed inside the running server
def same(folder, held):
    return all((folder / n).is_file() and not (folder / n).is_symlink() and (folder / n).read_bytes() == raw for n, raw in held.items() if n != keys(held))
def exists(name): return name in docker("volume", "ls", "--format", "{{.Name}}").decode().split()
def turn():
    path = STATE / "leaf-rotation-batch.json"
    if not os.path.lexists(path): return "first", "founded"
    journal = json.loads(private(path)); need(journal["phase"] in ("switched", "finalized"), "갱신이 NB-141 앞입니다. 서버 인증서를 바꾼 뒤에 합니다")
    return "renewed", "renewed-" + journal["batchDigest"][:12]
def tries(tag): return sorted((int(m[1]), p) for p in HOME.glob(tag + "-*") if (m := re.fullmatch(re.escape(tag) + r"-([1-9][0-9]?)", p.name)))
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
    step, given, source = sys.argv[1:]
    use, tag = turn()
    env, raw = environment(given); pair = volumes(raw); held = both(pair); trust = keys(held)
    pointers = [*TRUST.glob("workspace-profiles/*/*/source.path"), *TRUST.glob("remaining-four/workspace-profiles/*/*/source.path")]
    places = [Path(source)] if source != "auto" else [*(p / "config" for p in sorted(HOME.glob("[a-z]*"))), *(Path(p.read_text().strip()).parent for p in pointers)]
    fits = [p for p in places if p.is_dir() and same(private(p, True), held)]
    need(fits, "설정 폴더가 지금 서버의 설정과 다릅니다. 마지막 NB-154나 NB-185a에 적은 DIR을 적습니다")
    old = fits[-1]; entries = sorted(old.iterdir())
    files = {p.name: held[trust] if p.name == trust else private(p) for p in entries}
    parent = HOME.parent.lstat(); need(stat.S_ISDIR(parent.st_mode) and parent.st_uid == 0 and not parent.st_mode & 0o022, "위의 폴더를 다른 계정이 바꿀 수 있습니다")
    HOME.mkdir(mode=0o700, exist_ok=True); private(HOME, True)
    before = tries(tag); last = before[-1][1] if before else None
    noted = json.loads(private(last / "record.json")) if last else {}
    fresh = last and (noted["environment"], noted["sha256"]) == (str(env), sha(raw)) and not any(map(exists, (*made(last), made(last)[1] + "-observer"))) and {p.name for p in (last / "config").iterdir()} == set(files) and same(last / "config", files)
    if last and not fresh and step == "make":
        need(made(last) != pair, "서버가 이미 이 폴더의 설정으로 만들어져 있습니다. 새로 만들 까닭이 없으면 그대로 둡니다: " + last.name)
        need(not all(map(exists, (*made(last), made(last)[1] + "-observer"))), "NB-154까지 끝난 폴더가 있습니다. NB-197의 source와 NB-301로 이어 갑니다: " + last.name)
        need(False, "NB-154가 이 폴더를 고치다 멈췄습니다. STEP=again으로 다시 붙입니다: " + last.name)
    observer = volume(pair[1] + "-observer").get("runtime.dsn")
    known = [env.parent / "runtime.dsn", *(Path(json.loads(private(p))["dsn"] or "/none") for p in HOME.glob("[a-z]*/record.json"))]
    dsn = next((p for p in known if p.is_file() and not p.is_symlink() and private(p) == observer), None)
    if fresh: new = last; print("앞에서 만든 사본을 그대로 씁니다")
    else:
        new = HOME / f"{tag}-{before[-1][0] + 1 if before else 1}"; need(not os.path.lexists(new), "이미 있는 이름입니다: " + str(new))
        part = Path(tempfile.mkdtemp(prefix=".new-", dir=HOME))
        try:
            (part / "config").mkdir(mode=0o700)
            for name, data in files.items(): put(part / "config" / name, data)
            put(part / "record.json", (json.dumps(dict(environment=str(env), sha256=sha(raw), source=str(old), dsn=str(dsn) if dsn else None, use=use)) + "\n").encode())
            sync(part / "config"); sync(part); place(part, new)
        finally:
            if part.exists(): shutil.rmtree(part)
    need({p.name: private(p) for p in (new / "config").iterdir() if p.name != trust} == {n: d for n, d in files.items() if n != trust}, "사본이 원본과 다릅니다")
    a, w = made(new)
    print("원본", old, "파일", len(files)); print("지금 환경 파일", env)
    print("\nNB-154에 적을 값"); [print("  " + k + "=" + v) for k, v in dict(USE=use, STATE=str(STATE), DIR=str(new / "config"), DSN_FILE=str(dsn) if dsn else "NB-231이 만든 runtime.dsn의 절대 경로", IMAGE=box("control-plane")["Image"] + "  (승인된 backend 이미지와 같은지 봅니다)", API_VOLUME=a, WORKER_VOLUME=w).items()]
    print("CONFIG_COPY_READY", new.name)
try: main()
except (OSError, ValueError, KeyError, TypeError, StopIteration, tarfile.TarError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + " " + str(getattr(error, "filename", "") or "") + ")") from None
PY
)
