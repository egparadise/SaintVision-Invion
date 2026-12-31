"""Real PostgreSQL integration contract; TRANSITION_FIXTURE_DSN is mandatory."""
import copy
from contextlib import contextmanager
from pathlib import Path
import os
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_restore_guard as guard
from first_record_wal_diagnostics import summarize


class Cluster:
    def __init__(self, admin, dsn, db, reader, role):
        self.admin, self.dsn, self.db, self.reader, self.role = admin, dsn, db, reader, role
        self.inventory = {"public."+c: c for c in sorted(guard.CATEGORIES - {"other"})}
        self.inventory["public.receipt_seq"] = "audit"
        self.key = os.urandom(32)

    def gate(self, allow):
        self.admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS {}").format(
            sql.Identifier(self.db), sql.Literal(allow)))

    @contextmanager
    def writer(self):
        self.gate(True)
        try:
            with psycopg.connect(self.dsn, autocommit=True) as writer:
                yield writer
        finally:
            self.gate(False)


def drain(admin):
    """Wait for running autovacuum workers. Never cancel one."""
    deadline = time.monotonic() + 30
    while admin.execute("SELECT EXISTS (SELECT FROM pg_stat_activity "
                        "WHERE backend_type='autovacuum worker')").fetchone()[0]:
        assert time.monotonic() < deadline, "an autovacuum worker is still running in the disposable cluster"
        time.sleep(0.05)


def settle(admin, base, db):
    """Finish the maintenance that creating this fixture made due, in every connectable database.

    The guard compares the WAL position of the whole cluster. An automatic analyze that earlier
    fixtures made due, in postgres or template1 as well, would otherwise start between two samples.
    Autovacuum stays on, and the guard, its comparison and its refusals are unchanged.
    """
    assert admin.execute("SHOW autovacuum").fetchone() == ("on",)
    names = [name for name, in admin.execute("SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname")]
    # Touch nothing else. An outer fixture of a nested call is already closed to connections.
    assert set(names) == {"postgres", "template1", db}, "unexpected connectable database in the disposable cluster"
    # ANALYZE rewrites pg_statistic, so that table needs the second pass.
    for command in ("VACUUM (FREEZE, ANALYZE)", "VACUUM (FREEZE)"):
        drain(admin)
        for name in names:
            with psycopg.connect(base, dbname=name, autocommit=True) as session:
                session.execute(command)
                session.execute("SELECT pg_stat_force_next_flush()")
    drain(admin)


SNAPSHOT = {"seen": float("-inf")}


def insert_position(admin):
    return admin.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]


def follow_background_snapshot(admin):
    """Help a test start early in a quiet interval. This proves nothing about the interval itself.

    The background writer adds a RUNNING_XACTS record at most every 15 seconds, and only after other
    WAL. This waits for any WAL after its own record, normally that one, without identifying it.
    A record inside a guarded interval is still possible, and is still refused.
    """
    if time.monotonic() - SNAPSHOT["seen"] < 7:
        return
    # This record makes the next snapshot due. Its own end position leaves no gap before the wait.
    own = admin.execute("SELECT pg_logical_emit_message(false, 'fixture', '')").fetchone()[0]
    deadline = time.monotonic() + 60
    while admin.execute("SELECT pg_current_wal_insert_lsn() <= %s::pg_lsn", (own,)).fetchone()[0]:
        assert time.monotonic() < deadline, "no background snapshot in the disposable cluster"
        time.sleep(0.05)
    SNAPSHOT["seen"] = time.monotonic()


def maintenance_due(dsn, **database):
    """Relations of one database over PostgreSQL's own autovacuum thresholds."""
    with psycopg.connect(dsn, autocommit=True, **database) as session:
        return {name for name, in session.execute("""
            SELECT s.schemaname||'.'||s.relname
            FROM pg_stat_all_tables s JOIN pg_class c ON c.oid=s.relid,
                 LATERAL (SELECT greatest(c.reltuples,0) AS n) size
            WHERE (s.n_mod_since_analyze > current_setting('autovacuum_analyze_threshold')::float8
                     + current_setting('autovacuum_analyze_scale_factor')::float8*size.n
                   AND s.relid<>'pg_statistic'::regclass AND s.schemaname<>'pg_toast')
               OR s.n_dead_tup > current_setting('autovacuum_vacuum_threshold')::float8
                     + current_setting('autovacuum_vacuum_scale_factor')::float8*size.n
               OR s.n_ins_since_vacuum > current_setting('autovacuum_vacuum_insert_threshold')::float8
                     + current_setting('autovacuum_vacuum_insert_scale_factor')::float8*size.n
            """)}


