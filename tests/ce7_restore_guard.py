"""Claude review ce7: sequence advance that emits no WAL (synthetic fixture only). Prints CE-RESULT lines."""
from pathlib import Path
import sys
import time

import psycopg
from psycopg import sql
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pg_restore_guard import database, checkpoint, guard  # noqa: E402


def report(name, value):
    print(f"CE-RESULT {name} => {value}", flush=True)


def outcome(fn):
    try:
        return f"ACCEPTED:{fn()}"
    except guard.Refused as exc:
        return f"REFUSED:{exc.code}:{exc.counts}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR:{type(exc).__name__}:{exc}"


@pytest.fixture
def cluster():
    with database() as fixture:
        # single-slot mode, set up before any checkpoint so the gate never toggles later
        d, login = sql.Identifier(fixture.db), sql.Identifier(fixture.role)
        fixture.admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(d))
        fixture.admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(d, login))
        fixture.admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(d))
        fixture.gate(True)
        yield fixture


def su_exec(cluster, statement):
    with psycopg.connect(cluster.dsn, autocommit=True) as su:  # superuser DSN for the fixture database
        value = su.execute(statement).fetchone()
    time.sleep(1.0)  # let the backend leave pg_stat_activity
    return value


def lsn(cluster):
    return cluster.admin.execute("SELECT pg_current_wal_insert_lsn()::text").fetchone()[0]


def prime(cluster):
    cluster.admin.execute("CHECKPOINT")
    su_exec(cluster, "SELECT nextval('public.receipt_seq')")  # first call after a checkpoint is WAL-logged


def seq(cluster):
    return su_exec(cluster, "SELECT last_value, log_cnt FROM public.receipt_seq")


def test_ce7a_nextval_wal(cluster):
    prime(cluster)
    a = lsn(cluster)
    v = su_exec(cluster, "SELECT nextval('public.receipt_seq')")
    b = lsn(cluster)
    report("ce7a_nextval_inside_prelogged_range", f"lsnBefore={a} lsnAfter={b} walChanged={a != b} value={v[0]}")


def test_ce7b_nextval_between_begin_and_seal(cluster, tmp_path):
    prime(cluster)
    f = tmp_path / "b.dump"
    f.write_bytes(b"bytes")
    with f.open("rb") as s:
        before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
        su_exec(cluster, "SELECT nextval('public.receipt_seq')")
        report("ce7b_nextval_between_begin_and_seal",
               outcome(lambda: guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, s) and "sealed"))


@pytest.mark.parametrize("statement,label", [
    ("SELECT nextval('public.receipt_seq')", "nextval"),
    ("UPDATE public.approval SET payload='late' WHERE id=1 RETURNING id", "row_update"),
])
def test_ce7c_change_after_handoff_sample_before_fence(cluster, tmp_path, monkeypatch, statement, label):
    """Simulates the race: a superuser change after handoff's data read and before its final fence."""
    prime(cluster)
    # Let the background writer log its running-xacts record (every ~15 s after WAL) so the
    # interval under test is quiet; otherwise housekeeping WAL refuses before the race point.
    time.sleep(20)
    q0 = lsn(cluster)
    f = tmp_path / "b.dump"
    f.write_bytes(b"bytes")
    with f.open("rb") as s:
        sealed = checkpoint(cluster, s)
        start = seq(cluster)
        original = guard.sample
        armed = {"on": True}

        def late(*args, **kwargs):
            result = original(*args, **kwargs)
            if armed["on"]:
                armed["on"] = False
                su_exec(cluster, statement)
            return result

        monkeypatch.setattr(guard, "sample", late)
        entered = []
        r = outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s,
                                          lambda fd: entered.append(1) or "restore-entered"))
        end = seq(cluster)
    report(f"ce7c_{label}_after_sample_before_fence",
           f"{r} restoreEntered={bool(entered)} seqBefore={start[0]} seqAfter={end[0]} quietStart={q0} lsnEnd={lsn(cluster)}")
