"""Classify WAL between the actual fence positions in disposable hosted tests."""
import os
from pathlib import Path
import re
import sys

MANAGERS = {"Heap", "Heap2", "Btree", "Standby", "Transaction", "XLOG", "Sequence", "Other"}
RECORDS = {"LOCK", "LOCK_UPDATED", "COMMIT", "ABORT", "INSERT", "UPDATE", "HOT_UPDATE", "DELETE",
           "MULTI_INSERT", "PRUNE", "VACUUM", "VISIBLE", "FREEZE_PAGE", "RUNNING_XACTS", "FPI",
           "FPI_FOR_HINT", "CHECKPOINT_ONLINE", "CHECKPOINT_SHUTDOWN", "LOG", "Other"}
WAL_LINE = re.compile(r"first-record wal (baseline|seal|insert|scan) (" + "|".join(sorted(MANAGERS))
                      + ") (" + "|".join(sorted(RECORDS)) + r") count=[0-9]{1,18}")
POSITION = r"[0-9A-F]{1,8}/[0-9A-F]{1,8}"


def run_cli():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import node_first_record_command as command
    import node_restore_guard as guard

    positions = []
    def observe(frame, event, arg):
        if event == "return" and frame.f_code is guard._fence_for.__code__ and isinstance(arg, tuple):
            positions.append(arg[1])
        elif event == "call" and frame.f_code is guard.compare.__code__:
            positions[:] = [frame.f_locals[k]["wal"] for k in ("old", "new")]

    sys.setprofile(observe)
    try:
        result = command.main()
    finally:
        sys.setprofile(None)
    if result and len(positions) >= 2:
        print("wal-window", *positions[-2:], file=sys.stderr)
    return result


def summarize(dsn, action, stderr):
    import psycopg
    windows = re.findall(rf"^wal-window ({POSITION}) ({POSITION})$", stderr.decode("ascii", "replace"), re.M)
    if not windows or windows[-1][0] == windows[-1][1]:
        return
    # After refusal, inspect the original interval from a different database.
    with psycopg.connect(dsn, dbname="template1") as inspector:
        inspector.execute("CREATE EXTENSION IF NOT EXISTS pg_walinspect")
        rows = inspector.execute("""
            SELECT resource_manager,record_type,count(*) FROM pg_get_wal_records_info(%s::pg_lsn,%s::pg_lsn)
            GROUP BY 1,2 ORDER BY 1,2
        """, windows[-1]).fetchall()
        inspector.rollback()  # Keep template1 unchanged for future databases.
    for manager, kind, count in rows:
        manager = manager if manager in MANAGERS else "Other"
        kind = kind if kind in RECORDS else "Other"
        line = f"first-record wal {action} {manager} {kind} count={count}"
        if WAL_LINE.fullmatch(line):
            print(line, flush=True)
            if path := os.getenv("TRANSITION_ADMISSION_LOG"):
                with open(path, "a", encoding="ascii") as log:
                    print(line, file=log)


if __name__ == "__main__":
    raise SystemExit(run_cli())
