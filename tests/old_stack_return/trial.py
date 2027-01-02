"""Once on a disposable GitHub machine: stop the old server, bring it back with the approved block, look, stop it again, then go on.
argv: same | ask | changed | expired | expired-file | expired-volume (how the old API gets its settings). The old API is the real one (96afd799); everything else old is the made-up shape."""
import errno, hashlib, json, os, re, select, shutil, signal, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid(): sys.exit("disposable hosted machine only")
import jwt, psycopg
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg import sql
HERE, CASE = Path(__file__).resolve().parent, sys.argv[1]
sys.path.insert(0, str(HERE))
import old_db_shape as shape
from login_server import LoginServer
TOP = Path("/opt/saintvision"); LEGACY, PRODUCT, PY = TOP / "legacy", TOP / "product", str(TOP / "venv/bin/python")
REV, T = "825de23c349467ee959921bf426ded0194bdb7a8", "11111111-2222-4333-8444-555555555555"
NODE, WORD, HOST, BASE, PORT = "nod_" + "1" * 26, os.urandom(32).hex(), os.uname().nodename, "sample", 25434
ISSUER, API = "https://login.invalid/realms/old", "http://127.0.0.1:8080"
PRIVATE, KIT, STACK = Path("/root/private"), Path("/root/sv-tools/db-move"), Path("/var/lib/sv-old-stack")
ME = "oidc:" + hashlib.sha256(json.dumps([ISSUER, "owner"], separators=(",", ":")).encode()).hexdigest()
marks, count, began = [], 0, time.time()

def sh(*a, **k):
    done = subprocess.run([str(x) for x in a], capture_output=True, text=True, **k)
    assert done.returncode == 0, (a[:5], done.stdout[-400:], done.stderr[-900:])
    return done.stdout.strip()

def paste(text, answer=None):
    script = HERE / ".run"
    head = (HERE / "blocks/NB-T0.bash").read_bytes() + f"\nexport PYTHON_BIN={PY} PRIVATE={PRIVATE} REPO={PRODUCT} APPROVED_SHA={REV} PYTHONDONTWRITEBYTECODE=1 TERM=xterm\n".encode()
    script.write_bytes(head + text.encode())
    pid, fd = os.forkpty()
    if not pid: os.execl("/bin/bash", "bash", str(script))
    out, told, end = b"", set(), time.time() + 300
    while True:
        if not select.select([fd], [], [], max(0, end - time.time()))[0]:
            os.kill(pid, signal.SIGKILL); raise SystemExit("timeout " + out.decode(errors="replace"))
        try: part = os.read(fd, 65536)
        except OSError as e:
            if e.errno == errno.EIO: break
            raise
        if not part: break
        out += part; seen = out.decode("utf-8", "replace")
        for mark, reply in ((r"화면에 나오지 않음\): ", lambda m: answer), (r"다 보셨으면 q", lambda m: "q"), (r"HOLD 를 적으세요: ", lambda m: "CANCEL_OK\n"), (r"번호 (\d{4}): ", lambda m: f"{HOST} {m[1]}\n")):
            m = re.search(mark, seen)
            if m and mark not in told: told.add(mark); os.write(fd, reply(m).encode())
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]); os.close(fd)
    out = out.decode("utf-8", "replace").replace("\r\n", "\n"); assert WORD not in out, "password shown"
    return status, out

def block(nb, fields, want, refuse=False, answer=None):
    """Every field filled once; want is a line of the answer; refuse: it has to stop with that reason."""
    global count
    text = (HERE / f"blocks/NB-{nb}.bash").read_text("utf-8")
    for k, v in fields.items():
        text, n = re.subn(rf"(?m)(^|[ ;]){k}='<[^'\n]*>'", lambda m: f"{m[1]}{k}='{v}'", text); assert n == 1, (nb, k, n)
    t = time.time(); status, out = paste(text, answer); label = " ".join(("NB-" + nb, fields.get("STEP", "")))
    assert f"종료 코드 {status}" in out and "Traceback" not in out and (status != 0) == refuse and re.search(want, out, re.M), (label, status, out)
    count += 1; marks.append((label, round(time.time() - t, 1))); print("STOPPED" if refuse else "PASS", label, f"{time.time() - t:.1f}s", re.search(want + ".*", out, re.M)[0][:110], flush=True)
    return out

