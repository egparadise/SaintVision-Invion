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
def way(user): # 옛 DB는 포트와 소켓이 기본값이 아닐 수 있음. 그 컨테이너의 첫 프로그램이 남긴 기록에서 읽고, 답하는 DB가 그 기록의 주인인지 봄
    s = docker("exec", "-u", "postgres", name, "cat", "/proc/1/cwd/postmaster.pid").strip(); p = s.split("\n")
    if len(p) != 8 or p[0] != "1" or not re.fullmatch("[1-9][0-9]{1,4}", p[3]) or not re.fullmatch("/[A-Za-z0-9._/-]+", p[4]) or p[7] != "ready": stop("옛 DB가 쓰는 포트와 소켓을 읽지 못했습니다")
    route = ["-h", p[4], "-p", p[3]]
    if docker("exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", name, "psql", *route, "-XAtw", "-U", user, "-d", base, "-c", "SELECT pg_read_file('postmaster.pid')").strip() != s: stop("답하는 DB가 이 컨테이너의 DB가 아닙니다")
    return route
route = [] if box["Name"] == "/saintvision-postgres" else way(user)
def sql(text): return docker("exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on -c timezone=UTC -c lock_timeout=2s -c statement_timeout=60s", name, "psql", *route, "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", base, text=text)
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
 GROUP BY n.nspname, c.relname HAVING bool_or(a.attname='tenant_id') AND bool_or(a.attname IN ('run_id','approval_id')) ORDER BY n.nspname, c.relname""").splitlines():
        s, t, run, _ = json.loads(line)
        if not re.fullmatch(r"[a-z0-9_]+", t): stop("읽을 수 없는 표 이름이 있습니다")
        parts.append(f"SELECT jsonb_build_object('table','{s}.{t}','row',to_jsonb(t))::text FROM {s}.{t} t WHERE (t.tenant_id::text, t.{'run_id' if run else 'approval_id'}::text) IN {OPEN if run else ASKED};")
    parts.append("SELECT jsonb_build_object('table','names','row',to_jsonb(p))::text FROM public.projects p WHERE to_jsonb(p)->>'project_id' IN (SELECT project_id::text FROM inv.runs WHERE (tenant_id::text, run_id::text) IN " + OPEN + ");")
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
def mark(name): # 보관본과 DB에 묶은 표식. 다르면 거절하고 지우지 않음
    path, raw = os.path.join(HOME, name), line(archive=good[1]["sha256"], **place)
    if not os.path.lexists(path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as h: h.write(raw); h.flush(); os.fsync(h.fileno())
    s = os.lstat(path)
    if not stat.S_ISREG(s.st_mode) or s.st_uid or s.st_mode & 0o077: stop(name + "가 root만 읽는 보통 파일이 아닙니다")
    with open(path, "rb") as h:
        if h.read() != raw: stop(name + "가 이 보관본이나 이 DB의 것이 아닙니다. 지우지 말고 알립니다", 3)
    d = os.open(HOME, os.O_RDONLY); os.fsync(d); os.close(d)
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
        try: r = subprocess.run(["less", "-~", "-P아래로 가려면 Space, 다 보셨으면 q"], input="\n".join(page).encode(), stdout=tty, stderr=tty, env=dict(keep, LESSSECURE="1", LESSHISTFILE="-", LC_ALL="C.UTF-8"))
        finally: # 본체 콘솔처럼 따로 쓰는 화면이 없으면 닫아도 글이 남으므로 지움
            if not subprocess.run(["tput", "smcup"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=keep).stdout: tty.write(b"\x1b[H\x1b[2J\x1b[3J")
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
    good = sound() or stop("저장한 파일을 다시 읽지 못했습니다. 서버를 켜지 말고 알립니다")
else: good = sound() or stop("이 네 건의 보관본이 없거나 내용이 바뀌었습니다. 다음 일로 가지 말고 알립니다", 3)
with open(good[0], "rb") as h: raw = h.read()
if hashlib.sha256(raw).hexdigest() != good[1]["sha256"]: stop("보관본이 읽는 사이에 바뀌었습니다. 다음 일로 가지 말고 알립니다", 3)
saved = [json.loads(x) for x in raw.decode().split("\n") if x]; count = collections.Counter(r["table"] for r in saved)
if step == "save": # 다시 붙여도 보관본에서 같은 표와 건수를 낸다
    for t, n in sorted(count.items()): print(f"  {t} {n}")
held = sorted({"inv.resource_leases", "public.workspace_edit_locks"} & set(count))
if held: stop("네 건에 자원 예약이나 편집 잠금의 기록이 있습니다: " + " ".join(held) + ". 보관본은 그대로 두고 현장을 시작하지 말고 알립니다", 3)
if step == "save": print("OLD_RUNS_SAVED", good[1]["rows"], good[1]["sha256"], good[0]); raise SystemExit
running = {"saintvision-worker", "saintvision-observer"} & set(docker("ps", "--format", "{{.Names}}").split())
print("배정 차단:", "켜짐" if closed else "꺼짐")
if when in ("worker", "after") and not closed: stop("비상 정지가 DB에서 켜져 있지 않습니다. worker를 켜지 않습니다", 3)
if running and when in ("stop", "worker"): stop("worker나 observer가 이미 돌고 있습니다: " + " ".join(sorted(running)) + ". 네 건이 취소되었을 수 있으니 그대로 두고 알립니다", 3)
if when == "after" and "saintvision-observer" in running: stop("observer가 먼저 켜져 있습니다. 그대로 두고 알립니다", 3)
old = [r for r in saved if r["table"] in ("inv.runs", "inv.approval_requests")]
key = lambda r: (r["table"], r["row"]["tenant_id"], r["row"]["run_id"], r["row"].get("approval_id"))
lit = lambda v: "'" + v.replace("'", "''") + "'"
FOUR = "(" + ",".join(f"({lit(r['row']['tenant_id'])},{lit(r['row']['run_id'])})" for r in old if r["table"] == "inv.runs") + ")"
MINE, MORE = "(t.tenant_id::text, t.run_id::text) IN " + FOUR, ("inv.evidence", "inv.outbox")
ask = [f"SELECT jsonb_build_object('now','inv.{t}','row',to_jsonb(t))::text FROM inv.{t} t WHERE {MINE};" for t in ("runs", "approval_requests")]
ask.append("SELECT jsonb_build_object('place',jsonb_build_object('system',(SELECT system_identifier::text FROM pg_control_system()),'oid',(SELECT oid::text FROM pg_database WHERE datname=current_database()),'epoch',(SELECT epoch::text FROM inv.control_epoch)))::text;")
if when in ("worker", "after"): # 모든 표의 행 수와 해시. 네 건의 실행, 증거, 전달 행은 따로 본다
    for line_ in sql("SELECT json_build_array(n.nspname, c.relname)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind IN ('r','p') AND NOT c.relispartition AND NOT n.nspname ~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1").splitlines():
        s, t = json.loads(line_)
        if not re.fullmatch(r"[a-z0-9_]+", s + t): stop("읽을 수 없는 표 이름이 있습니다")
        but = f" WHERE ({MINE}) IS NOT TRUE" if f"{s}.{t}" in ("inv.runs", *MORE) else ""
        ask.append(f"SELECT jsonb_build_object('table','{s}.{t}','n',count(*),'sum',md5(coalesce(string_agg(h,'' ORDER BY h),'')))::text FROM (SELECT md5(to_jsonb(t)::text) h FROM {s}.{t} t{but}) x;")
    ask += [f"SELECT jsonb_build_object('part','{t}','sum',md5(to_jsonb(t)::text),'run',t.run_id,'seq',to_jsonb(t)->'sequence','type',to_jsonb(t)->'event_type')::text FROM {t} t WHERE {MINE};" for t in MORE]
got = [json.loads(x) for x in sql("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;" + "".join(ask) + "COMMIT;").splitlines()]
now = {key({"table": r["now"], "row": r["row"]}): r["row"] for r in got if "now" in r}
tables = {r["table"]: [r["n"], r["sum"]] for r in got if "table" in r}
part = [r for r in got if "part" in r]
place = next(r["place"] for r in got if "place" in r)
if when in ("worker", "after") and not all(place.values()): stop("DB의 번호나 복구 세대를 읽지 못했습니다")
MAY = {"inv.runs": {"state", "version", "updated_at", "event_sequence"} if when == "after" else set(), "inv.approval_requests": set()} # 취소할 때 제품이 바꾸는 열
if when == "after" and (states or any(now.get(key(r), {}).get("state") != "cancelled" for r in old if r["table"] == "inv.runs")): stop("네 건이 모두 취소되고 끝나지 않은 실행이 0건인 상태가 아닙니다. 다시 누르거나 행을 고치지 않고 알립니다", 3)
moved = sorted({f"{r['table']}.{k}" for r in old for k, v in r["row"].items() if k not in MAY[r["table"]] and (key(r) not in now or now[key(r)].get(k) != v)})
if moved: stop("취소 말고 다른 값이 바뀌었습니다: " + ", ".join(moved) + ". 행을 고치지 않고 알립니다", 3)
if when == "worker":
    put("before", ".json", line(identity=identity, tables=tables, old=[[r["part"], r["sum"]] for r in part]))
    mark("s7-started") # 이 뒤로는 S4로 돌아가지 않음. 지우지 않음
if when != "after": print("OLD_RUNS_SAME", when, identity[:12], good[1]["sha256"]); raise SystemExit
was = next((b for f, b in kept("before") if b["identity"] == identity), None) or stop("worker를 켜기 전에 남긴 기록이 없습니다. 그대로 두고 알립니다", 3)
other = sorted(t for t in {*was["tables"], *tables} if was["tables"].get(t) != tables.get(t))
if other: stop("네 건 말고 다른 자료가 바뀌었습니다: " + ", ".join(other) + ". 행을 고치지 않고 알립니다", 3)
left = collections.Counter(map(tuple, was["old"])); new = []
for r in part:
    if left[r["part"], r["sum"]]: left[r["part"], r["sum"]] -= 1
    else: new.append(r)
if +left: stop("네 건의 옛 증거나 전달 행이 바뀌거나 없어졌습니다. 행을 고치지 않고 알립니다", 3)
for r in old:
    if r["table"] != "inv.runs": continue
    a, b = r["row"], now[key(r)]; n = a["event_sequence"]
    told = sorted((x["seq"], x["type"]) for x in new if x["run"] == a["run_id"] and x["part"] == "inv.outbox")
    if b["version"] != a["version"] + 1 or b["event_sequence"] != n + 2 or told != [(n + 1, "inv.run.state_changed"), (n + 2, "inv.containment.run_cancelled")] or sum(x["run"] == a["run_id"] and x["part"] == "inv.evidence" for x in new) != 1:
        stop("취소의 기록이 정한 순서나 개수와 다릅니다. 행을 고치지 않고 알립니다", 3)
mark("s7-checked") # observer는 이 표식이 있어야 켠다
print("OLD_RUNS_CANCELLED 4", identity[:12], "증거", sum(x["part"] == "inv.evidence" for x in new), "전달", sum(x["part"] == "inv.outbox" for x in new))
PY
)
