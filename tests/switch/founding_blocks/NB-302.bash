( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
GATE='<바로 뒤 NB-155에 적을 값. closed 또는 drained>'
[[ $GATE =~ ^(closed|drained)$ ]] || { echo '중단: GATE는 closed 또는 drained입니다' >&2; exit 2; }
q() { timeout 20 docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
boxes() { docker inspect --type container --format '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' saintvision-control-plane saintvision-worker saintvision-observer; }
data() { docker inspect --type container --format '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' saintvision-postgres saintvision-minio; }
nodes() { q "SELECT coalesce(json_agg(node_id ORDER BY node_id),'[]') FROM inv.node_channels WHERE tenant_id='$TENANT' AND enabled"; }
quiet() { # NB-155가 켜기 전에 보는 조건과 같거나 더 좁다. closed에서는 이탈한 노드에 남은 것을 세지 않는다
  local n want='^t 0 0 0 [0-9]+ [0-9]+$' held='' live=''
  if [ "$GATE" = closed ]; then
    held="AND NOT EXISTS(SELECT FROM inv.resources x JOIN inv.node_channels c USING(tenant_id,node_id) WHERE (x.tenant_id,x.resource_id)=(l.tenant_id,l.resource_id) AND NOT c.enabled)"
    live="AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)"
  else want='^t 0 0 0 0 0$'; fi
  n="$(q "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.resource_leases l WHERE l.tenant_id='$TENANT' AND l.released_at IS NULL $held), (SELECT count(*) FROM inv.execution_deliveries x WHERE x.tenant_id='$TENANT' AND x.phase IN ('queued','uncertain') $live), (SELECT count(*) FROM inv.execution_sessions x WHERE x.tenant_id='$TENANT' AND x.node_state<>'stopped' $live), (SELECT count(*) FROM inv.project_nodes WHERE tenant_id='$TENANT' AND enabled), (SELECT count(*) FROM inv.runs WHERE tenant_id='$TENANT' AND state NOT IN ('succeeded','failed','cancelled')))")" || { echo '중단: DB에서 상태를 읽지 못했습니다' >&2; return 2; }
  echo "차단, 임대, 보내는 중, 열린 작업 창, 배정, 끝나지 않은 실행 순서: $n"; [[ $n =~ $want ]] || { echo '중단: 비상 정지가 눌려 있고 하던 일이 없어야 합니다' >&2; return 3; }; }
