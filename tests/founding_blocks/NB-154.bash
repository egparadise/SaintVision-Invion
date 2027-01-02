( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
USE='<S13이면 first, S14 뒤면 renewed>'
APPROVAL='<창설 원문 파일의 절대 경로>'
STATE='<창설에 쓴 상태 폴더의 절대 경로>'
DIR='<S4 설정 폴더를 복사한 새 폴더의 절대 경로>'
BINDINGS='<NB-159가 만든 bindings.json의 절대 경로>'
DSN_FILE='<실행용 접속 문자열 파일의 절대 경로>'
IMAGE='<승인된 backend 이미지의 sha256: ID>'
API_VOLUME='<새 API 설정 볼륨 이름>'
WORKER_VOLUME='<새 worker 설정 볼륨 이름>'
files "$APPROVAL" "$BINDINGS" "$DSN_FILE" "$DIR/api.json" "$DIR/worker.json" "$STATE/control-key.pem" "$STATE/signer-key.pem"
[[ $USE =~ ^(first|renewed)$ ]] || { echo '중단: USE는 first 또는 renewed입니다' >&2; exit 2; }
[[ $IMAGE =~ ^sha256:[0-9a-f]{64}$ ]] || { echo '중단: IMAGE는 sha256: 뒤에 64자여야 합니다' >&2; exit 2; }
[ "$(stat -c '%u:%a' -- "$DIR")" = 0:700 ] || { echo '중단: 설정 폴더는 root 소유 0700이어야 합니다' >&2; exit 2; }
for v in "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do
  [[ $v =~ ^[a-z][a-z0-9_-]{2,90}$ ]] || { echo '중단: 볼륨 이름을 고치세요' >&2; exit 2; }
  FOUND="$(docker volume ls -q --filter "name=^$v\$")"; [ -z "$FOUND" ] || { echo "중단: 이미 있는 볼륨입니다: $v" >&2; exit 2; }
done
KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' '44c177ebf4d4b3713b2ce9f013e75874f054cbbcd7fab58636a2d1e9e7d1c636' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다. 여기서 멈췄습니다' >&2; exit 2; } # 로그인 공개키
"$PYTHON_BIN" -I -B "$KEYS" "${REPO:?}" file 72 "$DIR/$("$PYTHON_BIN" -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["identity"]["jwks_file"].rsplit("/",1)[1])' "$DIR/api.json")" # 로그인 공개키
SCOPE="$("$PYTHON_BIN" -I -c 'import json,sys,uuid; d=json.load(open(sys.argv[1])); print(uuid.UUID(d["tenant"]),uuid.UUID(d["epoch"]))' "$APPROVAL")"; TENANT="${SCOPE% *}"; EPOCH="${SCOPE#* }"
CHANNELS="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "SELECT coalesce(json_object_agg(node_id,json_build_array(version,certificate_sha256)),'{}') FROM inv.node_channels WHERE tenant_id='$TENANT' AND recovery_epoch='$EPOCH' AND enabled")"
"$PYTHON_BIN" -B - "${REPO:?}/tools" "$APPROVAL" "$STATE" "$DIR" "$BINDINGS" "$USE" 3<<<"$CHANNELS" <<'PY'
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from node_founding_approval import parse
from node_transition_approval import digest, require, secure
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key
def departed():
    """Only closed, signed departures of the product may explain a missing device. Nothing is written."""
    from build_normal_renewal_pilot import RESULT
    from node_renewal_survivors import history, validate_inventory
    from node_transition_approval import TRUST, digest, require, secure
    root = secure(Path(secure(TRUST / "renewal-package").read_text("utf8").strip()))
    script = secure(root / "tools/lan_pilot.py")
    require(digest(script.read_bytes()) == RESULT, "normal renewal package differs")
    sys.path.insert(0, str(script.parent))
    import lan_pilot as pilot
    require(Path(pilot.__file__) == script, "wrong installed pilot")
    path = secure(Path(secure(TRUST / "layout-state").read_text("utf8").strip()))
    with pilot.leaf_writer(path / "leaf-rotation.lock"):
        state = pilot.load(path)
        with pilot.psycopg.connect(state["adminDSN"], connect_timeout=5) as conn:
            records = history(conn, state)
            require(records and all(archive is not None for _, _, archive in records.values()), "no closed departure")
            active = set(validate_inventory(conn, pilot, path, state, records))
            conn.rollback()
        inactive = {row["nodeId"] for row in pilot.configured_nodes(state) if row.get("credentialRevoked")}
        require(inactive == set(records) and not active & inactive and len(active) == 4 and len(inactive) == 1,
                "exactly one signed departure is accepted")
        return state, active, inactive
approval, state, home, source = map(Path, sys.argv[2:6])
channels = json.load(os.fdopen(3))
doc = parse(secure(approval).read_bytes())
members = {row["id"] for row in doc["members"].values()}
active, gone = members, set()
if sys.argv[6] == "renewed" and len(channels) < len(members):
    try:
        known, active, gone = departed()
        require((known["tenantId"], known["epoch"]) == (doc["tenant"], doc["epoch"]) and active | gone == members and active == set(channels), "another membership")
    except Exception as error:
        raise SystemExit("중단: 빠진 노드의 서명된 이탈 마감과 현재 명단을 확인하지 못했습니다. 적은 대수로는 넘어가지 않습니다 (" + (str(error) if type(error) is ValueError else type(error).__name__) + ")")
    print("DEPARTURE_PROVED active", len(active), "closed", len(gone))
fresh = {"ca_file": secure(state / "ca.pem"), "certificate_file": secure(state / "control-cert.pem"),
         "key_file": secure(state / "control-key.pem"), "signer": secure(state / "signer-key.pem")}