def move(action, want, refuse=False):
    """NB-229a exactly as pasted in its own window."""
    global count
    text = (HERE / "blocks/move-window.bash").read_text("utf-8"); home = Path("/run/sv-move-db/old")
    values = dict(kit=KIT, repo=PRODUCT, py=PY, sha=REV, service=home / "service", bundle=PRIVATE / "bundle", ref=KIT / "ref.json", refpin=hashlib.sha256((KIT / "ref.json").read_bytes()).hexdigest(), space_record=PRIVATE / "space.json", space_pin=SPACE)
    values["pass"] = home / "pass"
    for k, v in values.items():
        text, n = re.subn(rf"(?m)^{k}='<[^'\n]*>'", lambda m: f"{k}='{v}'", text); assert n == 1, k
    t = time.time(); status, out = paste(text + f"\nmove {action}; r=$?; echo \"종료 코드 $r\"; exit $r\n")
    assert (status != 0) == refuse and re.search(want, out, re.M), (action, status, out)
    count += 1; marks.append(("NB-229a " + action, round(time.time() - t, 1))); print("STOPPED" if refuse else "PASS", "NB-229a", action, f"{time.time() - t:.1f}s", re.search(want + ".*", out, re.M)[0][:110], flush=True)
    return out

def rows():
    """Every table of the old database: how many rows and a digest of them all."""
    got = {}
    with psycopg.connect(DSN) as c:
        for s, n in c.execute("select schemaname,tablename from pg_tables where schemaname in ('inv','public') order by 1,2").fetchall():
            got[s + "." + n] = c.execute(sql.SQL("select count(*), md5(coalesce(string_agg(md5(x::text), '' order by md5(x::text)),'')) from {} x").format(sql.Identifier(s, n))).fetchone()
    return got

def compare(what, a, b):
    print("ROWS", what, len(b), "tables, changed:", [(k, a.get(k, [None])[0], b[k][0]) for k in b if a.get(k) != b[k]] or "none", flush=True); return [k for k in b if a.get(k) != b[k]]

def ask(path, token=None):
    r = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + token} if token else {})
    with urllib.request.urlopen(r, timeout=10) as f: return json.loads(f.read())

def token(n):
    now = int(time.time())
    return jwt.encode(dict(iss=ISSUER, aud="old-api", sub="owner", iat=now, exp=now + 900, jti=f"t{n}", client_id="old-screen", scope="inv.api"), KEY, "RS256", headers=dict(kid="k1", typ="at+jwt"))

def person(n):
    """What the owner looks at: signed in, the three workspaces. A new token every time stands for signing in again."""
    for _ in range(150):
        try:
            if ask("/readyz").get("status") == "ready": break
        except (OSError, urllib.error.URLError): pass
        time.sleep(1)
    else: raise SystemExit("old API is not ready\n" + subprocess.run(["docker", "logs", "--tail", "15", "x-api"], capture_output=True, text=True).stderr[-1500:])
    me = ask("/v1/session", token(n)); seen = ask("/v1/projects/prj_" + "0" * 26 + "/workspaces", token(n))
    try: ask("/v1/session"); raise SystemExit("answered without signing in")
    except urllib.error.HTTPError as e: assert e.code == 401, e.code
    assert me["subjectId"] == ME; names = sorted(w.get("workspaceId") or w.get("workspace_id") for w in seen["workspaces"]); assert len(names) == 3, seen
    return names

def public(key):
    n = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True) | dict(kid="k1", alg="RS256", use="sig"); n.pop("key_ops", None); return n

def trust(seconds):
    """A bundle made by the product's own builder for this long. Nobody ever edits an end time here: a short one simply runs out."""
    code = "import sys,json,datetime as d;sys.path.insert(0,sys.argv[1]);from tools.make_oidc_trust_bundle import build_bundle as b;print(json.dumps(b(json.load(sys.stdin),issuer=sys.argv[2],now=d.datetime.now(d.timezone.utc),ttl_seconds=int(sys.argv[3]))))"
    made = subprocess.run([PY, "-IB", "-c", code, PRODUCT, ISSUER, str(seconds)], input=json.dumps(dict(keys=[public(KEY)])), capture_output=True, text=True, check=True).stdout
    raw = KITOLD / "jwks.json"; new = KITOLD / ".jwks"
    new.write_text(made); os.chown(new, 65532, 65532); new.chmod(0o600); os.replace(new, raw)

