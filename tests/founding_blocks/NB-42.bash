( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 다시 붙입니다' >&2; exit 2; }
REVOKE_NODE='<회수할 노드 ID>'
REVOKE_REASON='<사유 다섯 가지 중 하나>'
API_VOLUME='<지금 서버 인증서가 든 API 설정 볼륨 이름. 키가 새어 급하면 none>'
WORKER_VOLUME='<그 볼륨과 함께 만든 worker 설정 볼륨 이름. 키가 새어 급하면 none>'
[[ $REVOKE_NODE =~ ^nod_[0-9A-HJKMNP-TV-Z]{26}$ ]] || { echo '중단: 노드 ID의 형식이 다릅니다' >&2; exit 2; }
if [ "$API_VOLUME:$WORKER_VOLUME" = none:none ]; then
  [ "$REVOKE_REASON" = key-compromise ] || { echo '중단: 볼륨을 확인하지 않고 회수하는 것은 키가 새었을 때(key-compromise)만 합니다' >&2; exit 2; }
  echo '주의: 서버 설정 볼륨을 확인하지 않습니다. 회수한 뒤에는 이탈 승인에 쓸 서버를 켤 길이 없어질 수 있습니다' >&2
  echo '다음에 할 일: 1) 서버가 돌고 있으면 멈추거나 다시 켜지 않습니다 2) 회수 결과와 진행 기록을 그대로 보관합니다 3) 바로 총괄에게 알립니다 4) 돌고 있는 서버가 있으면 그 서버로 이탈 승인을 이어 가고, 없으면 답을 받기 전에는 켜지 않습니다' >&2
else
  filled "$API_VOLUME" "$WORKER_VOLUME"
  docker volume inspect "$API_VOLUME" "$WORKER_VOLUME" >/dev/null || { echo '중단: 적은 볼륨이 없습니다. 회수하지 않았습니다' >&2; exit 3; }
  DB_IMAGE="$(docker inspect --type container --format '{{.Image}}' saintvision-postgres)"
  inside() { docker run --rm --log-driver=none --pull=never --network none --read-only --user 65532:65532 --entrypoint /bin/cat --mount "type=volume,source=$1,target=/c,readonly,volume-nocopy" "$DB_IMAGE" "/c/$2"; }
  pem() { "$PYTHON_BIN" -I -c 'import json,re,sys
c=json.load(sys.stdin); n=(c.get("workspace") or c)["tls"]["certificate_file"].rsplit("/",1)[1]
sys.exit(1) if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,80}",n) else print(n)'; }
  API_JSON="$(inside "$API_VOLUME" api.json)"; WORKER_JSON="$(inside "$WORKER_VOLUME" worker.json)"
  API_CERT="$(inside "$API_VOLUME" "$(pem <<<"$API_JSON")" | base64 -w0)"; WORKER_CERT="$(inside "$WORKER_VOLUME" "$(pem <<<"$WORKER_JSON")" | base64 -w0)"
  TENANT="$("$PYTHON_BIN" -I -c 'import json,sys,uuid; print(uuid.UUID(json.load(sys.stdin)["identity"]["tenant_id"]))' <<<"$API_JSON")"
  CHANNELS="$(docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "SELECT coalesce(json_object_agg(node_id,json_build_array(enabled,version)),'{}') FROM inv.node_channels WHERE tenant_id='$TENANT'")"
  "$PYTHON_BIN" -I - "${STATE:?}" "$REVOKE_NODE" "$TENANT" "$API_CERT" "$WORKER_CERT" "$CHANNELS" 3<<<"$API_JSON" <<'PY' || { echo '중단: 회수한 뒤에 켤 수 있는 서버 설정 볼륨이 아닙니다. 회수하지 않았습니다' >&2; exit 3; }
import hashlib, json, os, sys
from base64 import b64decode
from pathlib import Path
def need(ok, why):
    if not ok: raise SystemExit(why)
state, node, tenant = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
channels = json.loads(sys.argv[6]); api = json.load(os.fdopen(3))
need(node in channels, "이 조직에 등록된 노드가 아닙니다")
private = json.loads((state / "private-state.json").read_bytes())
need(private["tenantId"] == tenant, "상태 폴더와 볼륨의 조직이 다릅니다")
record = state / "leaf-rotation-batch.json"; phase = "none"
if record.exists():
    journal = json.loads(record.read_bytes()); phase = journal["phase"]
    need(phase in ("prepared", "staging", "staged", "switched", "finalized"), "갱신 단계를 알 수 없습니다")
    raw = (Path(journal["bundlePath"]) / "batch.json").read_bytes(); staged = set(journal["stagedNodeIds"])
    need(hashlib.sha256(raw).hexdigest() == journal["batchDigest"], "갱신 묶음과 진행 기록이 다릅니다")
    rows = {row["nodeId"]: row for row in json.loads(raw)["nodes"]}
    for name, (enabled, version) in channels.items():
        if enabled: need(name in rows and version == rows[name]["targetChannelVersion" if name in staged else "currentChannelVersion"], "DB의 등록 번호가 갱신 단계와 다릅니다: " + name)
after = phase in ("switched", "finalized")
print("갱신 단계:", phase, "· 서버 인증서를 바꾼 뒤" if after else "· 서버 인증서를 바꾸기 전")
now = (state / "control-cert.pem").read_bytes()
need(b64decode(sys.argv[4]) == now == b64decode(sys.argv[5]), "볼륨의 서버 인증서가 지금 것이 아닙니다. " + ("NB-154(renewed)로 새 볼륨부터 만듭니다" if after else "지금까지 쓰던 볼륨의 이름을 적습니다. NB-154를 다시 하지 않습니다"))
space = api.get("workspace") or {}; targets = {t["nodeId"] for t in (space, *space.get("destinations", []))} if space else set()
need(targets == {name for name, (enabled, _) in channels.items() if enabled} | {node}, "볼륨에 적힌 노드가 지금의 등록과 다릅니다")
print("REVOKE_VOLUME_READY", phase, len(targets))
PY
fi
sure '인증서 회수. 되돌릴 수 없음' "$REVOKE_NODE" "$REVOKE_REASON" "${PYTHON_BIN:?}" "${NORMAL:?}/tools/lan_pilot.py" --state "${STATE:?}" revoke-node-certificate --node-id "$REVOKE_NODE" --reason "$REVOKE_REASON"
)
