"""Classify WAL between the actual fence positions in disposable hosted tests."""
from collections import Counter
from contextlib import contextmanager
import os
from threading import Event, Thread
import time

from pathlib import Path
import re
import sys

MANAGERS = {"Heap", "Heap2", "Btree", "Standby", "Transaction", "XLOG", "Sequence", "Other"}
RECORDS = {"LOCK", "LOCK_UPDATED", "COMMIT", "ABORT", "INSERT", "UPDATE", "HOT_UPDATE", "DELETE",
           "MULTI_INSERT", "PRUNE", "VACUUM", "VISIBLE", "FREEZE_PAGE", "RUNNING_XACTS", "FPI",
           "FPI_FOR_HINT", "CHECKPOINT_ONLINE", "CHECKPOINT_SHUTDOWN", "LOG", "INSERT_LEAF", "NEWROOT",
           "INSERT_UPPER", "SPLIT_L", "SPLIT_R", "Other"}
WAL_LINE = re.compile(r"first-record wal (baseline|seal|insert|scan) (" + "|".join(sorted(MANAGERS))
                      + ") (" + "|".join(sorted(RECORDS)) + r") count=[0-9]{1,18}"
                      r"(?: relation=(?:system|business|index|other|none|mixed|unknown)"
                      r" autovacuum=(?:seen|not-seen|unknown) checkpoint=(?:seen|not-seen|unknown)"
                      r" evidence=(?:records|no-window|no-change|empty|unavailable))?")
POSITION = r"[0-9A-F]{1,8}/[0-9A-F]{1,8}"


def run_cli():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import node_first_record_command as command
    import node_restore_guard as guard

    positions = []
    import json
    import psycopg
    import node_first_record as record
    inspector = None
    sent = False
    if sys.argv[1] == "insert" and "--capture-dir" in sys.argv:
        slot = Path(sys.argv[sys.argv.index("--capture-dir")+1])
        sentinel = slot.parent / "injected"
        assert os.environ["GITHUB_ACTIONS"] == "true"
        assert slot.is_relative_to("/var/lib/transition-interruption")
        if not sentinel.exists():
            request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
            inspector = psycopg.connect(request["database"]["dsn"], dbname="template1", autocommit=True)
    def observe(frame, event, arg):
        nonlocal sent
        if inspector and not sent and event == "call" and frame.f_code is record.in_window.__code__ and frame.f_back.f_code is record.insert.__code__:
            assert len(positions) >= 2 and positions[-1] == positions[-2]
            inspector.execute("SELECT pg_log_standby_snapshot()")
            sentinel.touch(exist_ok=False)
            sent = True
        if event == "return" and frame.f_code is guard._fence_for.__code__ and isinstance(arg, tuple):
            positions.append(arg[1])
        elif event == "call" and frame.f_code is guard.compare.__code__:
            # When checking prior data inside a refused scan, both sample
            # starts coincide. Keep the actual two fence positions instead.
            pair = [frame.f_locals[k]["wal"] for k in ("old", "new")]
            if pair[0] != pair[1]:
                positions[:] = pair

    sys.setprofile(observe)
    try:
        result = command.main()
    finally:
        sys.setprofile(None)
    if result and len(positions) >= 2:
        print("wal-window", *positions[-2:], file=sys.stderr)
    return result


@contextmanager
def monitor(dsn):
    """Sample from outside the fenced DB. Not seeing a worker never proves absence."""
    import psycopg

    done = Event()
    seen = set()

    def sample():
        try:
            with psycopg.connect(dsn, dbname="template1", autocommit=True,
                                 connect_timeout=2, options="-c statement_timeout=1000") as c:
                while not done.is_set():
                    vacuum, checkpoint = c.execute("""
                        SELECT bool_or(backend_type='autovacuum worker'),
                               bool_or(backend_type='checkpointer' AND wait_event IS DISTINCT FROM 'CheckpointerMain')
                        FROM pg_stat_activity
                    """).fetchone()
                    seen.add("sample")
                    if vacuum:
                        seen.add("autovacuum")
                    if checkpoint:
                        seen.add("checkpoint")
                    done.wait(0.05)
        except psycopg.Error:
            seen.add("unknown")

    thread = Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield seen
    finally:
        done.set()
        thread.join(timeout=3)
        if thread.is_alive():
            seen.add("unknown")


