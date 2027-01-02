( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<check, env, make 가운데 하나>'
OLD_ENV='<지금 서버를 켤 때 쓴 환경 파일의 절대 경로>'
IMAGE='<승인된 backend 이미지의 sha256: ID>'
ORIGIN='<포털 주소. https:// 로 시작하고 끝에 /가 없음>'
POLICY='<허가를 갱신할 승인된 정책 이름>'
PROFILE='<허가를 갱신할 승인된 실행 프로필 이름>'
SPACE='<옛 설정에 작업 공간이 있으면 keep, 없으면 later>'
BUSINESS='<옛 설정에 업무 기능이 있으면 keep, 없으면 on>'
STORE='<check가 S0_DECISION에 낸 STORE. remote, start, local 가운데 하나>'
STORE_KEY='<NB-188이 만든 object-store.json의 절대 경로. 없으면 none>'
MINIO='<옛 환경 파일에 INV_MINIO_IMAGE가 있으면 none, 없으면 승인된 저장소@sha256:64자>'
# 아래는 make에서 쓴다. env는 NEW_ENV만 쓴다. check에서는 고치지 않아도 된다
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
[[ $STEP =~ ^(check|env|make)$ ]] || { echo '중단: STEP은 check, env, make 가운데 하나입니다' >&2; exit 2; }
files "$OLD_ENV"; [[ $ORIGIN =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || { echo '중단: ORIGIN 형식이 아닙니다' >&2; exit 2; }
[[ $IMAGE =~ ^sha256:[0-9a-f]{64}$ ]] || { echo '중단: IMAGE는 sha256: 뒤에 64자여야 합니다' >&2; exit 2; }
for v in "$POLICY" "$PROFILE"; do [[ $v =~ ^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$ ]] || { echo '중단: POLICY와 PROFILE을 적으세요' >&2; exit 2; }; done
[[ $SPACE =~ ^(keep|later)$ && $BUSINESS =~ ^(keep|on)$ ]] || { echo '중단: SPACE는 keep 또는 later, BUSINESS는 keep 또는 on입니다' >&2; exit 2; }
[[ $STORE =~ ^(remote|start|local)$ ]] || { echo '중단: STORE는 remote, start, local 가운데 하나입니다' >&2; exit 2; }
[ "$STORE_KEY" = none ] || files "$STORE_KEY"
[[ $MINIO =~ ^(none|[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64})$ ]] || { echo '중단: MINIO는 none 또는 저장소@sha256:64자입니다' >&2; exit 2; }
if [ "$STEP" != check ]; then
  NEWS=("$NEW_ENV"); [ "$STEP" = env ] || NEWS+=("$DIR")
  for p in "${NEWS[@]}"; do
    [[ $p = /* && ! -e $p && ! -L $p ]] || { echo '중단: DIR과 NEW_ENV는 아직 없는 절대 경로여야 합니다' >&2; exit 2; }
    [ "$(stat -c '%u:%a' -- "$(dirname -- "$p")")" = 0:700 ] || { echo '중단: 새 폴더와 새 파일의 부모는 root 소유 0700이어야 합니다' >&2; exit 2; }
  done
fi
if [ "$STEP" = make ]; then
  files "$CA" "$CERT" "$KEY" "$PRODUCT" "$JWKS" "$DSN_FILE"
  [ "$API_VOLUME" != "$WORKER_VOLUME" ] || { echo '중단: 두 볼륨 이름이 같습니다' >&2; exit 2; }
  for v in "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do
    [[ $v =~ ^[a-z][a-z0-9_-]{2,90}$ ]] || { echo '중단: 볼륨 이름을 고치세요' >&2; exit 2; }
    FOUND="$(docker volume ls -q --filter "name=^$v\$")"; [ -z "$FOUND" ] || { echo "중단: 이미 있는 볼륨입니다: $v" >&2; exit 2; }
  done
fi
"$PYTHON_BIN" -I -B - "$STEP" "$OLD_ENV" "$IMAGE" "$ORIGIN" "$CA" "$CERT" "$KEY" "$PRODUCT" "$JWKS" "$DIR" "$NEW_ENV" "$API_VOLUME" "$WORKER_VOLUME" "${REPO:?}" "$POLICY" "$PROFILE" "$SPACE" "$BUSINESS" "$MINIO" "$STORE" "$STORE_KEY" <<'PY'
import base64, datetime, hashlib, json, os, re, subprocess, sys, time
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
step, old_env, image, origin = sys.argv[1:5]
repo, policy, profile, space_choice, business_choice, minio, store_choice, store_key = sys.argv[14:22]
API, WORK, DATA = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/"
OLD_API = {"identity", "allowedOrigins", "workspace", "business", "modelRegistryPolicy", "modelVerifier", "placementShortCommit",
           "configurationReadiness", "buildCapsuleProviderId", "buildPlanAuthority", "storageSample"}
OLD_WORKER = {"tenantId", "tls", "outputRoot", "buildExecution"}
NEW = [OLD_API | {"approvalLogin", "userUploads"}, OLD_WORKER | {"renewal", "lanes"}]
def stop(text):
    raise SystemExit("중단: " + text)
text = Path(old_env).read_text("utf-8")
def line(name):
    found = list(re.finditer(r"(?m)^((?:export )?" + name + r"=)(['\"]?)([a-z][a-z0-9_-]{2,90})\2[ \t]*\r?$", text))
    if len(found) != 1 or len(re.findall(r"(?m)^\s*(?:export\s+)?" + name + r"=", text)) != 1:
        stop(name + " 줄이 환경 파일에 정확히 한 번 있어야 합니다")
    return found[0]
def docker(*args, what="Docker"):
    done = subprocess.run(["docker", *args], capture_output=True, timeout=90)
    if done.returncode:
        stop("읽지 못했습니다: " + what)
    return done.stdout
def about(container, form):
    return docker("inspect", "--type", "container", "--format", form, container, what=container).decode().strip()
def accepted(name):
    # The source is read, never imported: nothing of the server runs here.
    code = ("import ast,json,importlib.util as u,pathlib\n"
            "root=pathlib.Path(u.find_spec('inv').submodule_search_locations[0])\n"
            "def sets(tree): return [{c.value for c in n.elts} for n in ast.walk(tree) if isinstance(n,ast.Set) and all(isinstance(c,ast.Constant) for c in n.elts)]\n"
            "app=[n for n in ast.parse((root/'app.py').read_text('utf-8-sig')).body if isinstance(n,ast.FunctionDef) and n.name=='create_configured_app']\n"
            "api=[s for s in sets(app[0]) if {'identity','allowedOrigins'}<=s]\n"
            "work=[sets(n.value) for n in ast.parse((root/'worker.py').read_text('utf-8-sig')).body if isinstance(n,ast.Assign) and n.targets[0].id=='WORKER_KEYS']\n"
            "assert len(app)==len(api)==len(work)==len(work[0])==1\n"
            "print(json.dumps([sorted(api[0]),sorted(work[0][0])]))")
    return [set(row) for row in json.loads(docker("run", "--rm", "--network", "none", "--read-only", "--user", "65532:65532", "--entrypoint", "python", name, "-c", code, what="이미지의 설정 키 목록"))]
def load(name, container, root):
    volume = line(name)[3]
    mounts = json.loads(about(container, "{{json .Mounts}}"))
    if [m.get("Name") for m in mounts if m["Destination"] == root] != [volume]:
        stop("환경 파일의 볼륨이 " + container + "가 실제로 쓰는 볼륨과 다릅니다")
    code = ("import base64,json,pathlib;print(json.dumps({p.name:base64.b64encode(p.read_bytes()).decode() "
            "for p in pathlib.Path('/old').iterdir() if p.is_file() and not p.is_symlink()}))")
    # The whole configuration passes through this output. Without a log driver it reaches this process only.
    raw = docker("run", "--rm", "--log-driver=none", "--network", "none", "--read-only", "--user", "65532:65532", "--mount",
                 f"type=volume,source={volume},target=/old,readonly,volume-nocopy", image, "python", "-c", code)
    return {name: base64.b64decode(value) for name, value in json.loads(raw).items()}
for container in ("saintvision-control-plane", "saintvision-worker"):
    if accepted(about(container, "{{.Image}}")) != [OLD_API, OLD_WORKER]:
        stop("옛 이미지가 받는 설정 키가 0074와 다릅니다: " + container)
if accepted(image) != NEW:
    stop("새 이미지가 받는 설정 키가 이 블록의 표와 다릅니다")
first, second = load("INV_CONFIG_VOLUME", "saintvision-control-plane", API), load("INV_WORKER_CONFIG_VOLUME", "saintvision-worker", WORK)
if "api.json" not in first or "worker.json" not in second:
    stop("api.json이나 worker.json이 없습니다")
if set(first) & set(second):
    stop("두 볼륨에 같은 이름의 파일이 있어 한 폴더에 담을 수 없습니다")
held = {**first, **second}
api, worker = json.loads(held["api.json"]), json.loads(held["worker.json"])
for name, now, old, new in (("api.json", api, OLD_API, NEW[0]), ("worker.json", worker, OLD_WORKER, NEW[1])):
    for key in sorted(new | set(now)):
        print("KEY", name, key, "0074", "yes" if key in old else "no", "new", "yes" if key in new else "no", "now", "yes" if key in now else "no")
    if set(now) - old:
        stop("옛 서버가 받지 않는 키가 옛 설정에 있습니다: " + name + " " + " ".join(sorted(set(now) - old)))
gaps, wanted = [], {}
def base(value):
    return value.rsplit("/", 1)[1]
space = api.get("workspace") or {}
targets = [space, *space.get("destinations", [])] if space else []
if ("workspace" in api) != (space_choice == "keep"):
    gaps.append("SPACE가 옛 설정과 다름. 지금 작업 공간(workspace): " + ("있음" if "workspace" in api else "없음"))
if (api.get("business") is True) != (business_choice == "keep"):
    gaps.append("BUSINESS가 옛 설정과 다름. 지금 업무 기능(business): " + ("켜짐" if api.get("business") is True else "없음"))
ready, waiting = api.get("configurationReadiness") or {}, False
STORE = dict(providerId="s3-compatible-v1", endpoint="http://minio:9000", bucket="saintvision-objects", region="us-east-1", credentialFile=API + "/object-store.json", prefix="saintvision/product")
def ask(sql, what):
    return docker("exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "saintvision-postgres", "psql", "-U", "postgres", "-d", "saintvision", "-X", "-v", "ON_ERROR_STOP=1", "-Atc", sql, what=what).decode().strip()
def refused():
    """Why the object store cannot take the first result. Reads one absent object and writes nothing."""
    if api.get("buildCapsuleProviderId") == "local-bounded-v1":
        return "빌드 묶음(buildCapsuleProviderId)이 로컬 폴더를 씀"
    if store_key == "none":
        return "전용 쓰기 계정의 접속 파일이 없음"
    key = json.loads(Path(store_key).read_bytes())
    if set(key) != {"accessKeyId", "secretAccessKey"} or not all(isinstance(v, str) and v for v in key.values()):
        return "접속 파일의 형식이 다름"
    code = ("import json,sys,urllib.error,urllib.request,uuid\n"
            "from inv.s3_client import HttpResponse,S3Client,S3Config\n"
            "class Seen:\n"
            " def request(self,method,url,headers,body):\n"
            "  try:\n"
            "   with urllib.request.urlopen(urllib.request.Request(url,method=method,headers=headers),timeout=8) as r: return HttpResponse(r.status,{},b'')\n"
            "  except urllib.error.HTTPError as e: return HttpResponse(e.code,{},e.read(4096))\n"
            "s,k=json.load(sys.stdin)\n"
            "r=S3Client(S3Config(s['endpoint'],s['bucket'],k['accessKeyId'],k['secretAccessKey'],s['region']),Seen()).get(s['prefix']+'/absent-'+uuid.uuid4().hex)\n"
            "print('USABLE' if r.status==404 and b'<Code>NoSuchKey</Code>' in r.body else 'NO_BUCKET' if b'NoSuchBucket' in r.body else 'REFUSED')\n")
    network = list(json.loads(about("saintvision-minio", "{{json .NetworkSettings.Networks}}")))
    done = subprocess.run(["docker", "run", "--rm", "-i", "--network", network[0], "--read-only", "--user", "65532:65532", image, "python", "-c", code],
                          input=json.dumps([STORE, key]).encode(), capture_output=True, timeout=90)
    said = done.stdout.decode().strip()
    return {"USABLE": "", "NO_BUCKET": "버킷 saintvision-objects가 없음"}.get(said, "이 계정으로 저장소를 읽지 못함")
if "objectStore" in ready:
    store, same = "remote", (ready["objectStore"].get("bucket"), ready["objectStore"].get("prefix")) == (STORE["bucket"], STORE["prefix"])
    print("STORE_CASE 1 이미 저장소를 씀.", "파일 올리기를 계획대로 켬" if same else "버킷이나 앞 경로가 쓰기 증거 도구가 확인하는 것과 달라 파일 올리기를 켤 수 없음. 총괄에게 알림")
else:
    folder = Path(DATA + "objects")
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        stop("결과 폴더가 보통 폴더가 아닙니다")
    def failed(error):
        raise error
    files = sum(len(names) + sum((Path(at) / n).is_symlink() for n in folders) for at, folders, names in os.walk(folder, onerror=failed)) if folder.exists() else 0
    rows = int(ask("SELECT count(*) FROM inv.storage_objects WHERE provider_id='local-bounded-v1' AND state<>'deleted'", "DB의 결과 기록"))
    unmet = "파일 올리기를 켜지 않음. S17의 파일 항목과 05의 9~11은 미충족"
    if rows or files:
        store = "local"; print("STORE_CASE 3 로컬 폴더에 결과가 있음. DB", rows, "파일", files, unmet)
    else:
        why = refused(); store = "local" if why else "start"; waiting = bool(why) and "buildCapsuleProviderId" not in why
        print("STORE_CASE 2 로컬 폴더를 쓰지만 결과가 없음. DB 0 파일 0", "S4에서 저장소로 시작함" if not why else "저장소로 시작할 수 없음: " + why + ". " + ("파일 올리기를 켤 것이면 S4 전에 NB-188의 계정 준비를 마치고 STORE_KEY를 적어 check를 다시 붙임. 켜지 않기로 정했을 때만 STORE=local" if waiting else unmet))
if store_choice != store:
    gaps.append("STORE가 지금 상태와 다름. 적을 값: " + store)
print("S0_DECISION SPACE=" + ("keep" if "workspace" in api else "later"), "BUSINESS=" + ("keep" if api.get("business") is True else "on"), "STORE=" + store, *(["STORE_PENDING"] if waiting else []))
if "workspace" not in api:
    left = []
    for name in ("working", "restore"):
        folder = Path(DATA + name)
        if folder.is_symlink() or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
            left.append(name)
    rows = ask("SELECT " + " + ".join(f"(SELECT count(*) FROM inv.workspace_{name})" for name in ("checkouts", "edits", "restores", "starts", "resumptions")), "DB의 작업 공간 기록")
    if rows != "0":
        left.append("DB 기록 " + rows + "개")
    if left:
        gaps.append("작업 공간 설정은 없는데 작업 데이터가 남아 있음: " + ", ".join(left))
for key in ("modelVerifier", "storageSample"):
    if key in api and "workspace" not in api:
        gaps.append(key + "는 새 서버에서 작업 공간 설정이 있어야 함")
if "modelVerifier" in api:
    print("NOTICE modelVerifier는 노드 번호에 묶입니다. NB-154 전에 새 노드 번호로 다시 정해야 합니다")
if profile != json.loads((Path(repo) / "deploy/release/training-profile.example.json").read_bytes())["version"]:
    gaps.append("PROFILE이 후보의 실행 프로필 이름과 다름")
if any(t["policyVersion"] != policy for t in targets):
    gaps.append("POLICY가 작업 공간의 정책 이름과 다름")
if worker.get("outputRoot", DATA + "objects") != DATA + "objects":
    gaps.append("결과 저장 경로(outputRoot)가 새 서버가 받는 경로와 다름")
if worker["tenantId"] != api["identity"]["tenant_id"]:
    gaps.append("api.json과 worker.json의 조직이 다름")
if api["identity"].get("client_ids") != ["sv-portal"] or api["identity"].get("audience") != "sv-api":
    gaps.append("보통 로그인 목록(client_ids)이 sv-portal 하나가 아니거나 audience가 sv-api가 아님. 지금 목록: " + json.dumps(api["identity"].get("client_ids"), ensure_ascii=True))
if api.get("business", True) is not True:
    gaps.append("업무 기능(business)이 꺼진 채로 적혀 있음")
for name, root in (("working", "workingRoot"), ("objects", "snapshotObjectRoot"), ("restore", "restoreRoot")):
    if space and space.get(root) != DATA + name:
        gaps.append("작업 공간 경로가 다름: " + root)
if store != "start" and ("objectStore" in ready) == ("outputRoot" in worker):
    gaps.append("결과 저장 위치는 하나만 정해야 함")
added = {}
def given(name):
    rows = re.findall(r"(?m)^[ \t]*(?:export[ \t]+)?" + name + r"=[ \t]*(['\"]?)([^\r\n]*?)\1[ \t]*\r?$", text)
    if len(rows) > 1:
        stop(name + " 줄이 환경 파일에 두 번 있습니다")
    return rows[0][1] if rows else ""
for name, container, root in (("INV_POSTGRES_VOLUME", "saintvision-postgres", "/var/lib/postgresql/data"), ("INV_MINIO_VOLUME", "saintvision-minio", "/data")):
    live = [m["Name"] for m in json.loads(about(container, "{{json .Mounts}}")) if m["Destination"] == root and m["Type"] == "volume"]
    if len(live) != 1 or given(name) not in ("", live[0]):
        gaps.append(name + "이 지금 " + container + "가 쓰는 볼륨과 다름")
    elif not given(name):
        added[name] = live[0]
server = given("INV_MINIO_IMAGE")
if bool(server) != (minio == "none"):
    gaps.append("MINIO가 옛 환경 파일과 다름. 지금 INV_MINIO_IMAGE 줄: " + ("있음" if server else "없음"))
elif (server or minio).removeprefix("docker.io/") not in [str(d).removeprefix("docker.io/") for d in json.loads(docker("image", "inspect", "--format", "{{json .RepoDigests}}", about("saintvision-minio", "{{.Image}}"), what="저장소 이미지"))]:  # Docker Hub omits its own name in some versions
    gaps.append("INV_MINIO_IMAGE가 지금 켜진 저장소의 이미지가 아님")
elif not server:
    added["INV_MINIO_IMAGE"] = minio
for name in sorted({"INV_RELEASE_COMPOSE_PROJECT"} | set(re.findall(r"\$\{([A-Z0-9_]+):\?", (Path(repo) / "docker-compose.prod.yml").read_text("utf-8")))):
    if name != "INV_MINIO_IMAGE" and name not in added and not given(name) and not name.endswith(("POSTGRES_VOLUME", "MINIO_VOLUME")):
        gaps.append("환경 파일에 새 서버가 요구하는 줄이 없음: " + name)
print("OLD_CONFIG files", len(held), "workspace", len(targets), "portalOrigin", "yes" if origin in api.get("allowedOrigins", []) else "will be added")
for gap in gaps:
    print("GAP", gap)
if gaps:
    stop("위의 부족한 것을 먼저 정해야 합니다. 아무것도 바꾸지 않았습니다")
def put(path, raw):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(raw); out.flush(); os.fsync(out.fileno())
def extended(text):
    if not added:
        return text
    lead = "export " if line("INV_CONFIG_VOLUME")[1].startswith("export ") else ""
    return text.rstrip("\r\n") + "\n" + "".join(lead + name + "=" + value + "\n" for name, value in added.items())
if step != "make":
    print("OLD_CONFIG_USABLE")
    print("ENV_TO_ADD" if step == "check" else "ENV_ADDED", *(added or ["none"]))
    if step == "env" and added:
        target = Path(sys.argv[11]); put(target.parent / ("." + target.name + ".draft"), extended(text).encode())
    raise SystemExit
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
if "nodeMtlsCaBundle" in ready:
    use(ready["nodeMtlsCaBundle"], ca)
use(api["identity"]["jwks_file"], jwks)
receipt, renew = "product-receipt.pem", "renewal-key.pem"
if {receipt, renew, "renewal-public.json", *(["object-store.json"] if store == "start" else [])} & {*held, *wanted}:
    stop("새로 만들 파일의 이름이 옛 파일과 겹칩니다")
fresh = Ed25519PrivateKey.generate()
public = fresh.public_key()
wanted[receipt] = product.read_bytes()
wanted[renew] = fresh.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
wanted["renewal-public.json"] = (json.dumps({"renewalPublicKeys": [{"state": "active", "publicKey": base64.b64encode(public.public_bytes_raw()).decode()}]}) + "\n").encode()
if store == "start":
    worker.pop("outputRoot", None); ready.pop("objectStoreEndpoint", None)
    ready["objectStore"] = STORE; api["configurationReadiness"] = ready
    wanted["object-store.json"] = Path(store_key).read_bytes()
worker["renewal"] = dict(keyFiles=[WORK + "/" + renew], policyVersions=[policy], profileVersions=sorted({profile, *(t["profile"]["version"] for t in targets)}))
wanted["worker.json"] = (json.dumps(worker, ensure_ascii=False, indent=1) + "\n").encode()
if business_choice == "on":
    api["business"] = True
api["approvalLogin"] = dict(portalOrigin=origin, receiptKeyFile=API + "/" + receipt)
if origin not in api.setdefault("allowedOrigins", []):
    api["allowedOrigins"].append(origin)
wanted["api.json"] = (json.dumps(api, ensure_ascii=False, indent=1) + "\n").encode()
home.mkdir(mode=0o700)
for name, raw in {**held, **wanted}.items():
    put(home / name, raw)
for name, volume in (("INV_CONFIG_VOLUME", sys.argv[12]), ("INV_WORKER_CONFIG_VOLUME", sys.argv[13])):
    row = line(name); text = text[:row.start()] + row[1] + volume + text[row.end():]
text = extended(text)
put(new_env.parent / ("." + new_env.name + ".draft"), text.encode())
print("S4_CONFIG_FILES_READY", len(held), "replaced", len(wanted), "STORE", store)
print("ENV_ADDED", *(added or ["none"]))
print("RENEWAL_KEY_ID", hashlib.sha256(public.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)).hexdigest()[:16])
print("서버 인증서 끝:", chain[0].not_valid_after_utc.isoformat(), "로그인 공개키 끝:", datetime.datetime.fromtimestamp(trust["expiresAt"], datetime.timezone.utc).isoformat())
PY
place() { mv -nT -- "$(dirname -- "$NEW_ENV")/.$(basename -- "$NEW_ENV").draft" "$NEW_ENV"; [ -f "$NEW_ENV" ] || { echo '중단: 새 환경 파일을 놓지 못했습니다' >&2; exit 1; }; }
if [ "$STEP" = env ]; then
  [ -e "$(dirname -- "$NEW_ENV")/.$(basename -- "$NEW_ENV").draft" ] || { echo 'ENV_COMPLETE 원본을 그대로 씁니다'; exit 0; }
  place; echo "ENV_READY $NEW_ENV"; exit 0
fi
[ "$STEP" = make ] || exit 0
run "$PYTHON_BIN" -B "${REPO:?}/tools/prepare_server_config.py" --directory "$DIR" --volume "$API_VOLUME" --worker-volume "$WORKER_VOLUME" --image "$IMAGE" --observer-dsn-file "$DSN_FILE"
place; echo "S4_CONFIG_READY $API_VOLUME $WORKER_VOLUME"
)
