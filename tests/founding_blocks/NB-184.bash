( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<check 또는 make>'
OLD_ENV='<지금 서버를 켤 때 쓴 환경 파일의 절대 경로>'
IMAGE='<승인된 backend 이미지의 sha256: ID>'
ORIGIN='<포털 주소. https:// 로 시작하고 끝에 /가 없음>'
# 아래는 make에서만 쓴다. check에서는 고치지 않아도 된다
CA='<S3의 루트 공개 인증서 파일>'
CERT='<S3의 임시 서버 인증서 파일. 발급 CA 인증서가 이어져 있음>'
KEY='<S3에서 만든 서버 개인키 파일>'
PRODUCT='<NB-145의 product.pem 절대 경로>'
JWKS='<새로 받아 대조한 로그인 공개키 묶음 jwks.json>'
DSN_FILE='<실행용 접속 문자열 파일의 절대 경로>'
DIR='<새로 만들 S4 설정 폴더의 절대 경로>'
NEW_ENV='<새로 만들 환경 파일의 절대 경로>'
API_VOLUME='<새 API 설정 볼륨 이름>'
WORKER_VOLUME='<새 worker 설정 볼륨 이름>'
[[ $STEP =~ ^(check|make)$ ]] || { echo '중단: STEP은 check 또는 make입니다' >&2; exit 2; }
files "$OLD_ENV"; [[ $ORIGIN =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || { echo '중단: ORIGIN 형식이 아닙니다' >&2; exit 2; }
[[ $IMAGE =~ ^sha256:[0-9a-f]{64}$ ]] || { echo '중단: IMAGE는 sha256: 뒤에 64자여야 합니다' >&2; exit 2; }
if [ "$STEP" = make ]; then
  files "$CA" "$CERT" "$KEY" "$PRODUCT" "$JWKS" "$DSN_FILE"
  for p in "$DIR" "$NEW_ENV"; do
    [[ $p = /* && ! -e $p && ! -L $p ]] || { echo '중단: DIR과 NEW_ENV는 아직 없는 절대 경로여야 합니다' >&2; exit 2; }
    [ "$(stat -c '%u:%a' -- "$(dirname -- "$p")")" = 0:700 ] || { echo '중단: 새 폴더와 새 파일의 부모는 root 소유 0700이어야 합니다' >&2; exit 2; }
  done
  [ "$API_VOLUME" != "$WORKER_VOLUME" ] || { echo '중단: 두 볼륨 이름이 같습니다' >&2; exit 2; }
  for v in "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do
    [[ $v =~ ^[a-z][a-z0-9_-]{2,90}$ ]] || { echo '중단: 볼륨 이름을 고치세요' >&2; exit 2; }
    FOUND="$(docker volume ls -q --filter "name=^$v\$")"; [ -z "$FOUND" ] || { echo "중단: 이미 있는 볼륨입니다: $v" >&2; exit 2; }
  done
fi
"$PYTHON_BIN" -I -B - "$STEP" "$OLD_ENV" "$IMAGE" "$ORIGIN" "$CA" "$CERT" "$KEY" "$PRODUCT" "$JWKS" "$DIR" "$NEW_ENV" "$API_VOLUME" "$WORKER_VOLUME" <<'PY'
import base64, datetime, json, os, re, subprocess, sys, time
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key
step, old_env, image, origin = sys.argv[1:5]
API, WORK = "/run/saintvision", "/run/saintvision-worker"
def stop(text):
    raise SystemExit("중단: " + text)
text = Path(old_env).read_text("utf-8")
def line(name):
    found = list(re.finditer(r"(?m)^((?:export )?" + name + r"=)(['\"]?)([a-z][a-z0-9_-]{2,90})\2[ \t]*\r?$", text))
    if len(found) != 1 or len(re.findall(r"(?m)^\s*(?:export\s+)?" + name + r"=", text)) != 1:
        stop(name + " 줄이 환경 파일에 정확히 한 번 있어야 합니다")
    return found[0]
def load(name, container, root):
    volume = line(name)[3]
    def docker(*args):
        done = subprocess.run(["docker", *args], capture_output=True, timeout=90)
        if done.returncode:
            stop("지금 서버의 설정을 읽지 못했습니다: " + container)
        return done.stdout
    mounts = json.loads(docker("inspect", "--type", "container", "--format", "{{json .Mounts}}", container))
    if [m.get("Name") for m in mounts if m["Destination"] == root] != [volume]:
        stop("환경 파일의 볼륨이 " + container + "가 실제로 쓰는 볼륨과 다릅니다")
    code = ("import base64,json,pathlib;print(json.dumps({p.name:base64.b64encode(p.read_bytes()).decode() "
            "for p in pathlib.Path('/old').iterdir() if p.is_file() and not p.is_symlink()}))")
    raw = docker("run", "--rm", "--network", "none", "--read-only", "--user", "65532:65532", "--mount",
                 f"type=volume,source={volume},target=/old,readonly,volume-nocopy", image, "python", "-c", code)
    return {name: base64.b64decode(value) for name, value in json.loads(raw).items()}
first, second = load("INV_CONFIG_VOLUME", "saintvision-control-plane", API), load("INV_WORKER_CONFIG_VOLUME", "saintvision-worker", WORK)
if "api.json" not in first or "worker.json" not in second:
    stop("api.json이나 worker.json이 없습니다")
if set(first) & set(second):
    stop("두 볼륨에 같은 이름의 파일이 있어 한 폴더에 담을 수 없습니다")
held = {**first, **second}
api, worker = json.loads(held["api.json"]), json.loads(held["worker.json"])
gaps, wanted = [], {}
def base(value):
    return value.rsplit("/", 1)[1]
space = api.get("workspace") or {}
targets = [space, *space.get("destinations", [])] if space else []
if not space:
    gaps.append("api.json에 작업 공간(workspace) 설정이 없음")
if api.get("business") is not True:
    gaps.append("api.json에 업무 기능(business) 설정이 없음")
renewal = worker.get("renewal") or {}
if worker["tenantId"] != api["identity"]["tenant_id"]:
    gaps.append("api.json과 worker.json의 조직이 다름")
if not renewal.get("keyFiles"):
    gaps.append("worker.json에 허가 갱신 키가 없음")
if any(t["profile"]["version"] not in renewal.get("profileVersions", []) or t["policyVersion"] not in renewal.get("policyVersions", []) for t in targets):
    gaps.append("worker.json의 갱신 목록에 지금 실행 프로필이나 정책이 없음")
if "sv-approval" in api["identity"].get("client_ids", []):
    gaps.append("승인 전용 클라이언트가 보통 로그인 목록에 있음")
for name, root in (("working", "workingRoot"), ("objects", "snapshotObjectRoot"), ("restore", "restoreRoot")):
    if space and space.get(root) != "/var/lib/saintvision/" + name:
        gaps.append("작업 공간 경로가 다름: " + root)
if ("objectStore" in (api.get("configurationReadiness") or {})) == ("outputRoot" in worker):
    gaps.append("결과 저장 위치는 하나만 정해야 함")
print("OLD_CONFIG files", len(held), "workspace", len(targets), "approvalLogin", "yes" if "approvalLogin" in api else "no",
      "portalOrigin", "yes" if origin in api.get("allowedOrigins", []) else "will be added")
for gap in gaps:
    print("GAP", gap)
if gaps:
    stop("위의 부족한 것을 먼저 정해야 합니다. 아무것도 바꾸지 않았습니다")
if step == "check":
    print("OLD_CONFIG_USABLE"); raise SystemExit
ca, cert, key, product, jwks, home, new_env = map(Path, sys.argv[5:12])
now = datetime.datetime.now(datetime.timezone.utc)
chain, roots = x509.load_pem_x509_certificates(cert.read_bytes()), x509.load_pem_x509_certificates(ca.read_bytes())
if chain[0].public_key() != load_pem_private_key(key.read_bytes(), None).public_key():
    stop("임시 서버 인증서와 개인키가 짝이 아닙니다")
try:
    for lower, upper in zip(chain, [*chain[1:], None]):
        if upper is None:
            upper = next(r for r in roots if r.subject == lower.issuer)
        lower.verify_directly_issued_by(upper)
except Exception:
    stop("임시 서버 인증서가 이 루트로 이어지지 않습니다")
if not all(c.not_valid_before_utc <= now < c.not_valid_after_utc for c in (*chain, *roots)):
    stop("기한이 지났거나 아직 시작하지 않은 인증서입니다")
trust = json.loads(jwks.read_bytes())
if trust.get("issuer") != api["identity"]["issuer"] or not time.time() + 3600 < trust.get("expiresAt", 0) <= time.time() + 7 * 86400:
    stop("로그인 공개키 묶음의 발급자나 기한이 맞지 않습니다")
def use(value, path):
    if wanted.setdefault(base(value), path.read_bytes()) != path.read_bytes():
        stop("한 파일 이름을 두 용도로 씁니다: " + base(value))
def tls(block):
    for field, path in (("ca_file", ca), ("certificate_file", cert), ("key_file", key)):
        use(block[field], path)
tls(worker["tls"])
for target in targets:
    tls(target["tls"])
ready = api.get("configurationReadiness") or {}
if "nodeMtlsCaBundle" in ready:
    use(ready["nodeMtlsCaBundle"], ca)
use(api["identity"]["jwks_file"], jwks)
past = (api.get("approvalLogin") or {}).get("receiptKeyFile")
receipt = base(past) if past else "product-receipt.pem"
if receipt in wanted or (not past and receipt in held):
    stop("제품 증명 키의 파일 이름이 다른 파일과 겹칩니다")
wanted[receipt] = product.read_bytes()
api["approvalLogin"] = dict(portalOrigin=origin, receiptKeyFile=API + "/" + receipt)
if origin not in api.setdefault("allowedOrigins", []):
    api["allowedOrigins"].append(origin)
wanted["api.json"] = (json.dumps(api, ensure_ascii=False, indent=1) + "\n").encode()
def put(path, raw):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(raw); out.flush(); os.fsync(out.fileno())
home.mkdir(mode=0o700)
for name, raw in {**held, **wanted}.items():
    put(home / name, raw)
for name, volume in (("INV_CONFIG_VOLUME", sys.argv[12]), ("INV_WORKER_CONFIG_VOLUME", sys.argv[13])):
    row = line(name); text = text[:row.start()] + row[1] + volume + text[row.end():]
put(new_env.parent / ("." + new_env.name + ".draft"), text.encode())
print("S4_CONFIG_FILES_READY", len(held), "replaced", len(wanted))
print("서버 인증서 끝:", chain[0].not_valid_after_utc.isoformat(), "로그인 공개키 끝:", datetime.datetime.fromtimestamp(trust["expiresAt"], datetime.timezone.utc).isoformat())
PY
[ "$STEP" = make ] || exit 0
run "$PYTHON_BIN" -B "${REPO:?}/tools/prepare_server_config.py" --directory "$DIR" --volume "$API_VOLUME" --worker-volume "$WORKER_VOLUME" --image "$IMAGE" --observer-dsn-file "$DSN_FILE"
mv -nT -- "$(dirname -- "$NEW_ENV")/.$(basename -- "$NEW_ENV").draft" "$NEW_ENV"; [ -f "$NEW_ENV" ] || { echo '중단: 새 환경 파일을 놓지 못했습니다' >&2; exit 1; }
echo "S4_CONFIG_READY $API_VOLUME $WORKER_VOLUME"
)
