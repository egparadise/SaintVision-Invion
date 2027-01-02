( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
GATE='<바로 뒤 NB-155에 적을 값. closed 또는 drained>'
[[ $GATE =~ ^(closed|drained)$ ]] || { echo '중단: GATE는 closed 또는 drained입니다' >&2; exit 2; }
q() { timeout 20 docker exec -e PGOPTIONS='-c default_transaction_read_only=on' saintvision-postgres psql -U postgres -d saintvision -X -v ON_ERROR_STOP=1 -Atc "$1"; }
quiet() { # NB-155가 켜기 전에 보는 조건을 멈추기 전에 먼저 본다. closed에서는 이탈한 노드에 남은 것을 세지 않는다
  local n live='' want='^t 0 0 0 [0-9]+ [0-9]+$'
  if [ "$GATE" = closed ]; then live="AND NOT EXISTS(SELECT FROM inv.node_channels c WHERE (c.tenant_id,c.node_id)=(x.tenant_id,x.node_id) AND NOT c.enabled)"; else want='^t 0 0 0 0 0$'; fi
  n="$(q "SELECT concat_ws(' ', (SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id='$TENANT'), (SELECT count(*) FROM inv.resource_leases l JOIN inv.resources x USING(tenant_id,resource_id) WHERE l.tenant_id='$TENANT' AND l.released_at IS NULL $live), (SELECT count(*) FROM inv.execution_deliveries x WHERE x.tenant_id='$TENANT' AND x.phase IN ('queued','uncertain') $live), (SELECT count(*) FROM inv.execution_sessions x WHERE x.tenant_id='$TENANT' AND x.node_state<>'stopped' $live), (SELECT count(*) FROM inv.project_nodes WHERE tenant_id='$TENANT' AND enabled), (SELECT count(*) FROM inv.runs WHERE tenant_id='$TENANT' AND state NOT IN ('succeeded','failed','cancelled')))")" || { echo '중단: DB에서 상태를 읽지 못했습니다' >&2; return 2; }
  echo "차단, 임대, 보내는 중, 열린 작업 창, 배정, 끝나지 않은 실행 순서: $n"; [[ $n =~ $want ]] || { echo '중단: 비상 정지가 눌려 있고 하던 일이 없어야 합니다' >&2; return 3; }; }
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
    need((stat.S_ISDIR if folder else stat.S_ISREG)(s.st_mode) and path.resolve() == path and s.st_uid == 0 and not s.st_mode & 0o077, "root만 읽는 보통 파일이나 폴더가 아닙니다: " + str(path))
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
)"; read -r PROJECT CP CP_ON WK WK_ON OB OB_ON <<<"$PLAN"
TENANT="$(q "SELECT string_agg(DISTINCT tenant_id::text,' ') FROM inv.node_channels WHERE enabled")"; [[ $TENANT =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || { echo '중단: 켜진 노드 등록의 조직이 하나가 아닙니다. 아무것도 멈추지 않았습니다' >&2; exit 2; }
ON="$(docker ps --format '{{.Names}}')"; ! grep -Eq '(^|-)control-plane-approval-only$' <<<"$ON" || { echo '중단: 제한 모드 서버가 켜져 있습니다. 그 서버의 종료 명령으로 먼저 끕니다' >&2; exit 2; }
data() { docker inspect --type container --format '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' saintvision-postgres saintvision-minio; }
DATA="$(data)"; quiet || { echo '아무것도 멈추지 않았습니다' >&2; exit 3; }
if [ "$CP_ON$WK_ON$OB_ON" = falsefalsefalse ]; then echo '세 서버는 이미 멈춰 있습니다'; else
  sure '통합, 작업, 관측 서버를 멈춥니다. DB와 저장소는 그대로 둡니다' "$PROJECT" '새 설정으로 다시 켜기' true
  trap 'rc=$?; [ $rc = 0 ] || echo "중단: 다 멈추지 못했거나 확인하지 못했습니다. 지금 설정으로 되돌리려면 docker start saintvision-observer saintvision-control-plane saintvision-worker" >&2; echo "종료 코드 $rc"' EXIT
  docker stop -t 30 "$CP" >/dev/null; quiet; docker stop -t 30 "$WK" "$OB" >/dev/null
fi
[ "$(docker inspect --type container --format '{{.Id}} {{.State.Running}}' "$CP" "$WK" "$OB")" = "$CP false"$'\n'"$WK false"$'\n'"$OB false" ] || { echo '중단: 아직 켜져 있는 서버가 있습니다' >&2; exit 1; }
[ "$DATA" = "$(data)" ] || { echo '중단: 멈추는 동안 DB나 저장소가 바뀌었습니다. NB-155의 영수증을 쓰지 못할 수 있습니다' >&2; exit 3; }
echo "SERVERS_STOPPED $(date -u +%FT%TZ)"
)