def old_api():
    global KEY, KITOLD
    KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048); root = Path("/srv/former"); root.mkdir()
    if CASE == "expired-volume": sh("docker", "volume", "create", "old-config"); KITOLD = Path(sh("docker", "volume", "inspect", "-f", "{{.Mountpoint}}", "old-config"))
    else: KITOLD = root / "config"; KITOLD.mkdir()
    folders = [root / n for n in ("working", "objects", "restore")]
    for f in folders: f.mkdir(mode=0o700); os.chown(f, 65532, 65532)
    trust(6 * 86400)
    sh("openssl", "genpkey", "-algorithm", "ED25519", "-out", KITOLD / "signer.pem"); sh("openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3", "-subj", "/CN=made-up", "-keyout", KITOLD / "tls-key.pem", "-out", KITOLD / "tls.pem")
    cfg = "/run/saintvision/"
    doc = dict(allowedOrigins=["https://old.invalid"], business=True, identity=dict(audience="old-api", client_ids=["old-screen"], issuer=ISSUER, jwks_file=cfg + "jwks.json", tenant_id=T),
               workspace=dict(nodeId=NODE, workingRoot="/working", snapshotObjectRoot="/objects", restoreRoot="/restore", resources=dict(cpu="res_" + "1" * 26, memory="res_" + "2" * 26), profile=dict(version="old-1", images=["sha256:" + "a" * 64], executables=["/usr/local/bin/python"]),
                              policyVersion="old-1", signingKeyFile=cfg + "signer.pem", tls=dict(ca_file=cfg + "tls.pem", certificate_file=cfg + "tls.pem", key_file=cfg + "tls-key.pem")))
    (KITOLD / "api.json").write_text(json.dumps(doc))
    for p in (*KITOLD.iterdir(), KITOLD): os.chown(p, 65532, 65532); p.chmod(0o700 if p.is_dir() else 0o600)
    auth = {}
    with psycopg.connect(DSN) as c:
        for role in ("prior_api", "prior_biz"): auth[role] = os.urandom(32).hex(); c.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(role), sql.Literal(auth[role])))
    at = f"@127.0.0.1:{PORT}/{BASE}"; env = dict(os.environ, INV_RECOVERY_EPOCH=T, INV_API_CONFIG=cfg + "api.json", INV_RUNTIME_DSN=f"host=127.0.0.1 port={PORT} dbname={BASE} user=prior_api password=" + auth["prior_api"], INV_BUSINESS_DSN="postgresql+psycopg://prior_biz:" + auth["prior_biz"] + at)
    if CASE == "expired-volume": kept = ["-v", "old-config:/run/saintvision:ro"]
    elif CASE == "expired-file": kept = [y for f in KITOLD.iterdir() for y in ("-v", f"{f}:/run/saintvision/{f.name}:ro")]
    else: kept = ["-v", f"{KITOLD}:/run/saintvision:ro"]
    more = [y for f in folders for y in ("-v", f"{f}:/{f.name}")]
    why = "import inspect,inv.app as a;exec(inspect.getsource(a.create_configured_app).replace(') from None',')'),a.__dict__);a.create_configured_app();print('CONFIG_OK')"  # the product hides the reason
    seen = subprocess.run(["docker", "run", "--rm", "--network", "host", *kept, *more, "-e", "INV_RUNTIME_DSN", "-e", "INV_BUSINESS_DSN", "-e", "INV_RECOVERY_EPOCH", "-e", "INV_API_CONFIG", "trial-old-api", "python", "-c", why], env=env, capture_output=True, text=True)
    assert "CONFIG_OK" in seen.stdout, seen.stderr[:3000]
    box = sh("docker", "run", "-d", "--network", "host", "--restart", "unless-stopped", "--name", "x-api", *kept, *more, "-e", "INV_RUNTIME_DSN", "-e", "INV_BUSINESS_DSN", "-e", "INV_RECOVERY_EPOCH", "-e", "INV_API_CONFIG",
             "trial-old-api", "uvicorn", "saintvision.server:create_app", "--factory", "--no-proxy-headers", "--no-access-log", "--host", "127.0.0.1", "--port", "8080", env=env)
    idle = lambda n: sh("docker", "run", "-d", "--name", "x-" + n, "--network", "none", "--restart", "unless-stopped", "--stop-signal", "SIGKILL", "--entrypoint", "sleep", shape.IMAGE, "infinity")
    return dict(API=box, OBSERVER=idle("observer"), SCREENS=" ".join(idle(f"screen{i}") for i in range(4)), DB=DB, LOGIN=idle("login"), DB_NAME=BASE, DB_USER="postgres", FOLDERS=" ".join(map(str, folders)))