@contextmanager
def database():
    base = os.environ["TRANSITION_FIXTURE_DSN"]
    db, role, password = ("fixture_"+uuid4().hex for _ in range(3))
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db)))
        try:
            admin.execute(sql.SQL("CREATE ROLE {} LOGIN BYPASSRLS PASSWORD {}").format(sql.Identifier(role),sql.Literal(password)))
            owner = make_conninfo(base, dbname=db)
            with psycopg.connect(owner, autocommit=True) as writer:
                for category in guard.CATEGORIES - {"other"}:
                    name = sql.Identifier("public", category)
                    writer.execute(sql.SQL("CREATE TABLE {} (id int PRIMARY KEY,tenant text,payload text)").format(name))
                    writer.execute(sql.SQL("INSERT INTO {} VALUES (1,'shown','synthetic'),(2,'hidden','private-fixture')").format(name))
                writer.execute("ALTER TABLE public.work ENABLE ROW LEVEL SECURITY")
                writer.execute("ALTER TABLE public.work FORCE ROW LEVEL SECURITY")
                writer.execute("CREATE POLICY restricted ON public.work FOR SELECT USING (tenant='shown')")
                writer.execute("CREATE SEQUENCE public.receipt_seq CACHE 1")
                ident = sql.Identifier(role)
                writer.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(ident))
                writer.execute(sql.SQL("GRANT SELECT ON SEQUENCE public.receipt_seq TO {}").format(ident))
                for fn in ("pg_control_system", "pg_control_checkpoint"):
                    writer.execute(sql.SQL("GRANT EXECUTE ON FUNCTION pg_catalog.{}() TO {}").format(sql.Identifier(fn),ident))
                # Only non-sensitive subscription metadata is needed for the write fence.
                writer.execute(sql.SQL("GRANT SELECT(subdbid,subenabled) ON pg_catalog.pg_subscription TO {}").format(ident))
            with psycopg.connect(make_conninfo(owner, user=role, password=password), autocommit=True) as reader:
                fixture = Cluster(admin, owner, db, reader, role)
                settle(admin, base, db)
                fixture.gate(False)
                follow_background_snapshot(admin)
                yield fixture
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db)))
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def report_window(first, last, action="seal"):
    try:
        summarize(os.environ["TRANSITION_FIXTURE_DSN"], action,
                  f"wal-window {first} {last}".encode("ascii"))
    except psycopg.Error:
        print("WAL classification unavailable", file=sys.stderr)


@pytest.fixture(autouse=True)
def report_unstable_scan(monkeypatch):
    original = guard._sample_tables

    def observe(conn, inventory, generation, key, check_fence):
        positions = []

        def fence(connection):
            result = check_fence(connection)
            positions.append(result[1])
            return result

        try:
            return original(conn, inventory, generation, key, fence)
        except guard.Refused as exc:
            if exc.code == "DURING_SCAN_CHANGE" and len(positions) == 2:
                report_window(*positions, action="scan")
            raise

    monkeypatch.setattr(guard, "_sample_tables", observe)


@pytest.fixture
def cluster():
    with database() as fixture:
        yield fixture


def checkpoint(cluster, backup):
    before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
    return guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, backup)


@pytest.fixture
def backup(tmp_path):
    path = tmp_path / "synthetic.dump"
    path.write_bytes(b"private synthetic backup bytes")
    with path.open("rb") as stream:
        yield stream


def verify(cluster, sealed, stream, callback=lambda fd: fd.read()):
    return guard.handoff(cluster.reader, cluster.inventory, 1, cluster.key, sealed, stream, callback)


def test_fixture_starts_without_automatic_maintenance_due(cluster):
    base = os.environ["TRANSITION_FIXTURE_DSN"]
    cluster.gate(True)
    try:
        for name in ("postgres", "template1", cluster.db):
            assert maintenance_due(base, dbname=name) == set()
        # The same query does report a relation once enough rows changed.
        # Autovacuum skips a locked table, so it cannot clear the counters before they are read.
        with (psycopg.connect(cluster.dsn) as blocker,
              psycopg.connect(cluster.dsn, autocommit=True) as writer):
            blocker.execute("LOCK TABLE work IN SHARE UPDATE EXCLUSIVE MODE")
            writer.execute("INSERT INTO work SELECT n,'shown','synthetic' FROM generate_series(10,2010) n")
            writer.execute("SELECT pg_stat_force_next_flush()")
            assert "public.work" in maintenance_due(base, dbname=cluster.db)
    finally:
        cluster.gate(False)


