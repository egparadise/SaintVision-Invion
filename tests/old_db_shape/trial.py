"""Ten blocks that read the old database, as they were (before) and as changed (after), on a disposable GitHub machine.
argv: moved | direct | ask | plain | new"""
import errno, hashlib, json, os, re, select, shutil, signal, subprocess, sys, time
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid():
    sys.exit("disposable hosted machine only")
HERE, SHAPE = Path(__file__).resolve().parent, sys.argv[1]
sys.path.insert(0, str(HERE))
import old_db_shape as shape
LEGACY, PY = Path("/opt/saintvision/legacy"), "/opt/saintvision/venv/bin/python"
T0 = (HERE / "before/NB-T0.bash").read_bytes()
TENANT, EPOCH = "11111111-2222-4333-8444-555555555555", "11111111-2222-4333-8444-555555555555"
NODE, WORD = "nod_" + "1" * 26, os.urandom(32).hex()
HOST = os.uname().nodename
IMAGE, BASE = shape.IMAGE, "saintvision" if SHAPE == "new" else "sample"
NAME = "saintvision-postgres" if SHAPE == "new" else "trial-old-db"
PORT = 5432 if SHAPE == "new" else 25434
passed, failed = 0, []

def sh(*a, **k):
    done = subprocess.run([str(x) for x in a], capture_output=True, text=True, **k)
    assert done.returncode == 0, (a[:4], done.stderr[-900:])
    return done.stdout.strip()

def paste(side, nb, fields, answer=None, first=""):
    """The block as it is pasted: after NB-T0 in a terminal, every field filled, every question answered once."""
    text = (HERE / side / f"NB-{nb}.bash").read_text("utf-8")
    for k, v in fields.items():
        text, n = re.subn(rf"(?m)(^|[ ;]){k}='<[^'\n]*>'", lambda m: f"{m[1]}{k}='{v}'", text)
        assert n == 1, (nb, k, n)
    script = HERE / ".run"
    script.write_bytes(T0 + f"\nexport PYTHON_BIN={PY} PYTHONDONTWRITEBYTECODE=1 TERM=xterm PATH={first}$PATH\n".encode() + text.encode())
    pid, fd = os.forkpty()
    if not pid:
        os.execl("/bin/bash", "bash", str(script))
    out, told, end = b"", set(), time.time() + 300
    while True:
        if not select.select([fd], [], [], max(0, end - time.time()))[0]:
            os.kill(pid, signal.SIGKILL); raise SystemExit("timeout " + out.decode(errors="replace"))
        try: part = os.read(fd, 65536)
        except OSError as e:
            if e.errno == errno.EIO: break
            raise
        if not part: break
        out += part
        seen = out.decode("utf-8", "replace")
        for mark, reply in ((r"화면에 나오지 않음\): ", lambda m: answer), (r"다 보셨으면 q", lambda m: "q"), (r"HOLD 를 적으세요: ", lambda m: "CANCEL_OK\n"), (r"번호 (\d{4}): ", lambda m: f"{HOST} {m[1]}\n")):
            m = re.search(mark, seen)
            if m and mark not in told:
                told.add(mark); word = reply(m)
                assert word is not None, "asked for a password: " + seen
                os.write(fd, word.encode())
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]); os.close(fd)
    out = out.decode("utf-8", "replace").replace("\r\n", "\n")
    assert f"종료 코드 {status}" in out and "Traceback" not in out, out
    assert not answer or answer.strip() not in out, "password shown"
    return status, out

def ok(side, nb, fields, marker, status=0, **k):
    global passed
    got, out = paste(side, nb, fields, **k)
    if got not in (status if isinstance(status, tuple) else (status,)) or not re.search(marker, out, re.M):
        failed.append((side, nb)); print("FAILED", side, "NB-" + nb, fields.get("STEP", ""), "exit", got, out, flush=True); return out
    passed += 1; print("PASS", side, "NB-" + nb, fields.get("STEP", ""), re.search(marker + ".*", out, re.M)[0][:60] if nb not in ("222",) else "", flush=True)
    return out

def no(side, nb, fields, why="", **k):
    global passed
    got, out = paste(side, nb, fields, **k)
    said = [l for l in out.split("\n") if l.strip() and "종료 코드" not in l]
    if got == 0 or not re.search(why, out):
        failed.append((side, nb)); print("FAILED to refuse", side, "NB-" + nb, fields.get("STEP", ""), "exit", got, out, flush=True); return
    passed += 1; print("STOPPED", side, "NB-" + nb, fields.get("STEP", ""), "exit", got, "|", " / ".join(said[-2:])[:260], flush=True)