def stack(step, want, pin="none", **k): return block("230", dict(OLD, STEP=step, PIN=pin), want, **k)
def first(step, want, api="none", sha="none", seen="none", **k): return block("398", dict(STEP=step, API=api, FIRST=sha, SEEN=seen), want, **k)
def alive(seen="same", want="^OLD_STACK_ALIVE 60", **k): return block("434", dict(SEEN=seen), want, **k)
def renew(step, want, **k): return block("435", dict(STEP=step, API=OLD["API"]), want, **k)
def runs(**k): return block("158", dict(STEP="check", WHEN="old", PG="trial-old-db", DB=BASE), k.pop("want", "^OLD_RUNS_SAME old"), **k)
def value(out, key): return re.search(rf"^{key} ([0-9a-f]{{64}})", out, re.M)[1]

# the old server as it is before the day
PRIVATE.mkdir(mode=0o700); KIT.parent.mkdir(mode=0o700); shutil.copytree(HERE / "kit", KIT); KIT.chmod(0o700)
for p in KIT.iterdir(): p.chmod(0o600); os.chown(p, 0, 0)
DB = shape.start("trial-old-db", BASE, WORD, PORT, ask=CASE == "ask"); DSN = f"postgresql://postgres:{WORD}@127.0.0.1:{PORT}/{BASE}"
sh(PY, "-B", "-m", "alembic", "upgrade", "0068", cwd=LEGACY, env=dict(os.environ, INV_MIGRATION_DSN=DSN.replace("://", "+psycopg://"), PYTHONPATH=":".join(str(LEGACY / p) for p in ("tools", "src", "services/control-plane/src"))))
sh(PY, "-B", HERE / "rows.py", DSN, T, T, NODE, ME)
def reference():
    """The kit's structure reference is exact to the pg_dump build and the old database. Say where this made-up one differs, then use its own as the reference of this run."""
    code = ("import json,sys,runpy,psycopg;from pathlib import Path;k,d=sys.argv[1:];sys.path[:0]=[str(Path.cwd()/x) for x in ('tools','src','services/control-plane/src')];m=runpy.run_path(k+'/move68.py');f=Path(k)/'ref.json';r=json.loads(f.read_bytes());c=psycopg.connect(d)\n"
            "c.execute('set transaction isolation level repeatable read read only');m['settings'](c);got=json.loads(json.dumps(m['ref'](c,True),default=str));want=r['native']\n"
            "def diff(a,b,at=''):\n    return [x for n in sorted(set(a)|set(b)) for x in diff(a.get(n),b.get(n),at+'/'+n)] if isinstance(a,dict) and isinstance(b,dict) else ([at] if a!=b else [])\n"
            "print('REFERENCE differs at',diff(got,want) or 'nothing');r['native']=got;f.write_bytes(m['encode'](r))")
    ask_ = dict(os.environ, PATH="/usr/lib/postgresql/16/bin:/usr/bin:/bin", PGHOST="127.0.0.1", PGPORT=str(PORT), PGUSER="postgres", PGPASSWORD=WORD, PGDATABASE=BASE)
    seen = subprocess.run([PY, "-IB", "-c", code, KIT, DSN], cwd=PRODUCT, env=ask_, capture_output=True, text=True); assert seen.returncode == 0, seen.stderr[-2500:]
    print(seen.stdout.strip(), "|", sh("/usr/lib/postgresql/16/bin/pg_dump", "--version"), flush=True)

