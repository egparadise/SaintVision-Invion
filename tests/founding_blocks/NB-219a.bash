( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
ENV_FILE='<마지막 NB-154의 두 볼륨 이름을 적은 환경 파일의 절대 경로>'
TENANT='<조직 UUID>'
API_VOLUME='<그 NB-154에서 만든 API 설정 볼륨 이름>'
WORKER_VOLUME='<그 NB-154에서 만든 worker 설정 볼륨 이름>'
MINUTES='<API를 켜 둘 최대 분. 20부터 90까지>'
filled "$API_VOLUME" "$WORKER_VOLUME"; [[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: TENANT 형식이 아닙니다' >&2; exit 2; }
[[ $MINUTES =~ ^[2-9][0-9]$ ]] && [ "$MINUTES" -le 90 ] || { echo '중단: MINUTES는 20부터 90까지입니다' >&2; exit 2; }
cd "${REPO:?}"; readenv "$ENV_FILE" TENANT API_VOLUME WORKER_VOLUME MINUTES
[ "${INV_CONFIG_VOLUME-}" = "$API_VOLUME" ] && [ "${INV_WORKER_CONFIG_VOLUME-}" = "$WORKER_VOLUME" ] || { echo '중단: 환경 파일의 볼륨 이름이 NB-154와 다릅니다' >&2; exit 2; }
API=saintvision-control-plane
on() { docker ps -q --filter "name=^/$1\$"; }
off() { local c n; for c in "$@"; do n="$(on "$c")" || { echo '중단: 컨테이너 상태를 읽지 못했습니다' >&2; return 2; }; [ -z "$n" ] || { echo "중단: $c가 켜져 있습니다" >&2; return 2; }; done; }
quiet() { # 비상 정지, 임대, 보내는 중, 열린 작업 창
  local n; n="$(timeout 20 docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.resource_leases WHERE tenant_id='$TENANT' AND released_at IS NULL), (SELECT count(*) FROM inv.execution_deliveries WHERE tenant_id='$TENANT' AND phase IN ('queued','uncertain')), (SELECT count(*) FROM inv.execution_sessions WHERE tenant_id='$TENANT' AND node_state<>'stopped'))")" || { echo '중단: DB에서 상태를 읽지 못했습니다' >&2; return 2; }
  [ "$n" = 't 0 0 0' ] || { echo "중단: 배정 차단과 새 작업 0이 아닙니다(차단, 임대, 보내는 중, 열린 작업 창 순서): $n" >&2; return 3; }; }
off "$API" saintvision-worker saintvision-observer saintvision-control-plane-approval-only; quiet
inside() { docker run --rm --log-driver=none --pull=never --network none --read-only --user 65532:65532 --entrypoint /bin/cat --mount "type=volume,source=$API_VOLUME,target=/c,readonly,volume-nocopy" "$(docker inspect --type container --format '{{.Image}}' saintvision-postgres)" "/c/$1"; }
docker volume inspect "$API_VOLUME" "$WORKER_VOLUME" >/dev/null
NAMES="$(inside api.json | "$PYTHON_BIN" -I -c 'import json,re,sys
c=json.load(sys.stdin); w=c["workspace"]; names=[c["identity"]["jwks_file"].rsplit("/",1)[1], w["tls"]["certificate_file"].rsplit("/",1)[1]]
if c["identity"]["tenant_id"]!=sys.argv[1] or any(not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]{0,80}",n) for n in names): sys.exit(1)
print(*names)' "$TENANT")" || { echo '중단: 지금 설정을 읽지 못했습니다. API를 켜지 않았습니다' >&2; exit 3; }
KEYS="$(inside "${NAMES% *}" | base64 -w0)"; CERT="$(inside "${NAMES#* }" | base64 -w0)"
"$PYTHON_BIN" -B - "$REPO/tools" "$KEYS" "$CERT" "$MINUTES" <<'PY' || { echo '중단: 설정의 인증서나 로그인 공개키를 쓸 수 없습니다. NB-154부터 봅니다. API를 켜지 않았습니다' >&2; exit 3; }
import json, sys, time
from base64 import b64decode
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cryptography import x509
from node_transition_approval import TRUST, secure
keys, cert = b64decode(sys.argv[2]), b64decode(sys.argv[3]); need = int(sys.argv[4]) * 60 + 600
state = secure(Path(secure(TRUST / "layout-state").read_text("utf8").strip()))
if json.loads(secure(state / "leaf-rotation-batch.json").read_bytes())["phase"] != "finalized": raise SystemExit("갱신의 마감이 끝나지 않았습니다")
if cert != secure(state / "control-cert.pem").read_bytes(): raise SystemExit("설정의 서버 인증서가 지금 것이 아닙니다")
until = x509.load_pem_x509_certificates(cert)[0].not_valid_after_utc
if until < datetime.now(timezone.utc) + timedelta(seconds=need): raise SystemExit("서버 인증서가 먼저 끝납니다")
if json.loads(keys)["expiresAt"] < time.time() + need: raise SystemExit("로그인 공개키가 먼저 끝납니다")
print("API_CONFIG_CURRENT", until.strftime("%Y-%m-%dT%H:%M:%SZ"))
PY
COMPOSE=(docker compose --project-name "${INV_RELEASE_COMPOSE_PROJECT:?}" -f docker-compose.prod.yml)
case "${INV_LOCAL_MODELS:-0}" in 0) ;; 1) COMPOSE+=(-f deploy/release/local-models.compose.yml);; *) echo '중단: INV_LOCAL_MODELS가 0이나 1이 아닙니다' >&2; exit 2;; esac
case "${INV_UPLOAD_TLS:-0}" in 0) ;; 1) COMPOSE+=(-f deploy/release/pc3-upload-client.compose.yml);; *) echo '중단: INV_UPLOAD_TLS가 0이나 1이 아닙니다' >&2; exit 2;; esac
export INV_RELEASE_SOURCE_SHA="${APPROVED_SHA:?}"
DATA="$(docker inspect --format '{{.Id}} {{.State.StartedAt}}' saintvision-postgres saintvision-minio)"
ended() { # 어떻게 끝나든 API를 먼저 멈추고, 그다음에 화면에 쓴다
  local rc="$1"; trap '' HUP INT TERM PIPE; trap - EXIT
  docker stop -t 30 "$API" >/dev/null 2>&1 || :
  if ! { off "$API" saintvision-worker saintvision-observer && quiet; }; then echo '멈춘 뒤의 상태를 확인하지 못했습니다. NB-219b를 붙입니다' >&2; [ "$rc" != 0 ] || rc=3
  elif [ "$rc" = 0 ]; then echo "API_ONLY_STOPPED $(date -u +%FT%TZ)"; else echo "API를 멈췄습니다. 배정은 닫혀 있습니다. $(date -u +%FT%TZ)" >&2; fi
  echo "종료 코드 $rc"; exit "$rc"; }
