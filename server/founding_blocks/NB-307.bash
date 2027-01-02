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
"$PYTHON_BIN" -I -B - "${REPO:?}" "$DIR" "$PROJECT" "$API_VOLUME" "$WORKER_VOLUME" "$DSN_FILE" <<'PY'
import hashlib, json, os, re, stat, subprocess, sys, tempfile
from pathlib import Path
repo, home, project, *volumes, dsn = sys.argv[1], Path(sys.argv[2]), *sys.argv[3:]
def need(ok, why):
    if not ok: raise SystemExit("중단: " + why)
def docker(what, *args):
    try: done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired): done = None
    need(done and done.returncode == 0, "읽지 못했습니다: " + what); return done.stdout
# 지금 서버를 보고 NB-300이 마지막으로 만든 폴더인지. 앞 폴더나 다른 폴더는 내용이 같아도 바꾸지 않는다
def private(p):
    s = p.lstat(); need(stat.S_ISREG(s.st_mode) and (s.st_uid, s.st_nlink) == (0, 1) and not s.st_mode & 0o077 and p.resolve() == p, "root만 읽는 보통 파일이 아닙니다: " + str(p)); return p.read_bytes()
place = home.parent; m = re.fullmatch(r"(founded|renewed-[0-9a-f]{12})-([1-9][0-9]?)", place.name)
need(m and str(home) == f"/etc/saintvision/server-config/{place.name}/config" and home.resolve() == home, "DIR이 NB-300이 만든 폴더가 아닙니다")
need(volumes == ["sv-api-" + place.name, "sv-worker-" + place.name], "볼륨 이름이 그 폴더의 것이 아닙니다. NB-300이 낸 값을 그대로 적습니다")
last = max(int(n[1]) for p in place.parent.iterdir() if (n := re.fullmatch(re.escape(m[1]) + "-([1-9][0-9]?)", p.name))); need(int(m[2]) == last, f"NB-300이 마지막으로 만든 폴더가 아닙니다. 마지막은 {m[1]}-{last}입니다")
note = json.loads(private(place / "record.json")); env = private(Path(note["environment"])); need(hashlib.sha256(env).hexdigest() == note["sha256"], "NB-300이 본 뒤에 환경 파일이 바뀌었습니다. NB-300부터 다시 합니다")
need(note["dsn"] in (None, dsn), "DSN_FILE이 NB-300이 낸 값과 다릅니다")
value = lambda name: re.findall(rb"(?m)^[ \t]*(?:export[ \t]+)?" + name + rb"=[ \t]*['\"]?([a-z][a-z0-9_-]{2,90})['\"]?[ \t]*\r?$", env)
mounted = lambda box, at: [x.get("Name") for x in json.loads(docker(box + "의 볼륨", "inspect", "--type", "container", "saintvision-" + box))[0]["Mounts"] if x["Destination"] == at and x["Type"] == "volume"]
# 환경 파일의 이름만 믿지 않는다. 세 서버가 실제로 붙인 볼륨이 모두 그 이름이어야 한다
named = [n.decode() for key in (b"INV_CONFIG_VOLUME", b"INV_WORKER_CONFIG_VOLUME") for n in value(key)]
need(len(named) == 2 and [mounted("control-plane", "/run/saintvision"), mounted("worker", "/run/saintvision-worker"), mounted("observer", "/run/saintvision-observer")] == [[named[0]], [named[1]], [named[1] + "-observer"]], "그 폴더를 만든 뒤에 서버가 바뀌었습니다. NB-300부터 다시 합니다")
# NB-300은 맞는 DSN 파일을 찾지 못하면 기록을 비워 둔다. 그래서 늘 지금 observer의 볼륨에 든 것과 바이트로 견준다. 내용은 내지 않는다
volume = named[1] + "-observer"; image = docker("DB의 이미지", "inspect", "--type", "container", "-f", "{{.Image}}", "saintvision-postgres").decode().strip()
now = docker("지금 observer의 접속 파일", "run", "--rm", "--log-driver=none", "--pull=never", "--network", "none", "--read-only", "--user", "65532:65532", "--entrypoint", "cat", "--mount", f"type=volume,source={volume},target=/c,readonly,volume-nocopy", image, "/c/runtime.dsn")
need(now and private(Path(dsn)) == now, "DSN_FILE이 지금 observer가 쓰는 접속 파일과 다릅니다. 아무것도 바꾸지 않았습니다")
strange = {p.name for p in home.iterdir()} ^ {p.name for p in Path(note["source"]).iterdir()}; need(not strange, "NB-300이 넣지 않은 파일이 있거나 빠졌습니다. 지우거나 바꾸지 않았습니다: " + " ".join(sorted(strange)))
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
    at, stage = tempfile.mkstemp(prefix=".api.json.new-", dir=home)   # 늘 새 이름. 이번에 만든 것만 지운다
    try:
        with os.fdopen(at, "wb") as out: out.write((json.dumps(new, ensure_ascii=False, indent=1) + "\n").encode()); out.flush(); os.fsync(out.fileno())
        os.replace(stage, path)
    finally:
        if os.path.lexists(stage): os.unlink(stage)
    d = os.open(home, os.O_RDONLY); os.fsync(d); os.close(d)
print("OBSERVER_ACCEPTED", want["client_id"], project, "(다른 설정은 지금 서버와 같음)")
PY
run "$PYTHON_BIN" -B "$REPO/tools/prepare_server_config.py" --directory "$DIR" --volume "$API_VOLUME" --worker-volume "$WORKER_VOLUME" --image "$IMAGE" --observer-dsn-file "$DSN_FILE"
echo "OBSERVER_CONFIG_READY $API_VOLUME $WORKER_VOLUME. 서버는 아직 바뀌지 않았습니다"
)