def build():
    sh("docker", "pull", "-q", IMAGE)
    if SHAPE in ("moved", "direct", "ask"):
        box = shape.start(NAME, BASE, WORD, PORT, direct=SHAPE == "direct", ask=SHAPE == "ask")
    else:  # as all trials did until now
        sh("docker", "volume", "create", "trial-data")
        sh("docker", "run", "-d", "--name", NAME, "--restart", "unless-stopped", "-p", f"127.0.0.1:{PORT}:5432", "-v", "trial-data:/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=" + BASE, IMAGE, env=dict(os.environ, POSTGRES_PASSWORD=WORD))
        shape.wait(NAME, BASE, "-h", "127.0.0.1"); box = sh("docker", "inspect", "-f", "{{.Id}}", NAME)
    dsn = f"postgresql+psycopg://postgres:{WORD}@127.0.0.1:{PORT}/{BASE}"
    sh(PY, "-B", "-m", "alembic", "upgrade", "0068", cwd=LEGACY, env=dict(os.environ, INV_MIGRATION_DSN=dsn, PYTHONPATH=":".join(str(LEGACY / p) for p in ("tools", "src", "services/control-plane/src"))))
    sh(PY, "-B", HERE / "rows.py", dsn.replace("+psycopg", ""), TENANT, EPOCH, NODE)
    return box

def shapes(box):
    """What the blocks will meet, read back from Docker."""
    d, = json.loads(sh("docker", "inspect", box))
    print("SHAPE", SHAPE, "network", d["HostConfig"]["NetworkMode"], "published", sorted(d["NetworkSettings"]["Ports"] or {}), "mounts", sorted((m["Destination"], "named" if not re.fullmatch("[0-9a-f]{64}", m["Name"]) else "unnamed") for m in d["Mounts"]), "first", d["Path"], d["Args"][:3])

def stack(box):
    root = Path("/srv/former"); folders = [root / n for n in ("working", "objects", "restore")]
    for f in folders: f.mkdir(parents=True)
    idle = lambda n, *m: sh("docker", "run", "-d", "--name", "trial-" + n, "--network", "none", "--restart", "unless-stopped", "--stop-signal", "SIGKILL", *m, "--entrypoint", "sleep", IMAGE, "infinity")
    return dict(API=idle("api", "-v", f"{root}:/old:ro"), OBSERVER=idle("observer"), SCREENS=" ".join(idle(f"screen{i}") for i in range(4)), DB=box, LOGIN=idle("login"), DB_NAME=BASE, DB_USER="postgres", FOLDERS=" ".join(map(str, folders)), PIN="none")

def readers(box):
    """Blocks that only read: fields, what the last line has to be, exit code."""
    who = dict(DB=box, DB_NAME=BASE, DB_USER="postgres")
    far = dict(ADDR="192.0.2.7", PORT="9009", **who)
    return {"222": (dict(PG=NAME, DB=BASE, USE="new" if SHAPE == "new" else "old", EXPECTED="none", EXPECTED_SHA="none"), "^DB_BASE_READ", 0),
            "213": (dict(CONTAINER=NAME), "^WAL_STATS_SHORT", 3),  # a fresh database has less than a day of numbers
            "267a": (dict(CONTAINER=NAME, EVERY="7", FLOOR="1", WAL_AT="/srv", BASE_AT="/srv"), "^FAR_NEED=", (3, 4)),  # the answer itself: this disk may be too small, and a day of numbers is missing
            "276a": (dict(PC="PC3", OLD=box, BYTES="-"), "^BEFORE_STOP_OK PC3", 0),
            "228b": (dict(who, TENANT=TENANT, NODES=NODE), "^NODE_WORK_NONE", 0),
            "239a": (dict(who, STEP="before", TENANT=TENANT, NODES=NODE), "^RETURN_ALLOWED", 0),
            "253b": (far, "^STORE_USE no", 0)}

def read_all(side, box, stops=False):
    kept = {}
    for nb, (fields, marker, status) in readers(box).items():
        if nb == "222": fields = dict(fields, OUT=f"/root/base-{side}.json")
        if stops: no(side, nb, fields, "중단|psql: error"); continue  # two blocks end without a word of their own
        out = ok(side, nb, fields, marker, status)
        kept[nb] = re.search(r"OLD_DB_BYTES \d+", out)[0] if nb == "276a" else ""
    return kept

def old_runs(side, stops=False):
    f = lambda step, when="none": dict(STEP=step, WHEN=when, PG=NAME, DB=BASE)
    if stops: return no(side, "158", f("show"), "중단")
    for a, marker in ((f("show"), "OLD_RUNS_ANSWER CANCEL_OK"), (f("save"), "^OLD_RUNS_SAVED"), (f("check", "old"), "^OLD_RUNS_SAME old")): ok(side, "158", a, marker)