member() { # 명단이 다섯이거나 이탈이 증명된 넷인지, drained이면 아직 전환 뒤이고 기한이 남았는지
  local N FOUNDED; N="$("$PYTHON_BIN" -I -c 'import json,sys; print(len(json.loads(sys.argv[1])))' "$NODES")" || return 2
if [ "$N" != 5 ]; then
  [ "$GATE" = closed ] || { echo '중단: GATE=drained는 다섯 대가 모두 남았을 때만 씁니다. 더 멈추지 않습니다' >&2; return 3; }
  "$PYTHON_BIN" -B - "${REPO:?}/tools" "$TENANT" "$NODES" <<'PY' || { echo '중단: 켜진 등록이 다섯이 아니고, 빠진 노드의 서명된 이탈 마감도 확인하지 못했습니다. 더 멈추지 않습니다' >&2; return 3; }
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
elif [ "$GATE" = drained ]; then
  FOUNDED="$(q "SELECT string_agg(o.scope || ' ' || (convert_from(c.archive,'UTF8')::json->>'channelVersion'), ',') FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING (operation, scope) JOIN sv_transition.transition_closures c USING (operation) WHERE o.scope LIKE '$TENANT/%' AND o.phase='complete' AND f.kind IN ('begin','succeed')")" || return 2
  "$PYTHON_BIN" -B - "${REPO:?}/tools" "$TENANT" "$NODES" "$FOUNDED" <<'PY' || { echo '중단: 둘째 이후 갱신의 NB-141 바로 뒤라는 것을 확인하지 못했습니다. 더 멈추지 않습니다' >&2; return 3; }
import json, sys, time
from datetime import datetime
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from node_transition_approval import TRUST, digest, require, secure
try:
    state = secure(Path(secure(TRUST / "layout-state").read_text("utf8").strip()))
    journal = json.loads(secure(state / "leaf-rotation-batch.json").read_bytes())
    raw = secure(Path(journal["bundlePath"]) / "batch.json").read_bytes()
    batch = json.loads(raw)
    require(journal["phase"] == "switched" and digest(raw) == journal["batchDigest"] and batch["tenantId"] == sys.argv[2], "not between the switch and the closing")
    founded = [row.split(" ") for row in sys.argv[4].split(",") if row]
    require(len(founded) == 1 and founded[0][0] == batch["tenantId"] + "/" + batch["recoveryEpoch"], "another founding or epoch")
    rows = {row["nodeId"]: row["targetChannelVersion"] for row in batch["nodes"]}
    live = json.loads(sys.argv[3])
    require(live and set(live) <= set(rows) and min(rows[n] for n in live) > int(founded[0][1]) + 1, "the first renewal keeps the closed gate")
    left = datetime.fromisoformat(batch["overlapExpiresAt"].replace("Z", "+00:00")).timestamp() - time.time()
    require(left > 0, "the overlap has ended")
    print("DRAINED_RENEWAL", "마감까지 남은 분", int(left // 60))
except Exception as error:
    raise SystemExit("NOT_A_DRAINED_RENEWAL " + (str(error) if type(error) is ValueError else type(error).__name__))
PY
fi
}
still() { # 물은 때와 모두 같은지. 멈추기 바로 앞마다 본다
  local on now; on="$(docker ps --format '{{.Names}}')" || return 2
  ! grep -Eq '(^|-)control-plane-approval-only$' <<<"$on" || { echo '중단: 제한 모드 서버가 켜져 있습니다. 그 서버의 종료 명령으로 먼저 끕니다' >&2; return 2; }
  now="$(boxes)" || { echo '중단: 세 서버를 읽지 못했습니다' >&2; return 2; }; [ "$now" = "$WAS" ] || { echo '중단: 세 서버 가운데 바뀌거나 다시 켜진 것이 있습니다' >&2; return 3; }
  now="$(data)" || { echo '중단: DB와 저장소의 컨테이너를 읽지 못했습니다' >&2; return 2; }; [ "$now" = "$DATA" ] || { echo '중단: DB나 저장소가 바뀌거나 다시 켜졌습니다. NB-155의 영수증을 쓰지 못할 수 있습니다' >&2; return 3; }
  now="$(nodes)" || { echo '중단: 노드 등록을 읽지 못했습니다' >&2; return 2; }; [ "$now" = "$NODES" ] || { echo '중단: 켜진 노드 등록이 바뀌었습니다' >&2; return 3; }
  quiet && member; }
seen() { # 이번에 멈추려 한 서버를 다시 읽는다. 조회가 실패하면 무엇이 나왔든 확인하지 못한 것이다
  local r now; OFF='' ON='' UNSURE=''
  for r in "${TRY[@]}"; do
    now="$(docker inspect --type container --format '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' "${r%% *}" 2>/dev/null)" || now=''
    case "$now" in "${r% true} false") OFF+=" ${r%% *}";; "$r") ON+=" ${r%% *}";; *) UNSURE+=" ${r%% *}";; esac
  done; }
back() { # 끝날 때 한 번. 같은 컨테이너가 정말 멈춘 것만 되돌리는 명령에 넣는다
  local rc=$?; set +e
  if [ $rc = 0 ]; then echo "새 서버로 바꾸기 전에 되돌리려면: docker start$OFF"
  else seen; echo '중단: 다 멈추지 못했거나 확인하지 못했습니다' >&2
    [ -n "$OFF$UNSURE" ] || echo '이번에 멈춘 서버는 없습니다' >&2
    [ -z "$OFF" ] || echo "이번에 멈춘 서버만 되돌리는 명령: docker start$OFF" >&2
    [ -z "$UNSURE" ] || echo "상태를 확인하지 못한 서버(켜거나 지우지 말고 알립니다):$UNSURE" >&2; fi
  echo "종료 코드 $rc"; }
