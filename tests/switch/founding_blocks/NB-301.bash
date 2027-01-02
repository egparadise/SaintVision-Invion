( start || exit; umask 077
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
"${PYTHON_BIN:?}" -I -B - "${REPO:?}" <<'PY'
import ctypes, hashlib, io, json, os, re, stat, subprocess, sys, tarfile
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
def keys(held): return json.loads(held["api.json"])["identity"]["jwks_file"].rsplit("/", 1)[1]  # refreshed inside the running server
def checked(repo, folder, pair, then):
    """Each of the three volumes by itself, against the product's own list of what it holds, and the certificate at every place that is used."""
    sys.path.insert(0, repo + "/tools"); from prepare_server_config import collect, strict_json
    for p in private(folder, True).iterdir(): private(p)
    wanted, _, mine, _ = collect(folder); need(mine, "설정 폴더에 worker.json이 없습니다"); api, worker = wanted["api.json"], mine["worker.json"]; config, work = strict_json(api), strict_json(worker)
    need(config.get("workspace"), "작업 공간 설정이 없습니다. NB-154가 끝났는지 봅니다"); login = keys(wanted)
    at = lambda files, tls, field: files[tls[field].rsplit("/", 1)[1]]
    watch = {"observer.json": json.dumps(dict(tenantId=work["tenantId"])).encode(), **{n: at(mine, work["tls"], f) for f, n in (("ca_file", "ca.pem"), ("certificate_file", "client.pem"), ("key_file", "key.pem"))}, "runtime.dsn": None}
    for name, files in zip((*pair, pair[1] + "-observer"), (wanted, mine, watch)):
        held = volume(name); need(set(held) == set(files), f"볼륨의 파일 목록이 설정과 다릅니다. {then}: {name} 없음 {sorted(set(files) - set(held))} 더 있음 {len(set(held) - set(files))}")
        need(all(held[n] == raw for n, raw in files.items() if raw is not None and not (files is wanted and n == login)) and all(raw.strip() for raw in held.values()), f"볼륨의 내용이 설정 폴더와 다릅니다. {then}: {name}")
    places = [(mine, work["tls"]), *((wanted, t["tls"]) for t in (config["workspace"], *config["workspace"]["destinations"]))]
    for field, now in (("certificate_file", "control-cert.pem"), ("key_file", "control-key.pem"), ("ca_file", "ca.pem")):
        need(all(at(files, tls, field) == private(STATE / now) for files, tls in places), "설정이 쓰는 자리의 서버 인증서나 키, CA가 지금 것이 아닙니다: " + now)
    return config, api, worker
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
    use, tag = turn(); before = tries(tag); need(before, "이번 단계의 설정 사본이 없습니다. NB-300부터 합니다")
    private(HOME, True); new = before[-1][1]; a, w = made(new); target = new / "server.env"
    need(all(map(exists, (a, w, w + "-observer"))), "NB-154가 볼륨 셋을 다 만들지 않았습니다. 실패했으면 NB-300을 STEP=again으로 합니다: " + new.name)
    checked(sys.argv[1], new / "config", (a, w), "NB-300을 STEP=again으로 합니다")
    pointers = [*TRUST.glob("workspace-profiles/*/*/source.path"), *TRUST.glob("remaining-four/workspace-profiles/*/*/source.path")]
    need(any(p.read_text().strip() == str(new / "config/api.json") for p in pointers), "NB-197의 source가 아직 이 폴더를 가리키지 않습니다. NB-197부터 합니다")
    record = json.loads(private(new / "record.json"))
    def told(): print("\nNB-155에 적을 값"); [print("  " + k + "=" + v) for k, v in dict(ENV_FILE=str(target), API_VOLUME=a, WORKER_VOLUME=w).items()]; print("SERVER_ENV_READY", new.name)
    if os.path.lexists(target) and running()[:2] == (a, w):
        need(volumes(private(target)) == (a, w), "놓인 환경 파일의 볼륨이 다릅니다"); print("서버가 이미 이 설정으로 만들어져 있습니다. 파일을 바꾸지 않았습니다"); told(); return
    env, raw = environment(record["environment"])
    need(sha(raw) == record["sha256"], "NB-300이 본 뒤에 환경 파일이 바뀌었습니다. 까닭을 확인하고 NB-300을 STEP=again으로 합니다: " + str(env))
    fresh = raw
    for name, value in zip(NAMES, (a, w)): fresh, n = line(name).subn(lambda m: m[1] + m[2] + value.encode() + m[2] + m[4], fresh); need(n == 1, name + " 줄이 하나가 아닙니다")
    pairs = list(zip(raw.split(b"\n"), fresh.split(b"\n"), strict=True)); need(sum(x != y for x, y in pairs) == 2, "두 줄만 바뀌지 않았습니다")
    def read(path):  # what a shell gets from the file. Values stay in this process
        done = subprocess.run(["/bin/bash", "--norc", "--noprofile", "-c", 'set -a; . "$1" >/dev/null 2>&1 || exit 1; exec /usr/bin/env -0', "-", str(path)], env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        need(done.returncode == 0, "환경 파일을 읽지 못했습니다"); return {k: v for k, _, v in (x.partition(b"=") for x in done.stdout.split(b"\0") if x) if k != b"_"}
    part = new / (".server.env-" + os.urandom(6).hex()); put(part, fresh)
    try:
        one, two = read(env), read(part)
        need({k for k in {*one, *two} if one.get(k) != two.get(k)} == {n.encode() for n in NAMES} and [two[n.encode()].decode() for n in NAMES] == [a, w], "읽은 값 가운데 두 볼륨 말고도 달라진 것이 있습니다")
        if os.path.lexists(target): need(private(target) == fresh, "내용이 다른 환경 파일이 이미 있습니다. 지우지 말고 알립니다: " + str(target)); print("앞에서 만든 환경 파일이 그대로 있습니다")
        else: place(part, target)
    finally: part.unlink(missing_ok=True)
    sync(new); need(private(target) == fresh, "놓인 파일이 다릅니다")
    print("원본", env); print("달라진 줄 2:", *NAMES)
    told()
try: main()
except (OSError, ValueError, KeyError, TypeError, StopIteration, tarfile.TarError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + " " + str(getattr(error, "filename", "") or "") + ")") from None
PY
)