def links(side, box, stops=False):
    top = Path("/run/sv-move-db"); none = dict(DB="none", DB_NAME="none", OUT="none", PIN="none"); f = dict(none, STEP="old", DB=box, DB_NAME=BASE)
    asks = SHAPE in ("ask", "plain")
    if stops:
        no(side, "323", f, "중단", answer=WORD + "\n"); assert not os.path.lexists(top / "old"); return
    if side == "after":
        no(side, "323", dict(f, DB_NAME="nowhere"), "DB에 접속하지 못했습니다", **(dict(answer=WORD + "\n") if asks else {}))
        if asks: no(side, "323", f, "DB에 접속하지 못했습니다", answer="wrong\n")
        assert not os.path.lexists(top / "old")
    ok(side, "323", f, f"^MOVE_DB_OPEN old {BASE}", **(dict(answer=WORD + "\n") if asks else {}))
    env = dict(os.environ, PGSERVICE="move", PGSERVICEFILE=str(top / "old/service"), PGPASSFILE=str(top / "old/pass"))
    assert sh("psql", "-XAtw", "-c", "select current_user||current_setting('port')", env=env) == "postgres" + str(5432 if SHAPE == "plain" else PORT)
    assert sh("pg_dump", "-s", "-w", env=env) if shutil.which("pg_dump") else True
    ok(side, "323", f, f"^MOVE_DB_OPEN old {BASE}")
    ok(side, "323", dict(none, STEP="close-old"), "^MOVE_DB_CLOSED old")

def new_links(side, box):
    """NB-323 for the new database: the password comes from NB-231's folder and nobody is asked."""
    out = Path("/root/new-data"); top = Path("/run/sv-move-db"); none = dict(DB="none", DB_NAME="none", OUT="none", PIN="none")
    if not out.exists():
        out.mkdir(mode=0o700)
        raw = json.dumps(dict(postgres=dict(container=box, image=sh("docker", "inspect", "-f", "{{.Image}}", box), volume="trial-data"))).encode()
        for n, d in (("data-services.json", raw), ("server.env", f"POSTGRES_PASSWORD={WORD}\n".encode())): (out / n).write_bytes(d); (out / n).chmod(0o600)
    f = dict(none, STEP="new", OUT=out, PIN=hashlib.sha256((out / "data-services.json").read_bytes()).hexdigest())
    no(side, "323", dict(f, PIN="ab" * 32), "승인한 것이 아닙니다"); ok(side, "323", f, "^MOVE_DB_OPEN new saintvision"); made = {p.name: p.read_bytes() for p in (top / "new").iterdir()}
    ok(side, "323", dict(none, STEP="close-new"), "^MOVE_DB_CLOSED new"); return made

def old_stack(side, fields, stops=False):
    if stops: return no(side, "230", dict(fields, STEP="look"), "중단|psql: error")
    pin = re.search("^OLD_STACK_PIN ([0-9a-f]{64})$", ok(side, "230", dict(fields, STEP="look"), "^OLD_STACK_PIN"), re.M)[1]
    for step, marker in (("stop", "^OLD_STACK_STOPPED"), ("db", "^OLD_DB_STOPPED"), ("back", "^OLD_STACK_RESTORED")): ok(side, "230", dict(fields, STEP=step, PIN=pin if step == "stop" else "none"), marker)

def refusals(box):
    """The comparison is still there: another container, another first process, another database that answers."""
    bad = [("no database", sh("docker", "run", "-d", "--name", "x-idle", "--entrypoint", "sleep", IMAGE, "infinity"))]
    sh("docker", "volume", "create", "x-socket"); more = ("-v", "x-socket:" + shape.SOCKET)
    bad.append(("another first process", shape.start("x-init", BASE, WORD, 25441, more=("--init",))))
    sh("docker", "run", "--rm", "-v", "x-socket:/s", "--entrypoint", "chmod", IMAGE, "1777", "/s")
    shape.start("x-other", BASE, WORD, 25442, more=more); mine = shape.start("x-mine", BASE, WORD, 25443, more=more)
    sh("docker", "exec", "x-mine", "sed", "-i", "s/^25443$/25442/", shape.DATA + "/postmaster.pid")  # the record leads to the other one
    bad.append(("another database answers", mine))
    for why, cid in bad:
        print("REFUSAL", why, flush=True)
        for nb, (fields, _, _) in readers(cid).items():
            f = dict(fields)
            for k in ("PG", "CONTAINER"): f.update({k: cid} if k in f else {})
            if nb == "222": f["OUT"] = "/root/bad.json"
            if nb == "276a" and why == "another database answers": continue  # asks no database: it compares the folder itself
            no("after", nb, f, "중단")
        no("after", "158", dict(STEP="save", WHEN="none", PG=cid, DB=BASE), "중단")
        no("after", "323", dict(STEP="old", DB=cid, DB_NAME=BASE, OUT="none", PIN="none"), "중단")
        assert not os.path.lexists("/root/bad.json") and not os.path.lexists("/run/sv-move-db/old")
    for why, edit in (("not ready", "s/^25442$/25443/;s/^ready.*/starting/"), ("cut short", "$d")):
        sh("docker", "exec", "x-mine", "sed", "-i", edit, shape.DATA + "/postmaster.pid"); print("REFUSAL", why, flush=True)
        for nb, (fields, _, _) in readers(mine).items():
            f = {k: mine if k in ("PG", "CONTAINER") else v for k, v in fields.items()}
            no("after", nb, dict(f, OUT="/root/bad.json") if nb == "222" else f, "중단")
        no("after", "158", dict(STEP="save", WHEN="none", PG=mine, DB=BASE), "중단")
        no("after", "323", dict(STEP="old", DB=mine, DB_NAME=BASE, OUT="none", PIN="none"), "중단")
    for n in ("x-idle", "x-init", "x-other", "x-mine"): sh("docker", "rm", "-f", "-v", n)