def test_fixture_starts_in_a_quiet_interval(cluster):
    position = insert_position(cluster.admin)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert insert_position(cluster.admin) == position
        time.sleep(0.1)


def test_exact_backup_and_no_new_connections_at_handoff(cluster, backup):
    evidence = checkpoint(cluster, backup)
    assert "private-fixture" not in str(evidence)
    def take_custody(stream):
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(cluster.dsn)
        return stream.read()
    assert verify(cluster, evidence, backup, take_custody) == b"private synthetic backup bytes"


@pytest.mark.parametrize("mutation,code,counts", [
    ("UPDATE work SET payload='new-private-fixture' WHERE tenant='hidden'", "DATA_CHANGED", {"work":{"changed":1}}),
    ("DELETE FROM lease WHERE id=1", "DATA_CHANGED", {"lease":{"deleted":1}}),
    ("INSERT INTO result VALUES(5,'hidden','new-private-fixture')", "DATA_CHANGED", {"result":{"added":1}}),
    ("INSERT INTO result VALUES(9,'shown','new-private-fixture'); DELETE FROM result WHERE id=9",
     "INTERVENING_WAL", {}),
    ("SELECT nextval('receipt_seq')", "DATA_CHANGED", {"audit":{"changed":1}}),
    ("CREATE TABLE information_schema.unanticipated (id int)", "RELATION_INVENTORY", {}),
    ("CREATE TABLE public.unanticipated (id int)", "RELATION_INVENTORY", {}),
    ("DROP TABLE public.certificate", "RELATION_INVENTORY", {}),
    ("ALTER SEQUENCE receipt_seq CACHE 5", "SEQUENCE_CACHE_UNOBSERVABLE", {}),
])
def test_changes_refuse_before_handoff(cluster, backup, mutation, code, counts):
    evidence = checkpoint(cluster, backup)
    with cluster.writer() as writer:
        writer.execute(mutation)
    with pytest.raises(guard.Refused) as exc:
        verify(cluster, evidence, backup, lambda fd: pytest.fail("restore entered"))
    assert (exc.value.code, exc.value.counts) == (code, counts)
    assert "private-fixture" not in str(exc.value)


def test_filtered_reader_cannot_miss_other_tenant(cluster):
    cluster.admin.execute(sql.SQL("ALTER ROLE {} NOBYPASSRLS").format(sql.Identifier(cluster.role)))
    assert cluster.reader.execute("SELECT count(*) FROM public.work").fetchone() == (1,)
    with pytest.raises(guard.Refused, match="INCOMPLETE_DATABASE_READ"):
        guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)


def test_open_fence_unfinished_transaction_and_missing_table(cluster, backup):
    evidence = checkpoint(cluster, backup)
    cluster.gate(True)
    with pytest.raises(guard.Refused, match="DATABASE_NOT_FENCED"):
        verify(cluster, evidence, backup)
    with psycopg.connect(cluster.dsn) as other:
        other.execute("UPDATE work SET payload='uncommitted' WHERE id=2")
        cluster.gate(False)
        with pytest.raises(guard.Refused, match="DATABASE_NOT_FENCED"):
            verify(cluster, evidence, backup)
        other.rollback()
    partial = dict(cluster.inventory)
    del partial["public.receipt_seq"]
    with pytest.raises(guard.Refused, match="RELATION_INVENTORY"):
        guard.begin(cluster.reader, partial, 1, cluster.key)


def test_checkpoint_backup_generation_and_database_binding(cluster, backup, tmp_path):
    evidence = checkpoint(cluster, backup)
    modified = copy.deepcopy(evidence)
    modified["body"]["state"]["wal"] = "0/0"
    with pytest.raises(guard.Refused, match="CHECKPOINT_AUTH"):
        verify(cluster, modified, backup)
    with pytest.raises(guard.Refused, match="GENERATION"):
        guard.handoff(cluster.reader, cluster.inventory, 2, cluster.key, evidence, backup, lambda fd: pytest.fail())
    another = tmp_path / "other.dump"
    another.write_bytes(b"different")
    with another.open("rb") as stream, pytest.raises(guard.Refused, match="BACKUP_MISMATCH"):
        verify(cluster, evidence, stream)



