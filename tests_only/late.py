"""Rewrite the observer test for one case: old or new reading, and what happens around the stop."""
import subprocess, sys
from pathlib import Path
code, case = sys.argv[1:]
path = Path("tests/integration/pc3_observer_release.py")
if code == "old":
    path.write_text(subprocess.check_output(["git", "show", "9be48772a12b560add379a0875729dcf845379d3:" + str(path)], text=True))
t = path.read_text()
def put(anchor, text, before=True):
    global t
    assert t.count(anchor) == 1, anchor
    t = t.replace(anchor, text + anchor if before else anchor + text)
stop = "            a.daemon.send_signal(signal.SIGSTOP)\n"
if case == "late":
    put(stop, '''            db.execute("CREATE FUNCTION public.slow_store() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN PERFORM pg_catalog.pg_sleep(1.5); RETURN NEW; END'")
            db.execute("CREATE TRIGGER slow_store BEFORE UPDATE OF heartbeat_at ON inv.nodes FOR EACH ROW EXECUTE FUNCTION public.slow_store()")
            limit = time.monotonic() + 20
            while not db.execute("SELECT 1 FROM pg_stat_activity WHERE wait_event='PgSleep' AND datname=current_database()").fetchone():
                assert time.monotonic() < limit
                time.sleep(.02)
            print("LATE CASE: stopped while the answer was being stored", flush=True)
''')
    put("            a.daemon.send_signal(signal.SIGCONT)\n            restored", '''            db.execute("DROP TRIGGER slow_store ON inv.nodes")
''')
if case == "after":
    put("            offline = wait_for(", '''            db.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (a.e.node,))
''')
if case == "twice":
    put(stop, '''            def write():
                with psycopg.connect(postgres.owner, autocommit=True) as other:
                    for _ in range(2):
                        time.sleep(3)
                        other.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (a.e.node,))
            import threading
            threading.Thread(target=write).start()
''')
if case in ("early", "back"):
    # early: offline for two seconds, then one late heartbeat brings it back. back: the heartbeat goes backwards.
    steps = (["status='offline'", "status='online',heartbeat_at=clock_timestamp()"] if case == "early"
             else ["heartbeat_at=heartbeat_at-interval '1 second'"])
    put(stop, f'''            def write():
                with psycopg.connect(postgres.owner, autocommit=True) as other:
                    for change in {steps!r}:
                        time.sleep(2)
                        other.execute("UPDATE inv.nodes SET " + change + " WHERE node_id=%s", (a.e.node,))
            import threading
            threading.Thread(target=write).start()
''')
path.write_text(t)