def late(box, stack_fields):
    """The right answer and then a failure: not an answer."""
    at = HERE / "fake"; at.mkdir()
    (at / "docker").write_text('#!/bin/sh\n/usr/bin/docker "$@"; r=$?\ncase "$*" in *pg_read_file*) exit 1;; esac\nexit $r\n')
    (at / "cat").write_text('#!/bin/sh\n/usr/bin/cat "$@"; r=$?\ncase "$*" in */postmaster.pid) exit 1;; esac\nexit $r\n')
    for p in at.iterdir(): p.chmod(0o755)
    for nb in ("213", "267a", "228b", "239a", "222", "276a"): no("after", nb, dict(readers(box)[nb][0], **(dict(OUT="/root/bad.json") if nb == "222" else {})), "중단", first=f"{at}:")
    no("after", "230", dict(stack_fields, STEP="look"), "답하는 DB가 이 컨테이너의 DB가 아닙니다", first=f"{at}:")
    shutil.rmtree(at)

def store(box):
    """NB-253b still sees an address beside the database's own folder, and does not read the folder itself."""
    at = Path(sh("docker", "volume", "inspect", "-f", "{{.Mountpoint}}", NAME + "-keep")); fields, *_ = readers(box)["253b"]
    inside, beside = at / "cluster/note.conf", at / "note.conf"
    inside.write_text("x=192.0.2.7:9009\n"); ok("after", "253b", fields, "^STORE_USE no"); inside.unlink()
    beside.write_text("x=192.0.2.7:9009\n"); assert "예: " + NAME in ok("after", "253b", fields, "^STORE_USE yes"); beside.unlink()
    empty = Path(sh("docker", "inspect", "-f", '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Source}}{{end}}{{end}}', box)) / "note.conf"  # the image's default place is no longer passed over
    empty.write_text("x=192.0.2.7:9009\n"); assert "예: " + NAME in ok("after", "253b", fields, "^STORE_USE yes"); empty.unlink()
    other = Path("/srv/other-pg"); other.mkdir(); (other / "note.conf").write_text("x=192.0.2.7:9009\n")
    sh("docker", "run", "-d", "--name", "x-reader", "-v", f"{other}:/var/lib/postgresql/extra:ro", "--entrypoint", "sleep", IMAGE, "infinity")
    assert "예: x-reader" in ok("after", "253b", fields, "^STORE_USE yes"); sh("docker", "rm", "-f", "-v", "x-reader")

for _ in range(60):
    if sh("timedatectl", "show", "-p", "NTPSynchronized", "--value") == "yes": break
    time.sleep(1)
box = build(); shapes(box)
if SHAPE == "new":
    sh("docker", "exec", NAME, "psql", "-U", "postgres", "-d", BASE, "-c", "UPDATE public.alembic_version SET version_num='0074_device_withdrawal'")
    made = []
    for side in ("before", "after"):  # NB-253b, NB-276a and NB-230 are for the old database only
        for nb in ("222", "213", "267a", "228b", "239a"):
            f, marker, status = readers(box)[nb]; ok(side, nb, dict(f, OUT=f"/root/base-{side}.json") if nb == "222" else f, marker, status)
        old_runs(side); made.append(new_links(side, box))
    assert made[0] == made[1] and Path("/root/base-before.json").read_bytes() == Path("/root/base-after.json").read_bytes()
else:
    wrong = SHAPE != "plain"
    read_all("before", box, wrong); old_runs("before", wrong); links("before", box, wrong)
    read_all("after", box); old_runs("after"); links("after", box)
    if wrong: refusals(box); store(box)
    else: assert Path("/root/base-before.json").read_bytes() == Path("/root/base-after.json").read_bytes()
    fields = stack(box)
    if wrong: late(box, fields)
    old_stack("before", fields, wrong); old_stack("after", fields)
if failed: sys.exit(f"FAILED {failed}")
print("OLD_DB_SHAPE_PASS", SHAPE, passed)
