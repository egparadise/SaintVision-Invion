( start || exit; umask 077
PROJECT='<S15에서 만든 새 프로젝트 번호. prj_로 시작>'
DIR='<NB-300이 STEP=again으로 낸 DIR>'
API_VOLUME='<NB-300이 낸 API_VOLUME>'
WORKER_VOLUME='<NB-300이 낸 WORKER_VOLUME>'
DSN_FILE='<NB-300이 낸 DSN_FILE>'
IMAGE='<NB-300이 낸 IMAGE의 sha256: 64자>'
[[ $(id -u) = 0 ]] || { echo '중단: root 셸에서 NB-T0과 NB-T1부터 다시 붙입니다' >&2; exit 2; }
[[ $PROJECT =~ ^prj_[0-9A-HJKMNP-TV-Z]{26}$ && $IMAGE =~ ^sha256:[0-9a-f]{64}$ ]] || { echo '중단: PROJECT나 IMAGE를 고칩니다' >&2; exit 2; }
files "$DIR/api.json" "$DIR/worker.json" "$DSN_FILE"; [[ $(stat -c '%u:%a' -- "$DIR") = 0:700 && $API_VOLUME != "$WORKER_VOLUME" ]] || { echo '중단: DIR의 권한이나 볼륨 이름이 다릅니다' >&2; exit 2; }
for v in "$API_VOLUME" "$WORKER_VOLUME" "$WORKER_VOLUME-observer"; do
  [[ $v =~ ^[a-z][a-z0-9_-]{2,90}$ ]] || { echo '중단: 볼륨 이름을 고치세요' >&2; exit 2; }
  FOUND="$(docker volume ls -q --filter "name=^$v\$")"; [ -z "$FOUND" ] || { echo "중단: 이미 있는 볼륨입니다. NB-300을 STEP=again으로 다시 합니다: $v" >&2; exit 2; }
done
"$PYTHON_BIN" -I -B - "${REPO:?}" "$DIR" "$PROJECT" <<'PY'
import json, os, subprocess, sys
from pathlib import Path
repo, home, project = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(what, *args):
    try: done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired): done = None
    need(done and done.returncode == 0, "읽지 못했습니다: " + what); return done.stdout
path = home / "api.json"; s = path.lstat(); need(path.resolve() == path and (s.st_mode, s.st_uid, s.st_nlink) == (0o100600, 0, 1), "api.json이 NB-300이 만든 모양이 아닙니다")
want = dict(client_id="inv-node-observer", project_id=project); api = json.loads(path.read_bytes())
live = json.loads(docker("지금 서버의 설정", "exec", "saintvision-control-plane", "python", "-c", "print(open('/run/saintvision/api.json').read())"))
old = live["identity"].get("node_observer"); need(old is None or old == want, "지금 서버에 다른 관측 계정이나 프로젝트가 이미 있습니다. 바꾸지 않았습니다")
need(old is None, "지금 서버가 이미 이 계정과 프로젝트를 받습니다. 할 일이 없습니다")
new = json.loads(json.dumps(live)); new["identity"]["node_observer"] = want
need(api in (live, new), "DIR의 api.json이 지금 서버의 설정과 다릅니다. NB-300부터 다시 합니다")
tenant = live["identity"]["tenant_id"]; where = f"tenant_id='{tenant}'"
# 배정이 닫혀 있고 도는 것이 없을 때만 만든다. 서버를 멈출 때 NB-302가 다시 본다
ask = (f"SELECT (SELECT kill_switch FROM inv.tenant_controls WHERE {where}), (SELECT count(*) FROM inv.projects WHERE {where} AND project_id='{project}'), (SELECT count(*) FROM inv.resource_leases WHERE {where} AND released_at IS NULL),"
       f" (SELECT count(*) FROM inv.execution_deliveries WHERE {where} AND phase IN ('queued','uncertain')), (SELECT count(*) FROM inv.execution_sessions WHERE {where} AND node_state<>'stopped'), (SELECT count(*) FROM inv.runs WHERE {where} AND state NOT IN ('succeeded','failed','cancelled'))")
row = docker("DB의 상태", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "saintvision-postgres", "psql", "-U", "postgres", "-d", "saintvision", "-X", "-v", "ON_ERROR_STOP=1", "-Atc", ask).decode().strip().split("|")
print("차단, 프로젝트, 임대, 보내는 중, 열린 작업 창, 끝나지 않은 실행:", *row)
need(row[0] == "t", "비상 정지로 배정이 닫혀 있지 않습니다"); need(row[1] == "1", "이 조직에 그 프로젝트가 없습니다"); need(row[2:] == ["0"] * 4, "아직 도는 작업이 있습니다. 아무것도 바꾸지 않았습니다")
sys.path.insert(0, repo + "/services/control-plane/src")
from inv.identity import NodeObserverPolicy
NodeObserverPolicy.parse(want, frozenset(live["identity"]["client_ids"]))
if api != new:
    stage = home / ".api.json.new"; stage.unlink(missing_ok=True)
    with os.fdopen(os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "wb") as out: out.write((json.dumps(new, ensure_ascii=False, indent=1) + "\n").encode()); out.flush(); os.fsync(out.fileno())
    os.replace(stage, path); d = os.open(home, os.O_RDONLY); os.fsync(d); os.close(d)
print("OBSERVER_ACCEPTED", want["client_id"], project, "(다른 설정은 지금 서버와 같음)")
PY
run "$PYTHON_BIN" -B "$REPO/tools/prepare_server_config.py" --directory "$DIR" --volume "$API_VOLUME" --worker-volume "$WORKER_VOLUME" --image "$IMAGE" --observer-dsn-file "$DSN_FILE"
echo "OBSERVER_CONFIG_READY $API_VOLUME $WORKER_VOLUME. 서버는 아직 바뀌지 않았습니다"
)