reference(); OLD = old_api()
LOGIN = LoginServer(ISSUER, public(KEY), Path("/root/login")); LOGIN.up(); (TOP / "login_keys.py").write_bytes((HERE / "login_keys.py").read_bytes())
pinned = value(block("198a", dict(TOOL=TOP / "login_keys.py", ISSUER=ISSUER, CA=LOGIN.ca, KEYS_SHA="none"), "^KEYS_SHA256"), "KEYS_SHA256"); block("198a", dict(TOOL=TOP / "login_keys.py", ISSUER=ISSUER, CA=LOGIN.ca, KEYS_SHA=pinned), "^LOGIN_KEYS_PINNED")
print("READY", f"{time.time() - began:.0f}s", flush=True)
for a in (dict(STEP="show", WHEN="none"), dict(STEP="save", WHEN="none")): block("158", dict(a, PG="trial-old-db", DB=BASE), "OLD_RUNS_ANSWER CANCEL_OK" if a["STEP"] == "show" else "^OLD_RUNS_SAVED")

# the day, rows 5-10: everything that can be looked at before the stop
mine = person(0); r0 = rows()
block("323", dict(STEP="old", DB=DB, DB_NAME=BASE, OUT="none", PIN="none"), "^MOVE_DB_OPEN old", answer=WORD + "\n")
SPACE = value(block("366", {}, "^REPLACE_REVIEW"), "REPLACE_REVIEW")
pin = value(stack("look", "^OLD_STACK_PIN"), "OLD_STACK_PIN"); move("precheck", "SOURCE_68_OK"); runs()
renew("look", "^OLD_LOGIN_ENOUGH 14[34]$"); renew("renew", "^OLD_LOGIN_ENOUGH 14[34]$")
if CASE != "expired-file": trust(71 * 3600); first("before", "중단: 72시간이 남지 않았습니다", api=OLD["API"], refuse=True); trust(6 * 86400)
first("before", "^OLD_LOGIN_KEEPS 14[34]$", api=OLD["API"])

# row 11: the first stop
one = value(stack("stop", "^OLD_STACK_STOPPED", pin), "OLD_FOLDERS_SHA"); r1 = rows(); compare("first stop against before", r0, r1); t1 = time.time()
first("after", "중단: 옛 서버를 켰다가 다시 멈춘 기록이 없습니다", sha=one, seen="same", refuse=True)
if CASE.startswith("expired"):  # a few days later: the login trust has really run out, and the way back goes through the login server
    def runs_out():
        trust(30); renew("look", "^OLD_LOGIN_SHORT"); time.sleep(32)
        assert json.loads((KITOLD / "jwks.json").read_bytes())["expiresAt"] < time.time()
    held = lambda: hashlib.sha256((KITOLD / "jwks.json").read_bytes()).hexdigest()
    alive(want="back이 아직 끝나지 않았습니다", refuse=True); runs_out(); dead = held()
    stack("back", "^OLD_STACK_RESTORED"); time.sleep(20)  # the approved block alone calls this restored
    print("API after back:", sh("docker", "inspect", "-f", "{{.State.Status}} restarts {{.RestartCount}}", OLD["API"]), flush=True)
    for seen in ("same", "no"): alive(seen, "옛 서버가 돌아오지 않았습니다", refuse=True)
    LOGIN.down(); renew("renew", "새 자료를 받지 못했습니다", refuse=True)
    LOGIN.key = public(rsa.generate_private_key(public_exponent=65537, key_size=2048)); LOGIN.up(); renew("renew", "승인한 것과 다릅니다", refuse=True); LOGIN.key = public(KEY); assert held() == dead
    renew("renew", "^OLD_LOGIN_RENEWED 16[67]"); assert held() != dead; s = (KITOLD / "jwks.json").stat(); assert (s.st_uid, s.st_gid, s.st_mode & 0o777) == (65532, 65532, 0o600) and not [p.name for p in KITOLD.iterdir() if p.name.startswith(".")]
    t = time.time(); assert person(1) == mine; print(f"the old API came back by itself {time.time() - t:.0f}s after the renewal", flush=True); alive()
    # the order of the guide: everything stopped, run out, renew first, then the way back
    stack("stop", "^OLD_STACK_STOPPED", pin); move("precheck", "SOURCE_68_OK"); stack("db", "^OLD_DB_STOPPED"); runs_out(); renew("renew", "^OLD_LOGIN_RENEWED 16[67]"); renew("look", "^OLD_LOGIN_ENOUGH 16[67]")
    stack("back", "^OLD_STACK_RESTORED"); assert person(2) == mine == person(3); alive(); print("TIMES", marks); print("OLD_STACK_RETURN_PASS", CASE, count); sys.exit()