def test_other_database_refused(cluster, backup):
    evidence = checkpoint(cluster, backup)
    with database() as other:
        with pytest.raises(guard.Refused, match="DATABASE_IDENTITY"):
            guard.handoff(other.reader, other.inventory, 1, cluster.key, evidence, backup,
                          lambda fd: pytest.fail("restore entered"))


@contextmanager
def real_capture(cluster, tmp_path):
    # Same isolated DBA preparation as the field sequence. Leave autovacuum on.
    # Make the CONNECT fence persistent before measuring any WAL.
    dname, login = sql.Identifier(cluster.db), sql.Identifier(cluster.role)
    cluster.admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(dname))
    cluster.admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(dname, login))
    cluster.admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(dname))
    cluster.gate(True)
    with psycopg.connect(cluster.dsn, autocommit=True) as preparation:
        preparation.execute("VACUUM (FREEZE)")
        preparation.execute("CHECKPOINT")
    credentials = conninfo_to_dict(cluster.reader.info.dsn)
    # libpq deliberately omits the password from connection.info.dsn.
    credentials["password"] = cluster.reader.info.password
    env = {**os.environ, **{"PG"+k.upper():v for k,v in credentials.items()
                            if k in {"host","port","user","password","dbname"} and k != "dbname"},
           "PGDATABASE":cluster.db}
    dsn = make_conninfo(**credentials)
    cluster.reader.close()
    for attempt in range(1, 4):
        start = time.monotonic()
        dump = tmp_path / f"control-db-{attempt}.dump"
        with psycopg.connect(dsn, autocommit=True) as reader:
            before = guard.begin(reader, cluster.inventory, 1, cluster.key)
        subprocess.run(["pg_dump","--no-password","--format=custom","--file",str(dump)],
                       env=env, check=True, timeout=45, capture_output=True)
        with psycopg.connect(dsn, autocommit=True) as reader, dump.open("rb") as stream:
            # Observe the exact compared positions, never a later sample. Keep
            # every refused dump. Only a completed equal-data comparison qualifies.
            with patch.object(guard, "compare", wraps=guard.compare) as comparison:
                try:
                    sealed = guard.seal(reader, cluster.inventory, 1, cluster.key, before, stream)
                except guard.Refused as exc:
                    if exc.code != "INTERVENING_WAL" or comparison.call_count != 1:
                        raise
                    prior, current = comparison.call_args.args
                    line = (f"restore seal attempt={attempt} refused=INTERVENING_WAL "
                            f"seconds={time.monotonic()-start:.2f}")
                    print(line, flush=True)
                    if path := os.getenv("TRANSITION_ADMISSION_LOG"):
                        with open(path, "a", encoding="ascii") as log:
                            print(line, file=log)
                    report_window(prior["wal"], current["wal"])
                    if attempt == 3:
                        raise
                    continue
            line = f"restore seal attempt={attempt} accepted discarded={attempt - 1}"
            print(line, flush=True)
            if path := os.getenv("TRANSITION_ADMISSION_LOG"):
                with open(path, "a", encoding="ascii") as log:
                    print(line, file=log)
            yield reader, stream, sealed, dsn
            return


def test_real_pg_dump_in_single_slot_and_checkpoint_refusal(cluster, tmp_path):
    with real_capture(cluster, tmp_path) as (reader, stream, sealed, dsn):
        def custody(fd):
            with pytest.raises(psycopg.OperationalError):
                psycopg.connect(dsn)
            return fd.read(5)
        assert guard.handoff(reader, cluster.inventory, 1, cluster.key, sealed, stream, custody) == b"PGDMP"
        # No fence toggles or catalog writes here. A committed insert/delete
        # returns identical final rows but still advances WAL.
        with psycopg.connect(cluster.dsn, autocommit=True) as supervisor:
            supervisor.execute("INSERT INTO result VALUES(17,'shown','synthetic'); DELETE FROM result WHERE id=17")
        with pytest.raises(guard.Refused, match="INTERVENING_WAL"):
            guard.handoff(reader, cluster.inventory, 1, cluster.key, sealed, stream, lambda fd: pytest.fail())
        # Start a fresh control solely to isolate CHECKPOINT from the ABA.
        before_checkpoint = guard.begin(reader, cluster.inventory, 1, cluster.key)
        checkpoint_seal = guard.seal(reader, cluster.inventory, 1, cluster.key, before_checkpoint, stream)
        cluster.admin.execute("CHECKPOINT")
        with pytest.raises(guard.Refused, match="INTERVENING_WAL"):
            guard.handoff(reader, cluster.inventory, 1, cluster.key, checkpoint_seal, stream, lambda fd: pytest.fail())


