( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
STEP='<table 또는 make>'
NODE1='<NB-190a가 낸 node1의 값. 프로세서 수:메모리 바이트>'
NODE2='<NB-190a가 낸 node2의 값>'
NODE3='<NB-190a가 낸 node3의 값>'
NODE4='<NB-190a가 낸 node4의 값>'
NODE5='<NB-190b가 낸 node5의 값. 프로세서 수:Docker 메모리:Windows 메모리>'
PUBLIC='<NB-232가 만든 설정 폴더의 renewal-public.json 절대 경로>'
TABLE_SHA='<승인된 표의 TABLE_SHA256 64자. table이면 none>'
OUT='<파일 다섯 개를 둘 새 보호 폴더의 절대 경로. table이면 none>'
files "$PUBLIC"
for v in "$NODE1" "$NODE2" "$NODE3" "$NODE4"; do [[ $v =~ ^[1-9][0-9]{0,3}:[1-9][0-9]{6,14}$ ]] || { echo '중단: NODE1~NODE4는 프로세서 수:메모리 바이트입니다' >&2; exit 2; }; done
[[ $NODE5 =~ ^[1-9][0-9]{0,3}:[1-9][0-9]{6,14}:[1-9][0-9]{6,14}$ ]] || { echo '중단: NODE5는 프로세서 수:Docker 메모리:Windows 메모리입니다' >&2; exit 2; }
case "$STEP" in
  table) [ "$TABLE_SHA $OUT" = 'none none' ] || { echo '중단: table에서는 TABLE_SHA와 OUT에 none을 적습니다' >&2; exit 2; } ;;
  make) [[ $TABLE_SHA =~ ^[0-9a-f]{64}$ && $OUT = /* && ! -e $OUT && ! -L $OUT ]] && [ "$(stat -c '%u:%a' -- "$(dirname -- "$OUT")")" = 0:700 ] || { echo '중단: 승인된 표의 해시와, root 소유 0700 폴더 안의 아직 없는 OUT이 필요합니다' >&2; exit 2; } ;;
  *) echo '중단: STEP은 table 또는 make입니다' >&2; exit 2 ;;
esac
LIVE="$(docker exec -i saintvision-worker python -B - <<'PY'
import base64, json
from pathlib import Path
from cryptography.hazmat.primitives.serialization import load_pem_private_key
files = json.loads(Path("/run/saintvision-worker/worker.json").read_bytes())["renewal"]["keyFiles"]
print(json.dumps([base64.b64encode(load_pem_private_key(Path(f).read_bytes(), None).public_key().public_bytes_raw()).decode() for f in files]))
PY
)" || { echo '중단: 지금 worker의 갱신 키를 읽지 못했습니다. 새 서버가 켜져 있어야 합니다' >&2; exit 2; }
"$PYTHON_BIN" -B - "$STEP" "$PUBLIC" "$LIVE" "${REPO:?}" "$TABLE_SHA" "$OUT" "$NODE1" "$NODE2" "$NODE3" "$NODE4" "$NODE5" <<'PY'
import hashlib, json, os, subprocess, sys
from pathlib import Path
step, public, live, repo, approved, out, *sizes = sys.argv[1:]
GIB = 1 << 30
def stop(text):
    raise SystemExit("중단: " + text)
def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
given = json.loads(Path(public).read_bytes())
if set(given) != {"renewalPublicKeys"} or [k.get("state") for k in given["renewalPublicKeys"]] != ["active"] or [k["publicKey"] for k in given["renewalPublicKeys"]] != json.loads(live):
    stop("공개키가 지금 worker가 쓰는 갱신 키와 다릅니다")
raw = (Path(repo) / "deploy/release/training-profile.example.json").read_bytes()
profile = json.loads(raw)
rows, limits = [], {}
for n, size in enumerate(sizes, 1):
    cpu, memory, *windows = map(int, size.split(":"))
    processors = {"전체에서 2개 남김": (cpu - 2) * 1000, "전체의 절반": cpu * 500}
    amounts = {"절반": memory // 2, "Docker에 2 GiB 남김" if windows else "8 GiB 남김": memory - (2 if windows else 8) * GIB}
    if windows:
        amounts["Windows에 8 GiB 남김"] = windows[0] - 8 * GIB
    why_cpu, why_memory = min(processors, key=processors.get), min(amounts, key=amounts.get)
    c, m = processors[why_cpu], amounts[why_memory]
    jobs = 1 if n == 3 else 3
    need_cpu, need_memory = jobs * profile["max_cpu_millis"], jobs * profile["max_memory_bytes"]
    if c < need_cpu or m < need_memory:
        stop(f"node{n}의 한도가 승인된 실행 프로필 {jobs}개의 합보다 작습니다. 프로세서 {c}/{need_cpu}, 메모리 {m}/{need_memory}. 값을 바꾸지 말고 총괄에게 알립니다")
    limits[f"node{n}"] = dict(protocols=[1, 2], maxConcurrent=jobs, totalCpuMillis=c, maxCpuMillisPerExecution=c, totalMemoryBytes=m, maxMemoryBytesPerExecution=m,
                              maxWallSeconds=profile["max_timeout_seconds"], maxLeaseWindowSeconds=50, renewalPublicKeys=given["renewalPublicKeys"])
    rows.append([f"node{n}", size, c, why_cpu, m, why_memory, jobs, need_cpu, need_memory])
from inv.generated.models import NodeExecutionLimitsV2
for value in limits.values():
    NodeExecutionLimitsV2(**{k: v for k, v in value.items() if k not in ("protocols", "renewalPublicKeys")})
table = hashlib.sha256(canonical([rows, limits, hashlib.sha256(raw).hexdigest()])).hexdigest()
print("실행 프로필", profile["version"], "프로세서", profile["max_cpu_millis"], "메모리", profile["max_memory_bytes"], "시간", profile["max_timeout_seconds"])
print("자리 | 읽은 자원 | 프로세서(1000이 1개) | 근거 | 메모리 바이트 | 근거 | 동시 실행 | 프로필을 그만큼 더한 프로세서와 메모리 | 초")
for name, size, c, why_cpu, m, why_memory, jobs, need_cpu, need_memory in rows:
    print(name, "|", size, "|", c, "|", why_cpu, "|", m, "|", why_memory, "|", jobs, "|", need_cpu, need_memory, "|", profile["max_timeout_seconds"])
print("RENEWAL_PUBLIC", hashlib.sha256(canonical(given)).hexdigest())
print("TABLE_SHA256", table)
if step == "table":
    raise SystemExit
if table != approved:
    stop("승인된 표와 다릅니다. 파일을 만들지 않았습니다")
home = Path(out + ".new-" + os.urandom(6).hex()); home.mkdir(mode=0o700)
for name, value in limits.items():
    data = canonical(value)
    with os.fdopen(os.open(home / (name + ".json"), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(data); f.flush(); os.fsync(f.fileno())
def settle(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
settle(home)
made = home.stat().st_ino; subprocess.run(["mv", "-T", "-n", "--", home, out], check=True)
if home.exists() or Path(out).stat().st_ino != made: stop("OUT이 그사이 생겼습니다")
settle(Path(out).parent)
for name, value in limits.items(): print("LIMITS", name, hashlib.sha256(canonical(value)).hexdigest())
PY
echo "NODE_LIMITS_OK $STEP"
)