# bring it back, look, stop it again
stack("back", "^OLD_STACK_RESTORED"); assert person(1) == mine == person(2); on = time.time(); alive()
compare("while it is on again", r1, rows())
first("after", "중단: 옛 서버를 켰다가 다시 멈춘 기록이 없습니다", sha=one, seen="same", refuse=True)
if CASE == "changed":
    with psycopg.connect(DSN) as c: c.execute("insert into public.workspaces(tenant_id,project_id,workspace_id,name,status,created_by_user_id) select tenant_id,project_id,%s,'late','ready',created_by_user_id from public.workspaces limit 1", ("wsp_" + "7" * 26,))
    move("precheck", "STOP|중단|ValueError", refuse=True)
    stack("stop", "^OLD_STACK_STOPPED", pin); move("backup", "STOP|중단|ValueError", refuse=True); assert not (PRIVATE / "bundle/manifest.json").exists()
    stack("back", "^OLD_STACK_RESTORED")
    with psycopg.connect(DSN) as c: c.execute("delete from public.workspaces where workspace_id=%s", ("wsp_" + "7" * 26,)); c.execute("insert into inv.runs(tenant_id,project_id,run_id) select tenant_id,project_id,%s from inv.projects", ("run_" + "7" * 26,))
    move("precheck", "SOURCE_68_OK"); runs(want="중단", refuse=True)
    print("OLD_STACK_RETURN_PASS", CASE, count); sys.exit()
move("precheck", "SOURCE_68_OK"); runs()
two = value(stack("stop", "^OLD_STACK_STOPPED", pin), "OLD_FOLDERS_SHA"); assert two == one; off = time.time()
first("after", "사람이 본 것이 same이 아닙니다", sha=one, seen="no", refuse=True); first("after", "폴더 기록이 다릅니다", sha="ab" * 32, seen="same", refuse=True); assert not (STACK / "return-proof").exists()
proof = value(first("after", "^OLD_STACK_RETURNED", sha=one, seen="same"), "OLD_STACK_RETURNED"); assert value(first("after", "^OLD_STACK_RETURNED", sha=one, seen="same"), "OLD_STACK_RETURNED") == proof == hashlib.sha256((STACK / "return-proof").read_bytes()).hexdigest()
print((STACK / "return-proof").read_text()); r2 = rows(); compare("second stop against the first", r1, r2)

# row 13: the dump is of the database as it is after the second stop
move("backup", "BACKUP_68"); compare("after the dump", r2, rows())
listing = subprocess.run(["/usr/lib/postgresql/16/bin/pg_restore", "-l", PRIVATE / "bundle/snapshot.dump"], capture_output=True, text=True); assert listing.returncode == 0 and "TABLE DATA" in listing.stdout
block("323", dict(STEP="close-old", DB="none", DB_NAME="none", OUT="none", PIN="none"), "^MOVE_DB_CLOSED old")
# row 16, and the whole way back with the database itself stopped. Not part of the day: this is what the day's line does not show by itself
stack("db", "^OLD_DB_STOPPED"); stack("back", "^OLD_STACK_RESTORED"); assert person(3) == mine; alive("no", "사람이 본 것이 same이 아닙니다", refuse=True); compare("database stopped and started", r2, rows())
print("TIMES", marks, "first stop to second stop", round(off - t1), "s"); print("OLD_STACK_RETURN_PASS", CASE, count)