@pytest.mark.parametrize("change,reason,attempts", [
    ("CHECKPOINT", "INTERVENING_WAL", 3),
    ("UPDATE public.work SET payload='changed'", "DATA_CHANGED", 1),
])
def test_real_capture_stops_before_custody(cluster, tmp_path, monkeypatch, change, reason, attempts):
    dump = subprocess.run

    def after_dump(*args, **kwargs):
        result = dump(*args, **kwargs)
        with psycopg.connect(cluster.dsn, autocommit=True) as writer:
            writer.execute(change)
        return result

    monkeypatch.setattr(subprocess, "run", after_dump)
    with pytest.raises(guard.Refused, match=reason):
        with real_capture(cluster, tmp_path):
            pytest.fail("refused backup reached custody")
    dumps = list(tmp_path.glob("control-db-*.dump"))
    assert len(dumps) == attempts
    assert all(path.read_bytes().startswith(b"PGDMP") for path in dumps)


def test_scan_change_never_recaptures(cluster, tmp_path, monkeypatch):
    rows = guard.rows
    changed = False

    def during_scan(*args):
        nonlocal changed
        if not changed:
            changed = True
            cluster.admin.execute("CHECKPOINT")
        return rows(*args)

    monkeypatch.setattr(guard, "rows", during_scan)
    with pytest.raises(guard.Refused, match="DURING_SCAN_CHANGE"):
        with real_capture(cluster, tmp_path):
            pytest.fail("unstable scan reached custody")
    assert changed and not list(tmp_path.glob("control-db-*.dump"))


def test_observed_autovacuum_without_new_application_writes_refuses(cluster, backup):
    # Queue real vacuum work in an auxiliary fixture relation before sealing.
    # Release a read-only lock (no assigned XID) after sealing; only poll statistics.
    name = "vacuum_" + uuid4().hex
    relation = sql.Identifier(name)
    admin = cluster.admin
    assert admin.execute("SHOW autovacuum").fetchone() == ("on",)
    admin.execute(sql.SQL("CREATE TABLE {} (n int) WITH (autovacuum_vacuum_threshold=0, "
                          "autovacuum_vacuum_scale_factor=0)").format(relation))
    try:
        with psycopg.connect(os.environ["TRANSITION_FIXTURE_DSN"]) as blocker:
            blocker.execute(sql.SQL("LOCK TABLE {} IN SHARE UPDATE EXCLUSIVE MODE").format(relation))
            admin.execute(sql.SQL("INSERT INTO {} SELECT generate_series(1,10000)").format(relation))
            admin.execute(sql.SQL("DELETE FROM {}").format(relation))
            assert blocker.execute("SELECT pg_current_xact_id_if_assigned()").fetchone() == (None,)
            admin.execute("SELECT pg_stat_force_next_flush()")
            query = "SELECT autovacuum_count FROM pg_stat_user_tables WHERE relname=%s"
            initial = admin.execute(query, (name,)).fetchone()[0]
            evidence = checkpoint(cluster, backup)
            blocker.rollback()
        deadline = time.monotonic() + 190
        while admin.execute(query, (name,)).fetchone()[0] <= initial:
            assert time.monotonic() < deadline, "no autovacuum observed on the disposable table"
            time.sleep(1)
        # The count rises before the worker leaves. A worker still connected to the fixture is
        # refused as an open fence, which is right but is not the refusal observed here.
        drain(admin)
        with pytest.raises(guard.Refused, match="INTERVENING_WAL"):
            verify(cluster, evidence, backup, lambda fd: pytest.fail("restore entered"))
    finally:
        admin.execute(sql.SQL("DROP TABLE {}").format(relation))