PLAN="$("${PYTHON_BIN:?}" -I -B - <<'PY'
import io, json, os, re, stat, subprocess, tarfile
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
def made(path): return "sv-api-" + path.name, "sv-worker-" + path.name
def main():
    env, raw = environment("auto"); found = re.findall(rb"(?m)^[ \t]*(?:export[ \t]+)?INV_RELEASE_COMPOSE_PROJECT=[ \t]*(['\"]?)([a-z0-9][a-z0-9_-]*)\1[ \t]*\r?$", raw); need(len(found) == 1, "환경 파일에서 프로젝트 이름을 읽지 못했습니다")
    project, out = found[0][1].decode(), []
    for name in ("control-plane", "worker", "observer"):
        row = box(name); mark = row["Config"]["Labels"] or {}
        need((mark.get("com.docker.compose.project"), mark.get("com.docker.compose.service")) == (project, name) and row["Name"] == "/saintvision-" + name, "이 프로젝트의 서버가 아닙니다. 아무것도 멈추지 않았습니다: saintvision-" + name)
        out += [row["Id"], str(row["State"]["Running"]).lower()]
    print(project, *out)
try: main()
except (OSError, ValueError, KeyError, TypeError, StopIteration, tarfile.TarError, subprocess.SubprocessError) as error: raise SystemExit("중단: 파일이나 Docker를 읽지 못했습니다 (" + type(error).__name__ + " " + str(getattr(error, "filename", "") or "") + ")") from None
PY
)"; read -r PROJECT CP _ WK _ OB _ <<<"$PLAN"
WAS="$(boxes)"; DATA="$(data)"; mapfile -t ROW <<<"$WAS"; [ "${ROW[0]%% *} ${ROW[1]%% *} ${ROW[2]%% *}" = "$CP $WK $OB" ] || { echo '중단: 읽는 사이에 서버가 바뀌었습니다. 아무것도 멈추지 않았습니다' >&2; exit 3; }
[ "$(grep -c ' true$' <<<"$DATA")" = 2 ] || { echo '중단: DB와 저장소가 켜져 있지 않습니다. 아무것도 멈추지 않았습니다' >&2; exit 3; }
TENANT="$(q "SELECT string_agg(DISTINCT tenant_id::text,' ') FROM inv.node_channels WHERE enabled")"; [[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: 켜진 노드 등록의 조직이 하나가 아닙니다. 아무것도 멈추지 않았습니다' >&2; exit 2; }
NODES="$(nodes)"
still || { echo '아무것도 멈추지 않았습니다' >&2; exit 3; }
TRY=()
if grep -q ' true$' <<<"$WAS"; then
  sure '통합, 작업, 관측 서버를 멈춥니다. DB와 저장소는 그대로 둡니다' "$PROJECT" '새 설정으로 다시 켜기' true
  trap back EXIT
  for i in 0 1 2; do
    [[ ${ROW[i]} = *' true' ]] || continue
    still; TRY=("${ROW[i]}" "${TRY[@]}"); docker stop -t 30 "${ROW[i]%% *}" >/dev/null || { echo '중단: 정지 명령이 실패했습니다' >&2; exit 1; }
    WAS="${WAS/"${ROW[i]}"/"${ROW[i]% true} false"}"
  done
else echo '세 서버는 이미 멈춰 있습니다'; fi
still; ! grep -q ' true$' <<<"$WAS" || { echo '중단: 아직 켜져 있는 서버가 있습니다' >&2; exit 1; }
seen; [ -z "$ON$UNSURE" ] || { echo '중단: 멈춘 서버를 마지막으로 다시 읽지 못했습니다' >&2; exit 1; }
echo "SERVERS_STOPPED $(date -u +%FT%TZ)"
)
