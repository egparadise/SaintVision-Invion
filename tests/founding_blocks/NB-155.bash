( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
ENV_FILE='<NB-154의 볼륨 이름을 적은 새 환경 파일의 절대 경로>'
RECEIPT='<S12에서 NB-193이 만든 receipt.json의 절대 경로>'
RECEIPT_SHA='<NB-193 화면에서 적은 receipt.json의 SHA-256 64자>'
NB193='<root 소유 0600인 release_receipt.py의 절대 경로>'
NB193_SHA='<승인 목록에 적힌 release_receipt.py의 SHA-256 64자>'
TENANT='<조직 UUID>'
API_VOLUME='<NB-154에서 만든 API 설정 볼륨 이름>'
WORKER_VOLUME='<NB-154에서 만든 worker 설정 볼륨 이름>'
files "$RECEIPT" "$NB193"; filled "$API_VOLUME" "$WORKER_VOLUME"; [[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
cd "${REPO:?}"; [[ $RECEIPT_SHA =~ ^[0-9a-f]{64}$ && $NB193_SHA =~ ^[0-9a-f]{64}$ && ${RECEIPT##*/} = receipt.json ]] || { echo '중단: 영수증의 이름이나 해시 형식이 다릅니다' >&2; exit 2; }
readenv "$ENV_FILE" RECEIPT RECEIPT_SHA NB193 NB193_SHA TENANT API_VOLUME WORKER_VOLUME
[ "${INV_CONFIG_VOLUME-}" = "$API_VOLUME" ] && [ "${INV_WORKER_CONFIG_VOLUME-}" = "$WORKER_VOLUME" ] || { echo '중단: 환경 파일의 볼륨 이름이 NB-154와 다릅니다' >&2; exit 2; }
PATH="${PYTHON_BIN%/*}:$PATH"; [ "$(command -v python)" = "$PYTHON_BIN" ] || { echo '중단: python이 PYTHON_BIN과 다릅니다' >&2; exit 2; }
unset INV_RELEASE_ROLLBACK_MANIFEST INV_RELEASE_LEGACY_FOUR INV_RECREATE_DATA
q() { docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
fleet() {
  local n
  n="$(q "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.node_channels WHERE tenant_id='$TENANT' AND enabled), (SELECT count(*) FROM inv.resource_leases WHERE tenant_id='$TENANT' AND released_at IS NULL))")" || { echo '중단: DB에서 상태를 읽지 못했습니다' >&2; return 2; }
  echo "차단, 켜진 노드 등록, 임대 순서: $n"; [ "$n" = "t $EXPECT 0" ]
}
NODES="$(q "SELECT coalesce(json_agg(node_id ORDER BY node_id),'[]') FROM inv.node_channels WHERE tenant_id='$TENANT' AND enabled")" || { echo '중단: DB에서 노드 등록을 읽지 못했습니다' >&2; exit 2; }
EXPECT=5
if [ "$("$PYTHON_BIN" -I -c 'import json,sys; print(len(json.loads(sys.argv[1])))' "$NODES")" != 5 ]; then
  "$PYTHON_BIN" -B - "$REPO/tools" "$TENANT" "$NODES" <<'PY' || { echo '중단: 켜진 등록이 다섯이 아니고, 빠진 노드의 서명된 이탈 마감과 현재 명단도 확인하지 못했습니다. 서버를 켜지 않았습니다' >&2; exit 3; }
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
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
try:
    known, active, gone = departed()
    if known["tenantId"] != sys.argv[2] or sorted(active) != json.loads(sys.argv[3]):
        raise ValueError("another membership")
except Exception as error:
    raise SystemExit("DEPARTURE_NOT_PROVED " + (str(error) if type(error) is ValueError else type(error).__name__))
print("DEPARTURE_PROVED active", len(active), "closed", len(gone))
PY
  EXPECT=4
fi
fleet || { echo "중단: 차단이 닫혀 있고 켜진 등록이 $EXPECT, 임대가 0이어야 합니다. 서버를 켜지 않았습니다" >&2; exit 3; }
for c in control-plane worker observer control-plane-approval-only; do FOUND="$(docker ps -q --filter "name=^/saintvision-$c\$")"; [ -z "$FOUND" ] || { echo "중단: saintvision-$c가 켜져 있습니다" >&2; exit 2; }; done
docker run --rm --pull=never --network none --read-only --user 65532:65532 --entrypoint /bin/cat --mount "type=volume,source=$API_VOLUME,target=/c,readonly,volume-nocopy" "$(docker inspect --type container --format '{{.Image}}' saintvision-postgres)" /c/api.json |
  "$PYTHON_BIN" -I -c 'import json,sys; w=json.load(sys.stdin).get("workspace") or {}; n={t["nodeId"] for t in [w, *w.get("destinations", [])]} if w else set(); print("WORKSPACE_NODES", len(n)); sys.exit(sorted(n) != json.loads(sys.argv[1]))' "$NODES" ||
  { echo '중단: 새 설정의 작업 공간이 켜진 노드와 다릅니다. NB-154부터 합니다. 서버를 켜지 않았습니다' >&2; exit 3; }
if docker run --rm --pull=never --network none --read-only --user 65532:65532 --entrypoint /bin/grep --mount "type=volume,source=$API_VOLUME,target=/c,readonly,volume-nocopy" "$(docker inspect --type container --format '{{.Image}}' saintvision-postgres)" -Eq '"userUploads": *true' /c/api.json; then
  [ "${INV_UPLOAD_TLS-}" = 1 ] || { echo '중단: 파일 올리기를 켠 설정인데 환경 파일에 INV_UPLOAD_TLS=1이 없습니다' >&2; exit 3; }
  INV_RELEASE_SOURCE_SHA="${APPROVED_SHA:?}" docker compose --project-name "${INV_RELEASE_COMPOSE_PROJECT:?}" -f docker-compose.prod.yml -f deploy/release/pc3-upload-client.compose.yml run --no-deps --pull never --rm -T control-plane python -B - <<'PY' || { echo '중단: 파일 올리기의 쓰기 증거가 없습니다. 32-file-uploads.md의 정기 작업부터 봅니다. 서버를 켜지 않았습니다' >&2; exit 3; }
import json, os, sys
from pathlib import Path
try:
    cfg = json.loads(Path(os.environ["INV_API_CONFIG"]).read_bytes())
    if cfg.get("userUploads") is not True or cfg.get("business") is not True: print("UPLOADS_OFF"); sys.exit(3)
    from inv.db import Database
    from inv.object_store_config import configured_object_store, parse_object_store_configuration
    from inv.user_upload_maintenance import check_deployment
    db = Database(os.environ["INV_RUNTIME_DSN"], recovery_epoch=os.environ["INV_RECOVERY_EPOCH"])
    check_deployment(db, cfg["identity"]["tenant_id"], configured_object_store(parse_object_store_configuration(cfg["configurationReadiness"]["objectStore"])))
    print("UPLOADS_PROVED")
except Exception as error:
    print("UPLOADS_NOT_PROVED", type(error).__name__); sys.exit(4)
PY
fi
export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA="${APPROVED_SHA:?}" INV_RELEASE_APPROVED_SHA="${APPROVED_SHA:?}" INV_RELEASE_BACKUP_RECEIPT="$RECEIPT"
export INV_WORKSPACE_BACKUP_DIR="${RECEIPT%/*}"
printf '%s  %s\n' "$NB193_SHA" "$NB193" | sha256sum -c - || { echo '중단: release_receipt.py가 승인된 파일이 아닙니다' >&2; exit 2; }
"$PYTHON_BIN" -I "$NB193" gate "$INV_WORKSPACE_BACKUP_DIR" "$RECEIPT_SHA" || { echo '중단: S12의 배포 영수증이 아니거나 그 뒤에 데이터 서비스가 다시 켜졌습니다. 서버를 켜지 않았습니다' >&2; exit 3; }
PF="$(bash deploy/release/pc3-services.sh preflight 2>&1)" || { printf '%s\n' "$PF" >&2; echo '중단: 사전 확인 실패. 서버를 켜지 않았습니다' >&2; exit 2; }
printf '%s\n' "$PF"; grep -Fxq 'Data recreation not required.' <<<"$PF" || { echo '중단: DB나 저장소를 다시 만들어야 한다고 나왔습니다. 서버를 켜지 않았습니다' >&2; exit 2; }
sure '창설 뒤 서버 켜기' "$APPROVED_SHA" '창설 마감 완료' bash deploy/release/pc3-services.sh up
SECONDS=0; OK=0
while (( SECONDS < 90 )); do
  A="$(docker inspect --format '{{.State.Status}}' saintvision-control-plane saintvision-worker | sort -u)"; H="$(docker inspect --format '{{.State.Health.Status}}' saintvision-observer)"
  if [ "$A" = running ] && [ "$H" = healthy ] && curl --noproxy '*' -fsS -o /dev/null --max-time 5 http://127.0.0.1:8080/readyz; then OK=1; break; fi
  sleep 2
done
[ "$OK" = 1 ] || { echo '중단: 90초 안에 준비되지 않았습니다. 로그를 보고 서버를 멈춥니다' >&2; exit 1; }
for c in control-plane worker observer; do docker inspect --format '{{.Name}} {{.Image}} {{.RestartCount}}' "saintvision-$c"; done
fleet || { echo '중단: 켠 뒤 상태가 다릅니다. PC5에서 비상 정지를 누르고 서버를 멈춥니다' >&2; exit 3; }
KEYS=/etc/saintvision/login-keys/login_keys.py; printf '%s  %s\n' 'f4d9ca5002ad746d0633f4e819ee1cda1ed6451a0eb5ee1e4879c5ec8a5e625f' "$KEYS" | sha256sum -c --status || { echo '중단: 로그인 공개키 도구가 없거나 승인된 파일이 아닙니다. NB-198a부터 봅니다. 여기서 멈췄습니다' >&2; exit 2; } # 로그인 공개키
"$PYTHON_BIN" -I -B "$KEYS" "${REPO:?}" need 72 # 로그인 공개키
echo "FOUNDED_SERVER_READY $(date -u +%FT%TZ)"
)