require(digest(fresh["ca_file"].read_bytes()) == doc["caDigest"], "chain differs")
leaf = x509.load_pem_x509_certificates(fresh["certificate_file"].read_bytes())[0]
require(leaf.public_key() == load_pem_private_key(fresh["key_file"].read_bytes(), None).public_key(), "server certificate and key differ")
if sys.argv[6] == "first":
    leaves = {row["id"]: row["leaf"] for row in doc["members"].values()}
    same = {node: row[1] for node, row in channels.items()} == leaves and not (state / "leaf-rotation-batch.json").exists()
else:
    journal = json.loads(secure(state / "leaf-rotation-batch.json").read_bytes())
    raw = secure(Path(journal["bundlePath"]) / "batch.json").read_bytes()
    batch = json.loads(raw)
    rows = {row["nodeId"]: [row["targetChannelVersion"], row["nextNodeCertificateSHA256"]] for row in batch["nodes"]}
    staged = set(journal["stagedNodeIds"])
    inside = active <= staged <= set(rows) <= members
    rows = {node: row for node, row in rows.items() if node not in gone}
    same = (journal["phase"] in ("switched", "finalized") and digest(raw) == journal["batchDigest"] and (batch["tenantId"], batch["recoveryEpoch"]) == (doc["tenant"], doc["epoch"])
            and inside and set(rows) == active and rows == channels
            and batch["nextControlCertificateSHA256"] == digest(leaf.public_bytes(Encoding.DER)))
if not same:
    raise SystemExit("중단: 창설 원문이나 갱신 기록이 지금 채널, 서버 인증서와 다릅니다. USE를 확인하세요")
api, worker = (json.loads((home / name).read_bytes()) for name in ("api.json", "worker.json"))
wanted = {}
def use(value, source):
    name = value.rsplit("/", 1)[1]
    require(wanted.setdefault(name, source) == source, "one file serves two purposes: " + name)
def tls(block):
    for key in ("ca_file", "certificate_file", "key_file"):
        use(block[key], fresh[key])
require(worker["tenantId"] == doc["tenant"] and api["identity"]["tenant_id"] == doc["tenant"], "another tenant")
tls(worker["tls"])
ready = api.get("configurationReadiness") or {}
if "nodeMtlsCaBundle" in ready:
    use(ready["nodeMtlsCaBundle"], fresh["ca_file"])
given = json.loads(secure(source).read_bytes())
require((given["tenant"], given["epoch"]) == (doc["tenant"], doc["epoch"]), "bindings of another founding")
bindings = given["bindings"]
if {slot: row["nodeId"] for slot, row in bindings.items()} != {slot: row["id"] for slot, row in doc["members"].items()}:
    raise SystemExit("중단: NB-159의 결과가 이 창설의 다섯 대와 다릅니다")
renewal = worker.get("renewal") or {}
space = api.get("workspace")
if space is None:
    if len(renewal.get("policyVersions", [])) != 1:
        raise SystemExit("중단: worker.json의 갱신 정책이 하나가 아니어서 작업 공간을 만들 수 없습니다")
    root, data = "/run/saintvision/workspace-", "/var/lib/saintvision/"
    space = api["workspace"] = dict(workingRoot=data + "working", snapshotObjectRoot=data + "objects", restoreRoot=data + "restore",
        policyVersion=renewal["policyVersions"][0], signingKeyFile=root + "signer.pem", tls=dict(ca_file=root + "ca.pem", certificate_file=root + "cert.pem", key_file=root + "key.pem"))
    require(not any((home / ("workspace-" + name + ".pem")).exists() for name in ("signer", "ca", "cert", "key")), "workspace file names are taken")
    print("WORKSPACE_MADE")
shared = {k: v for k, v in space.items() if k not in ("destinations", "gitRepositories", "snapshotObjectRoot", "restoreRoot")}
live = [slot for slot in ("node1", "node2", "node3", "node4", "node5") if bindings[slot]["nodeId"] in active]
space.update(bindings[live[0]])
space["destinations"] = [dict(shared, **bindings[slot]) for slot in live[1:]]
targets = [space, *space["destinations"]]
for target in targets:
    if target["profile"]["version"] not in renewal.get("profileVersions", []) or target["policyVersion"] not in renewal.get("policyVersions", []):
        raise SystemExit("중단: worker.json의 갱신 목록에 이 실행 프로필이나 정책이 없습니다")
    use(target["signingKeyFile"], fresh["signer"])
    tls(target["tls"])
receipt = (api.get("approvalLogin") or {}).get("receiptKeyFile")
if not receipt or receipt.rsplit("/", 1)[1] in wanted:
    raise SystemExit("중단: 제품 증명 키 설정이 없거나 다른 키와 이름이 겹칩니다")
ready = {name: path.read_bytes() for name, path in wanted.items()}
ready["api.json"] = (json.dumps(api, ensure_ascii=False, indent=1) + "\n").encode()
for name, raw in ready.items():
    stage = home / ("." + name + ".new")
    with os.fdopen(os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
        out.write(raw); out.flush(); os.fsync(out.fileno())
    os.replace(stage, home / name)
print("CONFIG_FILES_READY", len(wanted), "workspace", len(targets))
PY
run "$PYTHON_BIN" -B "$REPO/tools/prepare_server_config.py" --directory "$DIR" --volume "$API_VOLUME" --worker-volume "$WORKER_VOLUME" --image "$IMAGE" --observer-dsn-file "$DSN_FILE"
echo "SERVER_CONFIG_READY $API_VOLUME $WORKER_VOLUME"
)
