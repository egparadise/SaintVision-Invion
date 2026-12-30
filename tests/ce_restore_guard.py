"""Claude review counterexamples for node_restore_guard (synthetic fixture only). Prints CE-RESULT lines."""
import time
from pathlib import Path
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pg_restore_guard import database, checkpoint, guard  # noqa: E402


def outcome(fn):
    try:
        fn()
        return "ACCEPTED"
    except guard.Refused as exc:
        return f"REFUSED:{exc.code}:{exc.counts}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR:{type(exc).__name__}"


def report(name, value):
    print(f"CE-RESULT {name} => {value}", flush=True)


@pytest.fixture
def cluster():
    with database() as fixture:
        yield fixture


def blob(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_ce1_old_backup_sealed_against_later_state(cluster, tmp_path):
    """seal() hashes whatever file it is given; nothing binds that file to the begin..seal window."""
    old = blob(tmp_path, "old.dump", b"backup taken before the change")
    with old.open("rb") as s:
        checkpoint(cluster, s)
    with cluster.writer() as w:
        w.execute("UPDATE lease SET payload='post-backup change' WHERE id=1")
    with old.open("rb") as s:
        sealed = checkpoint(cluster, s)  # fresh begin/seal over the OLD file
        reached = []
        r = outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s,
                                          lambda fd: reached.append(fd.read())))
    report("ce1_old_file_new_seal", f"{r} restoreEntered={bool(reached)}")


def test_ce2_superuser_after_final_check_single_slot(cluster, tmp_path):
    d, login = sql.Identifier(cluster.db), sql.Identifier(cluster.role)
    cluster.admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(d))
    cluster.admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(d, login))
    cluster.admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(d))
    cluster.gate(True)
    f = blob(tmp_path, "b.dump", b"bytes")
    with f.open("rb") as s:
        sealed = checkpoint(cluster, s)
        def custody(fd):
            with psycopg.connect(cluster.dsn, autocommit=True) as su:  # superuser DSN
                su.execute("UPDATE approval SET payload='written after final check' WHERE id=1")
            return "superuser-wrote"
        r = outcome(lambda: report("ce2_callback", guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s, custody)))
    report("ce2_single_slot_superuser_after_check", r)


def test_ce2b_superuser_with_allowconn_false(cluster, tmp_path):
    f = blob(tmp_path, "b.dump", b"bytes")
    with f.open("rb") as s:
        sealed = checkpoint(cluster, s)
        def custody(fd):
            try:
                with psycopg.connect(cluster.dsn, autocommit=True) as su:
                    su.execute("UPDATE approval SET payload='x' WHERE id=1")
                return "superuser-wrote"
            except psycopg.OperationalError:
                return "superuser-blocked"
        r = outcome(lambda: report("ce2b_callback", guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s, custody)))
    report("ce2b_allowconn_false_superuser", r)


def test_ce3_changes_between_begin_and_seal(cluster, tmp_path):
    f = blob(tmp_path, "b.dump", b"bytes")
    cases = {
        "other_database_write": ("admin", "CREATE TABLE IF NOT EXISTS ce_other(x int); INSERT INTO ce_other VALUES (1)"),
        "global_role_create": ("admin", "CREATE ROLE ce_role_" + str(int(time.time()*1000)) + " NOLOGIN"),
        "grant_on_table": ("writer", "GRANT SELECT ON public.audit TO PUBLIC"),
        "add_column": ("writer", "ALTER TABLE public.evidence ADD COLUMN extra int"),
        "create_index": ("writer", "CREATE INDEX ON public.registration(payload)"),
        "create_function": ("writer", "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'select 1'"),
        "large_object": ("writer", "SELECT lo_create(0)"),
        "new_schema_table": ("writer", "CREATE SCHEMA s2; CREATE TABLE s2.t(id int)"),
        "temp_table_by_writer": ("writer", "CREATE TEMP TABLE tt(id int); INSERT INTO tt VALUES (1)"),
        "analyze": ("writer", "ANALYZE"),
        "vacuum_clean": ("writer", "VACUUM"),
    }
    for name, (who, statement) in cases.items():
        with f.open("rb") as s:
            before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
            if who == "admin":
                cluster.admin.execute(statement)
            else:
                with cluster.writer() as w:
                    w.execute(statement)
            report("ce3_" + name, outcome(lambda: guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, s)))
        # reset between cases: drop leftovers that would break the inventory
        with cluster.writer() as w:
            w.execute("DROP SCHEMA IF EXISTS s2 CASCADE; DROP FUNCTION IF EXISTS public.f(); "
                      "ALTER TABLE public.evidence DROP COLUMN IF EXISTS extra; "
                      "SELECT lo_unlink(oid) FROM pg_largeobject_metadata")


def test_ce4_backup_rewritten_in_place_before_restore_reads(cluster, tmp_path):
    f = blob(tmp_path, "b.dump", b"AAAAAAAA")
    with f.open("rb") as s:
        sealed = checkpoint(cluster, s)
        def custody(fd):
            with open(f, "r+b") as other:
                other.write(b"BBBBBBBB")
            return fd.read()
        r = outcome(lambda: report("ce4_restore_read", guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s, custody)))
    report("ce4_in_place_rewrite_after_hash", r)


def test_ce5_idle_server_usability(cluster, tmp_path):
    """Idle after an explicit CHECKPOINT; then idle right after writes. checkpoint_timeout lowered to 30s."""
    cluster.admin.execute("ALTER SYSTEM SET checkpoint_timeout='30s'")
    cluster.admin.execute("ALTER SYSTEM SET autovacuum_naptime='1s'")
    cluster.admin.execute("SELECT pg_reload_conf()")
    try:
        f = blob(tmp_path, "b.dump", b"bytes")
        cluster.admin.execute("CHECKPOINT")
        time.sleep(35)
        with f.open("rb") as s:
            before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
            time.sleep(70)
            report("ce5_idle_70s_after_checkpoint", outcome(lambda: guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, s)))
        with cluster.writer() as w:
            w.execute("INSERT INTO public.work SELECT g,'shown','bulk' FROM generate_series(100,2100) g")
        with f.open("rb") as s:
            before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
            time.sleep(70)
            report("ce5_idle_70s_right_after_bulk_write", outcome(lambda: guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, s)))
    finally:
        cluster.admin.execute("ALTER SYSTEM RESET checkpoint_timeout")
        cluster.admin.execute("ALTER SYSTEM RESET autovacuum_naptime")
        cluster.admin.execute("SELECT pg_reload_conf()")


def test_ce6_phase_and_generation(cluster, tmp_path):
    f = blob(tmp_path, "b.dump", b"bytes")
    with f.open("rb") as s:
        before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
        report("ce6_before_used_as_sealed", outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, before, s, lambda fd: None)))
        sealed = guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, s)
        report("ce6_wrong_key", outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, b"k" * 32, sealed, s, lambda fd: None)))
        report("ce6_sealed_twice_reuse", outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s, lambda fd: None)))
        report("ce6_sealed_reuse_again", outcome(lambda: guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, s, lambda fd: None)))