def _relations(dsn):
    import psycopg

    # Only after refusal. Never resolve a different database's file number locally.
    with psycopg.connect(dsn, connect_timeout=2) as c:
        return dict(((db, space, fileno), kind) for db, space, fileno, kind in c.execute("""
            SELECT CASE WHEN c.relisshared THEN 0 ELSE d.oid END,
                   coalesce(nullif(c.reltablespace,0),d.dattablespace), pg_relation_filenode(c.oid),
                   CASE WHEN c.relkind='i' THEN 'index'
                        WHEN n.nspname IN ('pg_catalog','pg_toast','information_schema') THEN 'system'
                        WHEN n.nspname IN ('inv','public','sv_transition') THEN 'business'
                        ELSE 'other' END
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            CROSS JOIN pg_database d WHERE d.datname=current_database()
              AND c.relkind IN ('r','i','m','S','t')
        """))


def _classes(dsn, window):
    import psycopg

    with psycopg.connect(dsn, dbname="template1", connect_timeout=2) as inspector:
        # WAL insertion can lead flushing. Wait only for the diagnostic reader.
        for _ in range(20):
            if inspector.execute("SELECT pg_current_wal_flush_lsn()>=%s::pg_lsn",
                                 (window[1],)).fetchone()[0]:
                break
            time.sleep(0.05)
        else:
            return None
        inspector.execute("CREATE EXTENSION IF NOT EXISTS pg_walinspect")
        rows = inspector.execute("""
            SELECT r.start_lsn,r.resource_manager,r.record_type,
                   b.reldatabase,b.reltablespace,b.relfilenode
            FROM pg_get_wal_records_info(%s::pg_lsn,%s::pg_lsn) r
            LEFT JOIN pg_get_wal_block_info(%s::pg_lsn,%s::pg_lsn,false) b USING(start_lsn)
        """, window * 2).fetchall()
        inspector.rollback()
    try:
        mapping = _relations(dsn)
    except psycopg.Error:
        mapping = {}
    records = {}
    for start, manager, kind, db, space, fileno in rows:
        kind = kind.removesuffix("+INIT")
        classes = records.setdefault((start, manager, kind), set())
        classes.add("none" if fileno is None else mapping.get((db, space, fileno), "unknown"))
    return Counter((m if m in MANAGERS else "Other", k if k in RECORDS else "Other",
                    next(iter(types)) if len(types) == 1 else "mixed")
                   for (_, m, k), types in records.items())


def summarize(dsn, action, stderr, activity=()):
    import psycopg

    windows = re.findall(rf"^wal-window ({POSITION}) ({POSITION})$", stderr.decode("ascii", "replace"), re.M)
    evidence = "no-window" if not windows else "no-change"
    counts = None
    if windows and windows[-1][0] != windows[-1][1]:
        try:
            counts = _classes(dsn, windows[-1])
            evidence = "unavailable" if counts is None else "records" if counts else "empty"
        except psycopg.Error:
            evidence = "unavailable"

    if counts and any(k in {"CHECKPOINT_ONLINE", "CHECKPOINT_SHUTDOWN"} for _, k, _ in counts):
        activity = set(activity) | {"checkpoint"}

    def state(name):
        if name in activity:
            return "seen"
        return "not-seen" if "sample" in activity and "unknown" not in activity else "unknown"

    for (manager, kind, relation), count in (counts or {("Other", "Other", "unknown"): 0}).items():
        line = (f"first-record wal {action} {manager} {kind} count={count} relation={relation} "
                f"autovacuum={state('autovacuum')} checkpoint={state('checkpoint')} evidence={evidence}")
        if WAL_LINE.fullmatch(line):
            print(line, flush=True)
            if path := os.getenv("TRANSITION_ADMISSION_LOG"):
                with open(path, "a", encoding="ascii") as log:
                    print(line, file=log)


if __name__ == "__main__":
    raise SystemExit(run_cli())
