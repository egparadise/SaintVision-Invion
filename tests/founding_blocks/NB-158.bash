( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: root 셸에서 NB-T0부터 다시 붙입니다' >&2; exit 2; }
STEP='<show, save, check 중 하나>'
WHEN='<check면 old, stop, worker, after 중 하나. 나머지는 none>'
PG='<지금 읽을 DB의 컨테이너 이름>'
DB='<그 DB의 이름>'
case "$STEP:$WHEN" in show:none|save:none|check:old|check:stop|check:worker|check:after) ;; *) echo '중단: STEP과 WHEN을 고치세요' >&2; exit 2;; esac
filled "$PG" "$DB"; umask 077; python3 -IB - "$STEP" "$WHEN" "$PG" "$DB" <<'PY'
import collections, hashlib, json, os, re, stat, subprocess, sys, time, unicodedata
step, when, name, base = sys.argv[1:]; HOME = "/var/lib/saintvision-old-runs"
def stop(why, code=2): print("중단: " + why, file=sys.stderr); raise SystemExit(code)
def docker(*args, text=None):
    try: r = subprocess.run(["docker", *args], input=text, stdin=None if text else subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired): stop("docker가 답하지 않습니다")
    if r.returncode: stop("docker나 DB가 답하지 않거나 거절했습니다. 내용은 보여 주지 않습니다")
    return r.stdout
if step == "show": # 원격 창, 창 나누기, 녹화 안에서는 보여 주지 않음
    pid = os.getpid()
    while pid > 1:
        with open(f"/proc/{pid}/stat") as f: comm, rest = f.read().split("(", 1)[1].rsplit(")", 1)
        if re.match(r"sshd|tmux|screen|script|asciinema|ttyrec|node|claude|codex", comm): stop("PC3 본체 화면의 터미널에서만 봅니다. 원격 창이나 녹화되는 창에서는 내용을 보여 주지 않습니다")
        pid = int(rest.split()[1])
