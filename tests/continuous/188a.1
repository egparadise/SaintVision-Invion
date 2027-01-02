( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<check, apply, undo 가운데 하나>'
ENV_FILE='<저장소를 켤 때 쓴 환경 파일의 절대 경로>'
[[ $STEP =~ ^(check|apply|undo)$ ]] || { echo '중단: STEP을 고치세요' >&2; exit 2; }
umask 077; ulimit -c 0; files "${REPO:?}/tools/attest_part_writer.py" "$REPO/deploy/intranet/storage/product-policy.json"
readenv "$ENV_FILE" STEP PYTHON_BIN
while read -r v; do case "$v" in PATH|HOME|LANG|LC_ALL|DOCKER_HOST|DOCKER_CONFIG|DOCKER_CONTEXT|MINIO_ROOT_USER|MINIO_ROOT_PASSWORD) ;; *) export -n "$v";; esac; done < <(compgen -e) # 나머지 비밀 값은 아래로 넘기지 않음
"$PYTHON_BIN" -I -B - "$STEP" "$REPO" <<'PY'
import datetime, hashlib, json, os, re, secrets, subprocess, sys, types, urllib.request
from pathlib import Path
step, repo = sys.argv[1], Path(sys.argv[2])
ADMIN = {k: os.environ.pop(k, "") for k in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD")} # 여기서 켜는 명령은 이 값을 물려받지 않음
sys.path[:0] = [str(repo / "services/control-plane/src"), str(repo / "tools")]
import attest_part_writer as attest
from inv.s3_client import S3Client, S3Config
HOME, BUCKET, PREFIX, POLICY = Path("/etc/saintvision/upload"), "saintvision-objects", "saintvision/product", "saintvision-product"
HELD, RECORD, DIRECT = HOME / "object-store.json", HOME / "storage-account.json", "http://127.0.0.1:9000"
def stop(text, code=2):
    print("중단: " + text, file=sys.stderr); raise SystemExit(code)
def docker(*args, what, feed=None, ok=(0,)):
    done = subprocess.run(["docker", *args], input=feed, capture_output=True, timeout=60)
    if done.returncode not in ok:
        stop("읽지 못했습니다: " + what)
    return done
def mc(*args, feed="", ok=True, mount=()):
    alias = "http://%s:%s@127.0.0.1:9000\n" % tuple(attest.quote(ADMIN[k], safe="") for k in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"))
    done = subprocess.run(["docker", "run", "--pull=never", "--rm", "-i", "--network", "host", *mount, "--entrypoint", "/bin/sh", attest.IMAGE, "-ec",
                           'read -r MC_HOST_local; export MC_HOST_local; exec mc --json "$@"', "sh", *args], input=(alias + feed).encode(), capture_output=True, timeout=30)
    if ok and done.returncode:
        stop("저장소 명령이 실패했습니다: " + " ".join(args[:3]), 1)
    rows = []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        try: rows.append(json.loads(line))
        except ValueError: pass
    return rows if ok else (done.returncode, rows)
def credential(raw, what):
    try:
        value = json.loads(raw); assert set(value) == {"accessKeyId", "secretAccessKey"} and all(isinstance(v, str) and v for v in value.values())
    except (ValueError, AssertionError):
        stop(what + "의 형식이 다릅니다")
    return value
def private(path):
    info = os.lstat(path)
    if not os.path.isfile(path) or os.path.islink(path) or info.st_uid or info.st_mode & 0o077:
        stop(str(path) + "는 root만 읽는 일반 파일이어야 합니다")
    return path.read_bytes()
def server():
    """The credential of the server that exists now, running or stopped. None: no server, or results in a local folder."""
    seen = docker("inspect", "--type", "container", "--format", "{{json .Mounts}}", "saintvision-control-plane", what="서버", ok=(0, 1))
    if seen.returncode:
        return None
    volume = [m.get("Name") for m in json.loads(seen.stdout) if m["Destination"] == "/run/saintvision"]
    reader = docker("inspect", "--type", "container", "--format", "{{.Image}}", "saintvision-postgres", what="DB 컨테이너").stdout.decode().strip()
    def cat(name):
        return docker("run", "--rm", "--pull=never", "--network", "none", "--read-only", "--user", "65532:65532", "--entrypoint", "/bin/cat", "--mount",
                      f"type=volume,source={volume[0]},target=/c,readonly,volume-nocopy", reader, "/c/" + name, what="서버 설정").stdout
    if len(volume) != 1 or not volume[0]:
        stop("서버의 설정 볼륨을 찾지 못했습니다")
    store = (json.loads(cat("api.json")).get("configurationReadiness") or {}).get("objectStore")
    return credential(cat(Path(store["credentialFile"]).name), "서버의 저장소 접속 파일") if store else None
def put(path, value):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(json.dumps(value).encode()); out.flush(); os.fsync(out.fileno())
def keep(record):
    """Replace our own record in one step. Only what a command confirmed is written here."""
    fresh = RECORD.with_name(RECORD.name + "." + secrets.token_hex(8)); put(fresh, record); os.replace(fresh, RECORD)
def bucket_made():
    return next((r.get("lastModified") for r in mc("ls", "local") if r.get("key") == BUCKET + "/"), None)
def policy_now():
    """Who made which policy when, and what it says. None: there is no such policy."""
    code, rows = mc("admin", "policy", "info", "local", POLICY, ok=False)
    if code:
        if "NoSuchPolicy" in json.dumps(rows) or "does not exist" in json.dumps(rows): return None
        stop("저장소 정책을 읽지 못했습니다")
    info = rows[0]["policyInfo"]
    return dict(approved=attest.normalize(info["Policy"]) == attest.normalize(json.loads((repo / "deploy/intranet/storage/product-policy.json").read_bytes())), made=[info.get("CreateDate"), info.get("UpdateDate")])
def clean(bucket, name):
    """Remove exactly the one random name this run wrote, with every version of it."""
    mc("rm", "--versions", "--force", f"local/{bucket}/{name}", ok=False)
    code, rows = mc("ls", "--versions", f"local/{bucket}/{name}", ok=False)
    left = any(r.get("key") for r in rows) or (bool(code) and "does not exist" not in json.dumps(rows))
    print("PROBE_LEFT" if left else "PROBE_REMOVED", bucket + "/" + name)
def verify(key):
    attest.os = types.SimpleNamespace(environ=dict(ADMIN, INV_OBJECT_STORE_ENDPOINT=DIRECT, INV_OBJECT_STORE_BUCKET=BUCKET, INV_OBJECT_STORE_PREFIX=PREFIX, INV_OBJECT_STORE_ACCESS_KEY_ID=key["accessKeyId"])) # 점검 함수만 읽음. 자식 명령에는 가지 않음
    try: attest.audit()
    except Exception: stop("제품의 쓰기 계정 점검을 통과하지 못했습니다. STEP=undo로 되돌리고 알립니다", 1)
    data = secrets.token_bytes(64); digest = hashlib.sha256(data).hexdigest(); mark = "nb188-probe-" + secrets.token_hex(16)
    def client(bucket): return S3Client(S3Config(DIRECT, bucket, key["accessKeyId"], key["secretAccessKey"], "us-east-1"))
    mine, name, left, good = client(BUCKET), f"{PREFIX}/{mark}", [], False
    try:
        left.append((BUCKET, name))
        wrote, read = mine.put(name, data, digest).status, mine.get(name)
        gone = mine.delete(name).status
        if wrote == 200 and gone == 204 and mine.get(name).status in (403, 404): left.remove((BUCKET, name))
        good = wrote == 200 and read.status == 200 and read.body == data and not left
        for bucket, path in ((BUCKET, mark), ("saintvision-pitr", "pilot/" + mark)):
            left.append((bucket, path))
            if client(bucket).put(path, data, digest).status in (403, 404): left.remove((bucket, path))
            else: good = False
    except OSError: good = False
    for bucket, path in left: clean(bucket, path)
    if not good:
        stop("새 계정의 쓰기, 읽기, 지우기 또는 범위 밖 거절이 기대와 다릅니다. PROBE_LEFT가 있으면 그 이름을 적습니다. STEP=undo로 되돌리고 알립니다", 1)
    print("WRITER_SCOPE ok")
for k in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
    if not ADMIN[k] or "\n" in ADMIN[k]:
        stop("환경 파일에 저장소 관리자 값이 없습니다: " + k)
docker("image", "inspect", attest.IMAGE, what="승인된 mc 이미지. 먼저 적재합니다")
try:
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(DIRECT + "/minio/health/live", timeout=5) as r: assert r.status == 200
except Exception:
    import socket, ssl
    try:
        c = ssl._create_unverified_context()
        with c.wrap_socket(socket.create_connection(("127.0.0.1", 9000), 5)) as s: print("STORAGE_TLS_ALREADY", hashlib.sha256(s.getpeercert(True)).hexdigest())
    except OSError: stop("저장소가 127.0.0.1:9000에서 답하지 않습니다")
    stop("저장소가 이미 TLS를 씁니다. 기존 인증서와 신뢰를 바꾸지 않았습니다. 위 지문을 알립니다", 3)
if HOME.exists() and (HOME.is_symlink() or os.lstat(HOME).st_uid or os.lstat(HOME).st_mode & 0o022):
    stop("/etc/saintvision/upload는 root 소유이고 다른 계정이 쓸 수 없어야 합니다")
held = credential(private(HELD), "object-store.json") if os.path.lexists(HELD) else None
record = json.loads(private(RECORD)) if os.path.lexists(RECORD) else None
now, rows = server(), mc("admin", "user", "list", "local")
users = {u["accessKey"]: u.get("policyName", "") for u in rows if "accessKey" in u}
product = [k for k, p in users.items() if p == POLICY]
if step == "undo":
    if not record or not held or record["accessKeyId"] != held["accessKeyId"]:
        stop("이 블록이 만든 기록이 없습니다. 아무것도 바꾸지 않았습니다", 3)
    if now and now["accessKeyId"] == held["accessKeyId"]:
        stop("서버 설정이 이 계정을 씁니다. 먼저 이전 설정으로 서버를 되돌립니다", 3)
    if any(os.path.lexists(HOME / n) for n in ("audit.env", "tls.env")):
        stop("관문이 남아 있습니다. 먼저 NB-188c를 STEP=undo로 붙입니다", 3)
    if held["accessKeyId"] in users:
        mc("admin", "user", "remove", "local", held["accessKeyId"])
    # 만든 것이 확인되고 그때 그대로인 것만 없앤다. 하나라도 다르거나 모르면 남긴다.
    made, rule, born = record["created"], policy_now(), bucket_made()
    if not rule: kept = ["policy none"]
    elif not made.get("policy") or rule["made"] != made["policy"] or not rule["approved"] or any(p == POLICY and k != held["accessKeyId"] for k, p in users.items()): kept = ["policy kept, not proved ours"]
    else: mc("admin", "policy", "remove", "local", POLICY); kept = ["policy removed"]
    if not born: kept.append("bucket none")
    elif not made.get("bucket") or born != made["bucket"]: kept.append("bucket kept, not proved ours")
    else: kept.append("bucket kept, not empty" if mc("rb", "local/" + BUCKET, ok=False)[0] else "bucket removed")
    if held["accessKeyId"] in {u.get("accessKey") for u in mc("admin", "user", "list", "local")}:
        stop("계정이 남아 있습니다", 1)
    away = HOME / ("undone-account-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")); away.mkdir(mode=0o700)
    for path in (HELD, RECORD): os.rename(path, away / path.name)
    print("STORAGE_ACCOUNT_UNDONE", ", ".join(kept)); raise SystemExit
gaps = []
if any(p not in (POLICY, "saintvision-pitr") for p in users.values()) or any(u.get("userStatus") != "enabled" for u in rows if "accessKey" in u):
    gaps.append("저장소에 허용한 두 종류가 아니거나 꺼진 계정이 있음. 제품의 쓰기 점검이 거절함")
if any(r.get("groups") or r.get("groupName") for r in mc("admin", "group", "list", "local")):
    gaps.append("저장소에 계정 그룹이 있음")
if any(i.get("stsKeys") or i.get("svcaccs") for i in mc("admin", "accesskey", "ls", "local", "--all")):
    gaps.append("저장소에 따로 발급한 접속 키가 있음")
if len(product) > 1 or sum(p == "saintvision-pitr" for p in users.values()) > 1:
    gaps.append("같은 정책의 계정이 둘 이상임")
rule = policy_now(); has_policy = bool(rule)
if has_policy and not rule["approved"]:
    gaps.append("saintvision-product 정책이 승인된 것과 다름")
has_bucket = bool(bucket_made())
if has_bucket:
    if mc("version", "info", "local/" + BUCKET)[0].get("versioning") != {"status": "", "MFADelete": ""}:
        gaps.append("saintvision-objects 버킷에서 버전 관리를 켠 적이 있음")
    if mc("anonymous", "get-json", "local/" + BUCKET)[0].get("permission") != "private":
        gaps.append("saintvision-objects 버킷이 로그인 없이 열려 있음")
mode = None
if product[:1] and held and product[0] == held["accessKeyId"]: mode = "same"
elif product[:1] and not held and now and product[0] == now["accessKeyId"]: mode = "server"
elif product[:1]: gaps.append("쓰기 계정은 있으나 그 비밀 값이 object-store.json에도 서버 설정에도 없음")
elif held and record and record["accessKeyId"] == held["accessKeyId"]: mode = "resume"
elif held: gaps.append("object-store.json이 있으나 저장소에 그 계정이 없음")
elif record: gaps.append("storage-account.json만 남아 있음")
else: mode = "new"
print("ACCOUNT_NOW", mode or "-", "bucket", "yes" if has_bucket else "no", "policy", "yes" if has_policy else "no", "pitr", "yes" if "saintvision-pitr" in users.values() else "no",
      "server", "same" if now and mode == "server" else "other" if now else "none")
for gap in gaps: print("GAP", gap)
if gaps: stop("위의 것을 먼저 정해야 합니다. 아무것도 바꾸지 않았습니다", 3)
if step == "check":
    print("STORAGE_ACCOUNT_USABLE"); raise SystemExit
if mode in ("same", "server"):
    verify(held or now); print("STORAGE_ACCOUNT_READY", mode); raise SystemExit
if mode == "new":
    if not HOME.parent.exists(): HOME.parent.mkdir(); os.chmod(HOME.parent, 0o755)
    HOME.mkdir(mode=0o700, exist_ok=True)
    held = {"accessKeyId": secrets.token_hex(10), "secretAccessKey": secrets.token_hex(20)}
    record = {"accessKeyId": held["accessKeyId"], "created": {}}; put(HELD, held); put(RECORD, record)
# mb는 이미 있는 버킷이면 실패하므로, 성공했다면 이번에 만든 것이다.
if not has_bucket: mc("mb", "local/" + BUCKET); record["created"]["bucket"] = bucket_made(); keep(record)
if not has_policy:
    if policy_now(): stop("그 사이에 다른 곳에서 같은 이름의 정책을 만들었습니다. 덮어쓰지 않았습니다. STEP=check부터 다시 합니다", 3)
    mc("admin", "policy", "create", "local", POLICY, "/policy.json", mount=("--mount", f"type=bind,source={repo}/deploy/intranet/storage/product-policy.json,target=/policy.json,readonly"))
    record["created"]["policy"] = policy_now()["made"]; keep(record)
if held["accessKeyId"] not in users: mc("admin", "user", "add", "local", feed="%(accessKeyId)s\n%(secretAccessKey)s\n" % held)
mc("admin", "policy", "attach", "local", POLICY, "--user", held["accessKeyId"])
verify(held); print("STORAGE_ACCOUNT_READY", mode)
PY
)