sure '이탈 승인용으로 API만 켜기' "$APPROVED_SHA" '이탈 승인' true
trap 'ended $?' EXIT; trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
END=$(( SECONDS + MINUTES * 60 )); UNTIL="$(date -u -d "+$MINUTES minutes" +%FT%TZ)"
"${COMPOSE[@]}" up -d --no-build --pull=never --no-deps control-plane
OK=0; LIMIT=$(( SECONDS + 90 ))
while (( SECONDS < LIMIT )); do
  if [ -n "$(on "$API")" ] && curl --noproxy '*' -fsS -o /dev/null --max-time 5 http://127.0.0.1:8080/readyz; then OK=1; break; fi
  sleep 2
done
[ "$OK" = 1 ] || { echo '중단: 90초 안에 준비되지 않았습니다' >&2; exit 1; }
[ "$DATA" = "$(docker inspect --format '{{.Id}} {{.State.StartedAt}}' saintvision-postgres saintvision-minio)" ] || { echo '중단: 켜는 동안 데이터 서비스가 바뀌었습니다' >&2; exit 3; }
off saintvision-worker saintvision-observer; quiet
echo "API_ONLY_READY $UNTIL"
echo '승인을 마쳤거나 그만두려면 STOP을 적고 Enter를 누릅니다. 이 창을 닫으면 API가 멈춥니다.'
while (( SECONDS < END )); do
  LINE=''; RC=0; IFS= read -r -t 15 LINE </dev/tty || RC=$?
  if [ "$LINE" = STOP ]; then exit 0; fi
  [ "$RC" = 0 ] || [ "$RC" -gt 128 ] || { echo '중단: 이 창의 입력이 끊겼습니다' >&2; exit 4; }
  [ -n "$(on "$API")" ] || { echo '중단: API가 스스로 꺼졌습니다' >&2; exit 4; }
  off saintvision-worker saintvision-observer; quiet
done
echo '중단: 정한 시간이 지났습니다. 승인이 남았으면 다시 붙입니다' >&2; exit 4
)