box, = json.loads(docker("inspect", "--type", "container", name))
if not box["State"]["Running"]: stop("DB 컨테이너가 돌고 있지 않습니다")
user = dict(x.split("=", 1) for x in box["Config"]["Env"]).get("POSTGRES_USER") or "postgres"
def sql(text): return docker("exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c timezone=UTC -c lock_timeout=2s -c statement_timeout=60s", name, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", base, text=text)
OPEN = "(SELECT tenant_id::text, run_id::text FROM inv.runs WHERE state NOT IN ('succeeded','failed','cancelled'))"
ASKED = f"(SELECT tenant_id::text, approval_id::text FROM inv.approval_requests WHERE (tenant_id::text, run_id::text) IN {OPEN})"
us = lambda c: f"(extract(epoch FROM {c})*1000000)::bigint"
SAME = f"""SELECT jsonb_build_object('runs', (SELECT jsonb_agg(jsonb_build_array(tenant_id, project_id, run_id, state, version, attempt, {us('created_at')}, {us('updated_at')}) ORDER BY tenant_id, run_id) FROM inv.runs WHERE (tenant_id::text, run_id::text) IN {OPEN}),
 'approvals', (SELECT jsonb_agg(jsonb_build_array(tenant_id, run_id, approval_id, requester_id, action_digest, bound_run_version, status, {us('created_at')}, {us('expires_at')}) ORDER BY tenant_id, approval_id) FROM inv.approval_requests WHERE (tenant_id::text, run_id::text) IN {OPEN}),
 'closed', (SELECT bool_and(kill_switch) FROM inv.tenant_controls))::text"""
parts = []
if step != "check":
    for line in sql("""SELECT json_build_array(n.nspname, c.relname, bool_or(a.attname='run_id'), bool_or(a.attname='approval_id'))::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped WHERE c.relkind IN ('r','p') AND NOT c.relispartition AND n.nspname IN ('inv','public')
 GROUP BY 1,2 HAVING bool_or(a.attname='tenant_id') AND bool_or(a.attname IN ('run_id','approval_id')) ORDER BY 1,2""").splitlines():
        s, t, run, _ = json.loads(line)
        if not re.fullmatch(r"[a-z0-9_]+", t): stop("읽을 수 없는 표 이름이 있습니다")
        parts.append(f"SELECT jsonb_build_object('table','{s}.{t}','row',to_jsonb(t))::text FROM {s}.{t} t WHERE (t.tenant_id::text, t.{'run_id' if run else 'approval_id'}::text) IN {OPEN if run else ASKED};")
    parts.append("SELECT jsonb_build_object('table','names','row',to_jsonb(p))::text FROM public.projects p WHERE to_jsonb(p)->>'project_id' IN (SELECT project_id FROM inv.runs WHERE (tenant_id::text, run_id::text) IN " + OPEN + ");")
first, *lines = sql("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" + SAME + ";" + "".join(parts) + "COMMIT;").splitlines()
seen = json.loads(first); closed = seen.pop("closed")
states = collections.Counter(r[3] for r in seen["runs"] or [])
print("끝나지 않은 실행:", " ".join(f"{k}={v}" for k, v in sorted(states.items())) or "없음")
if when != "after" and states != {"draft": 3, "awaiting_approval": 1} or when != "after" and len(seen["approvals"] or []) < 1: stop("초안 3건과 승인 대기 1건이 아닙니다. 아무것도 저장하지 않았습니다", 3)
identity = hashlib.sha256(json.dumps(seen, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
if step != "check" and not os.path.lexists(HOME): os.mkdir(HOME, 0o700)
at = "/"
for part in HOME.strip("/").split("/"):
    at = os.path.join(at, part)
    try: s = os.lstat(at)
    except FileNotFoundError: stop("확인 기록과 보관본이 없습니다. show와 save부터 합니다", 3)
    if not stat.S_ISDIR(s.st_mode) or s.st_uid or s.st_mode & 0o022 or (at == HOME and s.st_mode & 0o077): stop("root만 바꿀 수 있는 폴더가 아닙니다: " + at)
def kept(kind): # 번호가 가장 큰 기록부터
    out = []
    for f in sorted((f for f in os.listdir(HOME) if re.fullmatch(kind + r"-\d{4}\.json", f)), reverse=True):
        with open(os.path.join(HOME, f), encoding="utf-8") as h: out.append((f, json.load(h)))
    return out
def put(kind, ending, data):
    n = max((int(m[1]) for f in os.listdir(HOME) if (m := re.match(kind + r"-(\d{4})\.", f))), default=0) + (ending != ".json" or kind != "archive")
    path = os.path.join(HOME, f"{kind}-{n:04d}{ending}"); fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as h: h.write(data); h.flush(); os.fsync(h.fileno())
    d = os.open(HOME, os.O_RDONLY); os.fsync(d); os.close(d); return path
said = kept("decision")
if when == "after" and said: identity = said[0][1]["identity"]
def line(**row): return (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode()
rows = [json.loads(x) for x in lines]
if step == "show":
    plain = lambda v: "".join(c if c in "\n\t" or unicodedata.category(c)[0] != "C" else "?" for c in (v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)))
    names = {r["row"]["project_id"]: r["row"].get("name") or r["row"].get("display_name") or "" for r in rows if r["table"] == "names"}
    page = ["취소될 끝나지 않은 작업 네 건입니다. 이 내용은 저장되지 않고, 닫으면 화면에서 사라집니다.", ""]
    for n, (tenant, project, run, state, *_, made, _u) in enumerate(seen["runs"], 1):
        asked = {a[2] for a in seen["approvals"] if a[1] == run}
        page += ["=" * 60, f"{n}번째 · {'초안' if state == 'draft' else '승인 대기'} · 만든 때 {time.strftime('%Y-%m-%d %H:%M', time.gmtime(made // 1000000 + 32400))} KST · 프로젝트 {plain(names.get(project) or project)}", ""]
        for r in sorted(rows, key=lambda r: r["table"]):
            v = r["row"]
            if r["table"] in ("names", "inv.runs") or not (v.get("run_id") == run or v.get("approval_id") in asked): continue
            page.append(f"[{r['table']}]")
            page += [f"  {k}: {plain(x)}" for k, x in v.items() if x is not None and not re.search(r"(^(tenant|run|project)_id$)|hash|digest|nonce|epoch", k)] + [""]
    with open("/dev/tty", "r+b", buffering=0) as tty:
        keep = {k: os.environ[k] for k in ("PATH", "TERM") if k in os.environ}
        r = subprocess.run(["less", "-~", "-P아래로 가려면 Space, 다 보셨으면 q"], input="\n".join(page).encode(), stdout=tty, stderr=tty, env=dict(keep, LESSSECURE="1", LESSHISTFILE="-", LC_ALL="C.UTF-8"))
        if r.returncode: stop("내용을 화면에 보여 주지 못했습니다. 답을 적지 않았습니다")
        tty.write("네 건이 취소되어도 괜찮으면 CANCEL_OK, 아직 아니면 HOLD 를 적으세요: ".encode()); answer = tty.readline().decode().strip()
    if answer not in ("CANCEL_OK", "HOLD"): stop("답을 적지 않았습니다. 다시 붙여 처음부터 봅니다")
    put("decision", ".json", line(identity=identity, answer=answer, at=time.strftime("%FT%TZ", time.gmtime())))
    print("OLD_RUNS_ANSWER", answer, identity[:12]); raise SystemExit(0 if answer == "CANCEL_OK" else 3)
if not said or said[0][1]["answer"] != "CANCEL_OK": stop("사용자가 취소에 동의한 기록이 없습니다. show부터 합니다", 3)
if said[0][1]["identity"] != identity: stop("사용자가 본 네 건과 지금의 네 건이 다릅니다. 비상 정지를 켜거나 서버를 켜지 말고 알립니다", 3)
def sound():
    for f, meta in kept("archive"):
        path = os.path.join(HOME, f + "l")
        if meta["identity"] == identity and os.path.isfile(path) and not os.path.islink(path):
            with open(path, "rb") as h:
                if hashlib.sha256(h.read()).hexdigest() == meta["sha256"]: return path, meta
    return None
if step == "save":
    if not sound():
        data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["table"] != "names").encode(); path = put("archive", ".jsonl", data)
        put("archive", ".json", line(identity=identity, sha256=hashlib.sha256(data).hexdigest(), rows=data.count(b"\n")))
        for t, n in sorted(collections.Counter(r["table"] for r in rows if r["table"] != "names").items()): print(f"  {t} {n}")
    good = sound() or stop("저장한 파일을 다시 읽지 못했습니다. 서버를 켜지 말고 알립니다")
    print("OLD_RUNS_SAVED", good[1]["rows"], good[1]["sha256"], good[0]); raise SystemExit
good = sound() or stop("이 네 건의 보관본이 없거나 내용이 바뀌었습니다. 다음 일로 가지 말고 알립니다", 3)
running = {"saintvision-worker", "saintvision-observer"} & set(docker("ps", "--format", "{{.Names}}").split())
print("배정 차단:", "켜짐" if closed else "꺼짐")
if when in ("worker", "after") and not closed: stop("비상 정지가 DB에서 켜져 있지 않습니다. worker를 켜지 않습니다", 3)
if when != "after":
    if running and when != "old": stop("worker나 observer가 이미 돌고 있습니다: " + " ".join(sorted(running)) + ". 네 건이 취소되었을 수 있으니 그대로 두고 알립니다", 3)
    print("OLD_RUNS_SAME", when, identity[:12], good[1]["sha256"]); raise SystemExit
with open(good[0], encoding="utf-8") as h: old = [r for r in map(json.loads, h) if r["table"] in ("inv.runs", "inv.approval_requests")]
key = lambda r: (r["table"], r["row"]["tenant_id"], r["row"]["run_id"], r["row"].get("approval_id"))
now = {key(r): r["row"] for t in ("runs", "approval_requests") for r in map(json.loads, sql(f"SELECT jsonb_build_object('table','inv.{t}','row',to_jsonb(t))::text FROM inv.{t} t;").splitlines())}
MAY = {"inv.runs": {"state", "version", "updated_at", "event_sequence"}, "inv.approval_requests": set()} # 취소할 때 제품이 바꾸는 열
moved = sorted({f"{r['table']}.{k}" for r in old for k, v in r["row"].items() if k not in MAY[r["table"]] and (key(r) not in now or now[key(r)].get(k) != v)})
if moved: stop("취소 말고 다른 값이 바뀌었습니다: " + ", ".join(moved) + ". 행을 고치지 않고 알립니다", 3)
if states or any(now[key(r)]["state"] != "cancelled" for r in old if r["table"] == "inv.runs"): stop("네 건이 모두 취소되고 끝나지 않은 실행이 0건인 상태가 아닙니다. 다시 누르거나 행을 고치지 않고 알립니다", 3)
print("OLD_RUNS_CANCELLED 4", identity[:12])
PY
)
