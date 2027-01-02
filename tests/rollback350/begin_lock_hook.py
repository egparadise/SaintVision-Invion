"""Called from the product's own crash test at its begin, enroll and close: the real CLI is killed, then the block is pasted."""
import json, os, shutil, subprocess, sys, time
from pathlib import Path
import psycopg
from psycopg.conninfo import make_conninfo
from term import Term, expect
S, T = Path("/etc/saintvision/founding-server"), Path("/etc/saintvision/node-transition-approval")
term = {}
def block(path, step="look", bracketed=True, pin=None, **k):
    if bracketed not in term: term[bracketed] = Term(dict(REPO=os.environ["SV_REPO"], APPROVED_SHA=os.environ["SV_SHA"], PYTHON_BIN=sys.executable, PYTHONDONTWRITEBYTECODE="1", PRIVATE="/root"), bracketed)
    import hashlib
    return term[bracketed].run("NB-350.bash", STEP=step, FOUNDING=path, PIN=pin or hashlib.sha256(Path(path).read_bytes()).hexdigest(), **k)
def real(state, trust, path):
    """The block calls the unchanged product without the test's substitutes: real paths, real ownership checks."""
    os.umask(0o022); S.parent.mkdir(exist_ok=True)
    subprocess.run(["umount", S], capture_output=True); S.mkdir(exist_ok=True); subprocess.run(["mount", "--bind", state, S], check=True)
    shutil.rmtree(T, ignore_errors=True); shutil.copytree(trust, T); return T / path.relative_to(trust)
def listing(state): return {p.name: p.stat().st_ino for p in state.iterdir()}
def sql(*args): subprocess.run([*args], check=True, env={**os.environ, "PGHOST": "127.0.0.1", "PGUSER": "postgres", "PGPASSWORD": "fixture"})
def begin_phase(cli, state, trust, path, db, runtime, snap, expected):
    lock, op = state / "leaf-rotation.lock", path.parent.name; before, clean = snap(), listing(state)
    cli("begin", stop="before"); time.sleep(1); assert snap() == before; left = listing(state)
    new = {n: i for n, i in left.items() if n not in clean}; assert {n: i for n, i in left.items() if n in clean} == clean
    assert len(new) == 2 and "leaf-rotation.lock" in new and len(set(new.values())) == 1 and all(n == "leaf-rotation.lock" or n.startswith(".transition-lock-") for n in new); print("PASS a killed begin leaves one file under two names and nothing else")
    p = real(state, trust, path)
    expect("350 look before commit", block(p), 0, "^FOUNDING_LOCK_LEFT none$"); expect("350 look, pasted line by line", block(p, bracketed=False), 0, "^FOUNDING_LOCK_LEFT none$")
    expect("350 refuses another hash", block(p, pin="0" * 64), 2, "^중단: 적은 해시의"); other = p.with_name("other.json"); doc = json.loads(p.read_bytes()); doc["expires"] = doc["expires"] + " "; other.write_text(json.dumps(doc)); other.chmod(0o600)
    expect("350 refuses another founding", block(other, "release"), 3, "^중단: 이 창설 원문의 잠금이 아닙니다"); other.unlink()
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time; f=open(sys.argv[1]); fcntl.flock(f,fcntl.LOCK_EX); print(1,flush=True); time.sleep(600)", lock], stdout=subprocess.PIPE); holder.stdout.readline()
    expect("350 refuses a living holder", block(p, "release"), 3, "^중단: 이 잠금을 쥔 프로그램이"); holder.kill(); holder.wait()
    shell = term[True]; shell.broken("cat", '[ "$*" != /proc/locks ] && command cat "$@"'); expect("350 stops when the locks cannot be read", block(p, "release"), 3, "^중단: 이 잠금을 쥔 프로그램이 있는지 읽지"); shell.mended("cat")
    shell.broken("stat", '[ "$2" != %i ] && command stat "$@"'); expect("350 stops when the lock cannot be looked up", block(p, "release"), 3, "^중단: 이 잠금을 쥔 프로그램이 있는지 읽지"); shell.mended("stat"); assert lock.exists()
    from node_transition import transition_lock
    try:
        with transition_lock(lock, operation_id="another/" + "0" * 64): raise SystemExit("taken")
    except ValueError as e: assert "another writer owns" in str(e); print("PASS a lock left behind stops the next founding")
    search = T / "founding" / op / "search.json"; kept = search.read_bytes(); search.write_bytes(kept + b" ")
    expect("350 product refuses changed evidence", block(p, "release"), 3, "^중단: 제품이 풀기를 거절"); assert lock.exists(); search.write_bytes(kept)
    expect("350 wrong answer changes nothing", block(p, "release", answer=False), 2, "^중단: 대상이나 번호가"); assert lock.exists()
    expect("350 release before commit", block(p, "release"), 0, "^FOUNDING_LOCK_RELEASED none$"); assert not lock.exists() and snap() == before
    expect("350 release again", block(p, "release"), 0, "^FOUNDING_LOCK_NONE none$")
    name = db.info.dbname; sql("pg_dump", "-Fc", "-f", "/root/before.dump", name)
    cli("begin", stop="after"); assert snap() == expected and lock.exists()
    expect("350 look after commit", block(p), 0, "^FOUNDING_LOCK_LEFT prepared$"); expect("350 refuses prepared", block(p, "release"), 3, "^중단: 이 단계에서는"); assert lock.exists()
    clone = name + "_back"; sql("createdb", clone); sql("pg_restore", "--exit-on-error", "-d", clone, "/root/before.dump"); dsn = (state / "admin.dsn").read_text()
    try:
        (state / "admin.dsn").write_text(make_conninfo(runtime, dbname=clone)); expect("350 look after the database went back", block(p), 0, "^FOUNDING_LOCK_LEFT none$")
        expect("350 release after the database went back", block(p, "release"), 0, "^FOUNDING_LOCK_RELEASED none$"); assert not lock.exists()
    finally: (state / "admin.dsn").write_text(dsn); sql("dropdb", "--force", clone)
    cli("begin", reject=True); assert snap() == expected and not lock.exists(); print("BEGIN_LOCK_DONE")
def switched_phase(cli, state, trust, path, snap, expected):
    cli("enroll", stop="after"); assert snap() == expected; p = real(state, trust, path)
    expect("350 look after enroll", block(p), 0, "^FOUNDING_LOCK_LEFT switched$"); expect("350 refuses switched", block(p, "release"), 3, "^중단: 이 단계에서는")
    cli("enroll", reject=True); assert snap() == expected; print("SWITCHED_LOCK_DONE")
def complete_phase(state, trust, path):
    p = real(state, trust, path); expect("350 look after close", block(p), 0, "^FOUNDING_LOCK_LEFT complete$")
    expect("350 release after close", block(p, "release"), 0, "^FOUNDING_LOCK_RELEASED complete$"); print("COMPLETE_LOCK_DONE")