@pytest.mark.parametrize("changed", ["oid", "digest"])
def test_final_sequence_read_matches_sealed_identity_and_state(cluster, changed):
    state = guard.sample(cluster.reader, cluster.inventory, 1, cluster.key)
    guard.recheck_sequences(cluster.reader, state, cluster.key)
    entry = state["tables"]["public.receipt_seq"]
    if changed == "oid":
        entry[1] += 1
        reason = "SEQUENCE_IDENTITY"
    else:
        entry[3]["sequence"][0] = "0" * 64
        reason = "SEQUENCE_CHANGED"
    with pytest.raises(guard.Refused, match=reason):
        guard.recheck_sequences(cluster.reader, state, cluster.key)

def test_final_sequence_sample_compares_the_sealed_values(cluster):
    original = guard.sample(cluster.reader, cluster.inventory, 1, cluster.key)
    guard.recheck_sequences(cluster.reader, original, cluster.key, "HANDOFF_CHANGED")
    with cluster.writer() as writer:
        writer.execute("SELECT nextval('public.receipt_seq')")
    with pytest.raises(guard.Refused, match="HANDOFF_CHANGED"):
        guard.recheck_sequences(cluster.reader, original, cluster.key, "HANDOFF_CHANGED")


def test_seal_rejects_changes_since_begin(cluster, backup):
    before = guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
    with cluster.writer() as writer:
        writer.execute("UPDATE work SET payload='replacement' WHERE id=1")
    with pytest.raises(guard.Refused) as exc:
        guard.seal(cluster.reader, cluster.inventory, 1, cluster.key, before, backup)
    assert (exc.value.code, exc.value.counts) == ("DATA_CHANGED", {"work": {"changed": 1}})


@pytest.mark.parametrize("public_connect,limit", [(True, 1), (False, 2)])
def test_single_slot_requires_both_acl_and_connection_limit(cluster, public_connect, limit):
    db = sql.Identifier(cluster.db)
    cluster.admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(db))
    grantee = sql.SQL("PUBLIC") if public_connect else sql.Identifier(cluster.role)
    cluster.admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db, grantee))
    cluster.admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT {}").format(db, sql.Literal(limit)))
    cluster.gate(True)
    with pytest.raises(guard.Refused, match="DATABASE_NOT_FENCED"):
        guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)


@pytest.mark.parametrize("observation", ["sequence", "identity", "wal", "last_fence"])
def test_handoff_requires_consistent_final_observations(cluster, backup, monkeypatch, observation):
    sealed = checkpoint(cluster, backup)
    sample = guard.sample
    fence = guard.fence
    sequence_value = guard.sequence_value
    final_phase = False
    final_reads = 0

    def sampled(*args):
        nonlocal final_phase
        result = sample(*args)
        final_phase = True
        return result

    def observed_fence(conn):
        nonlocal final_reads
        identity, wal, slot = fence(conn)
        if final_phase:
            final_reads += 1
            if observation == "identity":
                identity = [*identity, "different instance"]
            elif observation == "wal":
                wal = "different WAL position"
            elif observation == "last_fence" and final_reads == 2:
                slot = not slot
        return identity, wal, slot

    def observed_sequence(*args):
        value = sequence_value(*args)
        if final_phase and observation == "sequence":
            return {"sequence": ["different observed value", 1]}
        return value

    monkeypatch.setattr(guard, "sample", sampled)
    monkeypatch.setattr(guard, "fence", observed_fence)
    monkeypatch.setattr(guard, "sequence_value", observed_sequence)
    with pytest.raises(guard.Refused, match="HANDOFF_CHANGED"):
        verify(cluster, sealed, backup, lambda _: pytest.fail("unexpected restore handoff"))

def test_first_committed_transition_closes_restore(cluster):
    with cluster.writer() as writer:
        writer.execute("CREATE SCHEMA sv_transition")
        writer.execute("CREATE TABLE sv_transition.first_records(operation uuid PRIMARY KEY)")
        writer.execute("INSERT INTO sv_transition.first_records VALUES (%s)", (uuid4(),))
        writer.execute(sql.SQL("GRANT USAGE ON SCHEMA sv_transition TO {}").format(sql.Identifier(cluster.role)))
        writer.execute(sql.SQL("GRANT SELECT ON sv_transition.first_records TO {}").format(sql.Identifier(cluster.role)))
    with pytest.raises(guard.Refused, match="FULL_RESTORE_CLOSED"):
        guard.begin(cluster.reader, cluster.inventory, 1, cluster.key)
