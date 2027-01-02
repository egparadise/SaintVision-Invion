( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
DIR='<auto. NB-185a 뒤이면 NB-185a에 적은 DIR>'
BINDINGS='<NB-159가 만든 bindings.json의 절대 경로>'
filled "$DIR" "$BINDINGS"; [[ $DIR =~ ^(auto$|/) ]] || { echo '중단: DIR은 auto나 절대 경로입니다' >&2; exit 2; }; files "$BINDINGS"
"${PYTHON_BIN:?}" -I -B - "$DIR" "$BINDINGS" "${REPO:?}" <<'PY'
import ctypes, hashlib, io, json, os, re, stat, subprocess, sys, tarfile, uuid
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
def place(part, path):  # one rename that never replaces anything
    sync(path.parent); libc = ctypes.CDLL(None, use_errno=True); done = libc.renameat2(-100, os.fsencode(part), -100, os.fsencode(path), 1)
    need(done == 0, "그사이 같은 이름이 생겼거나 놓지 못했습니다: " + str(path)); sync(path.parent)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def sync(path):
    at = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(at)
    finally: os.close(at)
def flat(value, at=""):
    rows = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else None
    if rows is None or not value: return {at: value}
    return {k: v for name, item in rows for k, v in flat(item, at + (f"[{name}]" if isinstance(value, list) else ("." if at else "") + name)).items()}
def main():
    given, source, repo = sys.argv[1:]; bindings = Path(source); paper = private(bindings); doc = json.loads(paper)
    if given == "auto":
        before = tries(turn()[1]); need(before, "이번 단계의 설정 사본이 없습니다. NB-300부터 합니다"); new = before[-1][1] / "config"; pair = made(before[-1][1])
    else:
        new = Path(given); pair = volumes(private(CURRENT)); need(pair, "current.env에서 새 볼륨 이름을 읽지 못했습니다. NB-185a를 먼저 합니다")
    need(all(map(exists, (*pair, pair[1] + "-observer"))), "새 볼륨 셋이 다 만들어지지 않았습니다. NB-154나 NB-185a가 끝났는지 봅니다: " + " ".join(pair))
    config, api, worker = checked(repo, new, pair, "DIR을 확인하고, 맞으면 알립니다")
    tenant, epoch = (str(uuid.UUID(doc[k])) for k in ("tenant", "epoch")); need(config["identity"]["tenant_id"] == tenant, "NB-159의 결과와 설정의 조직이 다릅니다")
    space = config["workspace"]; nodes = [t["nodeId"] for t in (space, *space["destinations"])]; named = {row["nodeId"] for row in doc["bindings"].values()}
    need(len(named) == 5 and len(nodes) == len(set(nodes)) and len(nodes) in (4, 5) and set(nodes) <= named, "설정의 노드가 NB-159의 결과와 다릅니다")
    home = (TRUST if len(nodes) == 5 else TRUST / "remaining-four") / "workspace-profiles" / tenant / epoch; pointer = home / "source.path"
    need(not os.path.lexists(home / "source.path.pending"), "끝나지 않은 NB-197의 기록이 있습니다. 지우지 말고 알립니다: " + str(home / "source.path.pending"))
    old, last = "absent", None
    if os.path.lexists(pointer): raw = private(pointer); old, last = sha(raw), Path(raw.decode().strip())
    elif len(nodes) == 4: last = Path(private(TRUST / "workspace-profiles" / tenant / epoch / "source.path").decode().strip())
    elif given == "auto": last = Path(json.loads(private(new.parent / "record.json"))["source"]) / "api.json"
    print("노드", len(nodes), "볼륨", *pair)
    if last == new / "api.json": print("NB-197의 source가 이미 이 폴더를 가리킵니다")
    elif last:
        print("앞 설정", last.parent)
        for name, now in (("api.json", api), ("worker.json", worker)):
            a, b = flat(json.loads(private(last.parent / name))), flat(json.loads(now)); rows = sorted(k for k in {*a, *b} if k not in a or k not in b or a[k] != b[k])
            print(" ", name, "달라진 항목", len(rows)); [print("    " + re.sub(r"[^\w.\[\]-]", "?", k)) for k in rows[:40]]
            if len(rows) > 40: print("    그 밖에", len(rows) - 40)
    need((private(new / "api.json"), private(new / "worker.json"), private(bindings)) == (api, worker, paper), "읽는 사이에 파일이 바뀌었습니다")
    print("\nNB-197의 source에 적을 값"); [print("  " + k + "=" + v) for k, v in dict(DIR=str(new), API_SHA=sha(api), WORKER_SHA=sha(worker), BINDINGS=str(bindings), BINDINGS_SHA=sha(paper), OLD=old).items()]
    print("이 값은 지금 있는 파일의 것입니다. 승인이 아닙니다. 설정 검토자가 세 파일을 보고 따로 적은 해시와 같을 때만 NB-197에 적습니다"); print("SOURCE_VALUES_SHOWN", len(nodes))
try: main()
except (OSError, ValueError, KeyError, TypeError, StopIteration, tarfile.TarError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + " " + str(getattr(error, "filename", "") or "") + ")") from None
PY
)
