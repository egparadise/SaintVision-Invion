"""Disposable PostgreSQL controls for the prospective failure-episode denominator."""

import datetime as dt
import hashlib
import json
import re
import uuid
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from saintvision.db.session import tenant_scope
from saintvision.ids import is_id, ulid_timestamp_ms
from test_outbox_settlement_real_pg import _enqueue

pytestmark = pytest.mark.postgres
MICRO = dt.timedelta(microseconds=1)


@pytest.fixture
def access(owner_engine, two_tenants):
    tenant = two_tenants[0]
    roles = []
    try:
        for purpose in ("command", "reader"):
            login = "o6_test_" + uuid.uuid4().hex
            password = uuid.uuid4().hex
            with owner_engine.begin() as c:
                c.exec_driver_sql(f"CREATE ROLE {login} LOGIN PASSWORD '{password}'")
                c.exec_driver_sql(f"GRANT inv_o6_{purpose} TO {login}")
                c.execute(
                    text("INSERT INTO o6.login_binding VALUES (CAST(:n AS regrole),:n,:t,:p)"),
                    {"n": login, "t": tenant, "p": purpose},
                )
            roles.append(
                (login, create_engine(owner_engine.url.set(username=login, password=password)))
            )
        yield roles[0][1], roles[1][1]
    finally:
        for login, engine in reversed(roles):
            engine.dispose()
            with owner_engine.begin() as c:
                c.execute(text("DELETE FROM o6.login_binding WHERE login_name=:n"), {"n": login})
                c.exec_driver_sql(f"DROP ROLE {login}")


def scalar(engine, sql, **params):
    with engine.begin() as c:
        return c.execute(text(sql), params).scalar()


def clock(engine):
    return scalar(engine, "SELECT clock_timestamp()")


def park(engine, tenant, row):
    return scalar(
        engine,
        "UPDATE public.outbox_events SET status='failed' WHERE tenant_id=:t AND outbox_id=:r RETURNING failure_episode",
        t=tenant,
        r=row,
    )


DISPOSE = "SELECT o6.dispose(:t,:r,:e,:k,:d,:reason)"


def request(tenant, row, episode, decision):
    return dict(t=tenant, r=row, e=episode, k=uuid.uuid4(), d=decision, reason="fixture decision")


def summary(reader, tenant, lo, hi, inclusive=True):
    return scalar(
        reader,
        "SELECT o6.window_summary(:t,:lo,:hi,:inclusive)",
        t=tenant,
        lo=lo,
        hi=hi,
        inclusive=inclusive,
    )


def test_installed_o6_function_contract(migrated, owner_engine, record_testsuite_property):
    # Include invoker helpers called within a definer context.
    execute_roles = {
        "assign_episode": [],
        "capture": [],
        "current_episode": ["inv_o6_command"],
        "dispose": ["inv_o6_command"],
        "new_ulid": ["inv_o6_guard"],
        "require_binding": ["inv_o6_guard"],
        "window_summary": ["inv_o6_reader"],
    }
    definers = {"capture", "current_episode", "dispose", "window_summary"}
    with owner_engine.connect() as conn:
        rows = conn.exec_driver_sql("""
            SELECT p.proname, p.proconfig, p.prosecdef,
                   pg_catalog.pg_get_userbyid(p.proowner) AS owner,
                   pg_catalog.pg_get_functiondef(p.oid) AS definition,
                   ARRAY(SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC'
                                     ELSE pg_catalog.pg_get_userbyid(a.grantee) END
                         FROM pg_catalog.aclexplode(p.proacl) a
                         WHERE a.grantee<>p.proowner AND a.privilege_type='EXECUTE'
                         ORDER BY 1) AS grants
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='o6'
        """).mappings().all()
    assert {r["proname"] for r in rows} == set(execute_roles)
    for row in rows:
        name = row["proname"]
        config = {"search_path=pg_catalog, pg_temp"}
        if name in {"dispose", "current_episode", "window_summary"}:
            config.add("lock_timeout=5s")
        if name == "window_summary":
            config.update({"TimeZone=UTC", "DateStyle=ISO, YMD"})
        assert set(row["proconfig"]) == config
        assert row["prosecdef"] == (name in definers)
        if name in definers:
            assert row["owner"] == "inv_o6_guard"
        assert row["grants"] == execute_roles[name]
        assert not re.search(
            r"(?<!pg_catalog\.)\b(pg_roles|pg_trigger|pg_inherits|pg_class)\b", row["definition"]
        )
        record_testsuite_property(
            "o6." + name,
            json.dumps(
                {
                    "sha256": hashlib.sha256(row["definition"].encode("utf-8")).hexdigest(),
                    "configuration": sorted(config),
                    "owner": row["owner"],
                    "execute": row["grants"],
                },
                sort_keys=True,
            ),
        )


def _ten_episode_fixture(command, t, app_sessionmaker, owner_engine):
    # Reproduce the reviewed A--G2 fixture against database-assigned entry times.
    rows = {
        name: _enqueue(app_sessionmaker, t)
        for name in ("A", "B", "C", "D", "E", "F1", "F2", "G1", "G2")
    }
    backlog = park(owner_engine, t, rows["G2"])
    lo = clock(owner_engine)
    episodes = {name: park(owner_engine, t, row) for name, row in rows.items() if name != "G2"}
    for name, decision in (("B", "discard"), ("C", "requeue"), ("D", "requeue"), ("E", "requeue")):
        args = request(t, rows[name], episodes[name], decision)
        audit = scalar(command, DISPOSE, **args)
        assert is_id(audit, "audit_event")
        assert ulid_timestamp_ms(audit) >= int(lo.timestamp() * 1000)
        if name in ("B", "C"):
            assert scalar(command, DISPOSE, **args) == audit
            with pytest.raises(DBAPIError):
                scalar(command, DISPOSE, **{**args, "reason": "different"})
    scalar(
        owner_engine,
        "UPDATE public.outbox_events SET status='published' WHERE outbox_id=:r RETURNING event_id",
        r=rows["D"],
    )
    second = park(owner_engine, t, rows["E"])
    scalar(command, DISPOSE, **request(t, rows["E"], second, "requeue"))
    third = park(owner_engine, t, rows["E"])
    assert len({episodes["E"], second, third}) == 3
    scalar(command, DISPOSE, **request(t, rows["G2"], backlog, "requeue"))
    scalar(
        owner_engine,
        "UPDATE public.outbox_events SET status='pending' WHERE outbox_id=:r RETURNING event_id",
        r=rows["F1"],
    )
    scalar(
        owner_engine,
        "DELETE FROM public.outbox_events WHERE outbox_id=:r RETURNING event_id",
        r=rows["F2"],
    )
    return lo, clock(owner_engine), rows, episodes


def test_ten_episode_denominator(access, two_tenants, app_sessionmaker, owner_engine):
    command, reader = access
    t, other = two_tenants
    lo, hi, rows, episodes = _ten_episode_fixture(command, t, app_sessionmaker, owner_engine)
    measured = summary(reader, t, lo, hi)
    assert measured["coverage_complete"]
    assert (
        measured["episodes"],
        measured["credited"],
        measured["unresolved"],
        measured["raw_exits"],
    ) == (10, 5, 3, 2)
    assert measured["raw_exits_by_exit_time"] == dict(
        updates=1, deletions=1, carryover=0, after_discard=0
    )
    assert measured["opening_backlog"] == measured["carryover_closed"] == 1
    with pytest.raises(DBAPIError):
        summary(reader, other, lo, hi)
    scalar(command, DISPOSE, **request(t, rows["A"], episodes["A"], "discard"))
    assert summary(reader, t, lo, hi)["later_decisions"] == 1
    assert summary(reader, t, lo, hi)["credited"] == 5
    scalar(
        owner_engine,
        "DELETE FROM public.outbox_events WHERE outbox_id=:r RETURNING event_id",
        r=rows["B"],
    )
    assert summary(reader, t, lo, clock(owner_engine))["post_discard_exits"] == 1


def test_raw_exits_by_exit_time(access, two_tenants, app_sessionmaker, owner_engine):
    command, reader = access
    tenant, other = two_tenants
    parked, deleted, updated, discarded, requeued = [
        _enqueue(app_sessionmaker, tenant) for _ in range(5)
    ]
    for row in (parked, deleted, updated, discarded, requeued):
        episode = park(owner_engine, tenant, row)
        if row == discarded:
            scalar(command, DISPOSE, **request(tenant, row, episode, "discard"))
    foreign = _enqueue(app_sessionmaker, other)
    park(owner_engine, other, foreign)
    lo = clock(owner_engine)
    zero = dict(updates=0, deletions=0, carryover=0, after_discard=0)
    delete = "DELETE FROM public.outbox_events WHERE outbox_id=:r RETURNING outbox_id"
    with owner_engine.connect() as c:
        c.execute(text(delete), {"r": deleted})
        c.rollback()

    def counts(start, end, inclusive=True):
        return summary(reader, tenant, start, end, inclusive)["raw_exits_by_exit_time"]

    assert counts(lo, clock(owner_engine)) == zero
    scalar(owner_engine, delete, r=foreign)
    assert counts(lo, clock(owner_engine)) == zero
    scalar(owner_engine, delete, r=deleted)
    stamp = scalar(
        owner_engine,
        "SELECT observed_at FROM o6.journal WHERE outbox_id=:r AND kind='delete'",
        r=deleted,
    )
    one = dict(updates=0, deletions=1, carryover=1, after_discard=0)
    assert counts(lo, stamp - MICRO) == zero
    assert counts(lo, stamp) == counts(stamp, stamp) == one
    assert counts(stamp, stamp + MICRO, False) == counts(stamp + MICRO, stamp + MICRO) == zero
    assert counts(stamp - MICRO, stamp + MICRO, False) == one
    scalar(
        owner_engine,
        "UPDATE public.outbox_events SET status='pending' WHERE outbox_id=:r RETURNING outbox_id",
        r=updated,
    )
    scalar(owner_engine, delete, r=discarded)
    args = request(tenant, requeued, episode, "requeue")
    audit = scalar(command, DISPOSE, **args)
    assert scalar(command, DISPOSE, **args) == audit
    end = clock(owner_engine)
    result = summary(reader, tenant, lo, end)
    assert result["raw_exits_by_exit_time"] == dict(
        updates=1, deletions=2, carryover=3, after_discard=1
    )
    assert result["episodes"] == result["credited"] == result["raw_exits"] == 0
    assert result["carryover_closed"] == 1
    # Only the untouched failed row remains in the next window's opening backlog.
    assert summary(reader, tenant, end, clock(owner_engine))["opening_backlog"] == 1
    with pytest.raises(DBAPIError) as denied:
        summary(reader, other, lo, end)
    assert denied.value.orig.sqlstate == "42501"


def test_rollback_locks_edges_and_privileges(
    access, two_tenants, app_sessionmaker, app_engine, owner_engine
):
    command, reader = access
    t, other = two_tenants
    row = _enqueue(app_sessionmaker, t)
    with owner_engine.connect() as c:
        c.execute(
            text("UPDATE public.outbox_events SET status='failed' WHERE outbox_id=:r"), {"r": row}
        )
        c.rollback()
    assert scalar(owner_engine, "SELECT count(*) FROM o6.journal WHERE outbox_id=:r", r=row) == 0
    ep = park(owner_engine, t, row)
    assert scalar(command, "SELECT o6.current_episode(:t,:r)", t=t, r=row) == ep
    with pytest.raises(DBAPIError):
        scalar(command, "SELECT o6.current_episode(:t,:r)", t=other, r=row)
    ts = scalar(owner_engine, "SELECT observed_at FROM o6.journal WHERE episode=:e", e=ep)
    for lo, hi, inclusive, want in [
        (ts - MICRO, ts - MICRO, True, 0),
        (ts, ts, True, 1),
        (ts, ts + MICRO, False, 0),
        (ts + MICRO, ts + 2 * MICRO, True, 0),
    ]:
        assert summary(reader, t, lo, hi, inclusive)["episodes"] == want
    args = request(t, row, ep, "requeue")
    with command.connect() as c:
        c.execute(text(DISPOSE), args)
        c.rollback()
    assert scalar(command, "SELECT o6.current_episode(:t,:r)", t=t, r=row) == ep
    assert (
        scalar(owner_engine, "SELECT count(*) FROM public.audit_events WHERE target_id=:r", r=row)
        == 0
    )
    with pytest.raises(DBAPIError):
        scalar(command, DISPOSE, **{**args, "t": other})
    for engine, query in (
        (command, "SELECT o6.current_episode(:other,:row)"),
        (reader, "SELECT o6.window_summary(:other, now(), now())"),
    ):
        with pytest.raises(DBAPIError) as denied, engine.begin() as c:
            c.execute(
                text("SELECT set_config('inv.tenant_id',:tenant,true)"), {"tenant": str(other)}
            )
            c.execute(text(query), {"other": other, "row": row})
        assert denied.value.orig.sqlstate == "42501"
    journal_oid = scalar(owner_engine, "SELECT 'o6.journal'::regclass::oid")
    for engine in (command, reader, app_engine):
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not scalar(
                engine,
                "SELECT has_table_privilege(CAST(:oid AS oid),:p)",
                oid=journal_oid,
                p=privilege,
            )
    for engine in (command, reader):
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not scalar(
                engine, "SELECT has_table_privilege('public.outbox_events',:p)", p=privilege
            )
        with pytest.raises(DBAPIError):
            scalar(engine, "SELECT detail FROM public.audit_events")
    with pytest.raises(DBAPIError):
        scalar(reader, DISPOSE, **args)
    with pytest.raises(DBAPIError):
        scalar(app_engine, DISPOSE, **args)
    with app_sessionmaker() as session, session.begin(), tenant_scope(session, t):
        session.execute(
            text("UPDATE public.outbox_events SET status='pending' WHERE outbox_id=:r"), {"r": row}
        )
    assert summary(reader, t, ts, clock(owner_engine))["raw_exits"] == 1
    with pytest.raises(DBAPIError):
        scalar(command, DISPOSE, **args)
    ep = park(owner_engine, t, row)
    args = request(t, row, ep, "requeue")
    gate = Event()

    def refail():
        gate.set()
        return park(owner_engine, t, row)

    with ThreadPoolExecutor(1) as pool:
        with command.begin() as c:
            audit = c.execute(text(DISPOSE), args).scalar_one()
            future = pool.submit(refail)
            assert gate.wait(3)
        assert future.result(timeout=10) != ep
    assert scalar(command, DISPOSE, **args) == audit
    with pytest.raises(DBAPIError):
        scalar(command, DISPOSE, **request(t, row, ep, "discard"))


def test_legacy_oidc_disposition_audit_is_not_credit(
    access, two_tenants, app_sessionmaker, app_engine, owner_engine, tmp_path, monkeypatch
):
    from jwt_support import jwt_fixture
    from test_outbox_disposition_real_pg import (
        _configure_oidc_env,
        _seed_user,
        _seed_failed_outbox_row,
        NOW,
    )
    from tools import dispose_outbox_events as cli

    t, _ = two_tenants
    _, reader = access
    lo = clock(owner_engine)
    row, _ = _seed_failed_outbox_row(app_sessionmaker, t)
    identity = jwt_fixture(tmp_path, str(t))
    _seed_user(
        owner_engine,
        tenant_id=t,
        external_subject=identity.subject("admin"),
        grant_resources_manage=True,
    )
    _configure_oidc_env(
        monkeypatch,
        identity,
        token=identity.token("admin"),
        app_dsn=app_engine.url.render_as_string(hide_password=False),
    )
    assert (
        cli.main(
            [
                "--outbox-id",
                row,
                "--disposition",
                "requeue",
                "--idempotency-key",
                "legacy-fixture",
                "--now",
                NOW.isoformat(),
            ]
        )
        == 0
    )
    assert (
        scalar(
            owner_engine,
            "SELECT count(*) FROM public.audit_events WHERE target_id=:r AND action='outbox.disposition.requeue'",
            r=row,
        )
        == 1
    )
    result = summary(reader, t, lo, clock(owner_engine))
    assert (result["credited"], result["raw_exits"], result["episodes"]) == (0, 1, 1)


def test_snapshot_waits_for_late_commit_and_handles_missing_audit(
    access, two_tenants, app_sessionmaker, owner_engine
):
    cmd, reader = access
    t, _ = two_tenants
    row = _enqueue(app_sessionmaker, t)
    lo = clock(owner_engine)
    reader_pid = Queue()

    def read(hi):
        with reader.begin() as c:
            reader_pid.put(c.exec_driver_sql("SELECT pg_backend_pid()").scalar_one())
            return c.execute(
                text("SELECT o6.window_summary(:t,:lo,:hi)"), {"t": t, "lo": lo, "hi": hi}
            ).scalar_one()

    with ThreadPoolExecutor(1) as pool:
        with owner_engine.begin() as c:
            ep = c.execute(
                text(
                    "UPDATE public.outbox_events SET status='failed' WHERE outbox_id=:r RETURNING failure_episode"
                ),
                {"r": row},
            ).scalar_one()
            hi = clock(owner_engine)
            future = pool.submit(read, hi)
            pid = reader_pid.get(timeout=3)
            deadline = time.monotonic() + 3
            while not c.execute(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
            ).scalar_one():
                assert time.monotonic() < deadline, "reader never waited on the uncommitted entry"
                time.sleep(0.01)
        before = future.result(timeout=10)
    assert before["episodes"] == before["unresolved"] == 1
    audit = scalar(cmd, DISPOSE, **request(t, row, ep, "discard"))
    hi = clock(owner_engine)
    decision_time = scalar(
        owner_engine, "SELECT observed_at FROM o6.journal WHERE audit_id=:a", a=audit
    )
    assert summary(reader, t, lo, decision_time - MICRO)["credited"] == 0
    assert summary(reader, t, lo, decision_time)["credited"] == 1
    assert summary(reader, t, lo, hi)["credited"] == 1
    scalar(
        owner_engine,
        "DELETE FROM public.audit_events WHERE event_id=:a RETURNING event_id",
        a=audit,
    )
    damaged = summary(reader, t, lo, hi)
    assert (
        damaged["missing_audits"] == 1
        and not damaged["coverage_complete"]
        and damaged["credited"] == 0
    )
    assert not summary(reader, t, lo - dt.timedelta(days=1), hi)["coverage_complete"]


def test_cutover_baselines_preexisting_failed_without_backdating(
    test_admin_dsn, owner_engine, monkeypatch
):
    from alembic import command
    from alembic.config import Config
    import psycopg
    from psycopg import sql
    from saintvision.ids import new_id

    name = "o6_cutover_" + uuid.uuid4().hex
    config = Config("alembic.ini")
    old_db = create_engine(owner_engine.url.set(database=name))
    dsn = old_db.url.render_as_string(hide_password=False)
    monkeypatch.setenv("INV_DATABASE_URL", dsn)
    monkeypatch.setenv("INV_MIGRATION_DSN", dsn)
    with psycopg.connect(test_admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            command.upgrade(config, "0070_outbox_operator_tenant")
            t = uuid.uuid4()
            with old_db.begin() as c:
                c.execute(
                    text(
                        "INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (:t,'cutover','cutover',now())"
                    ),
                    {"t": t},
                )
                c.execute(
                    text(
                        """INSERT INTO public.outbox_events(outbox_id,tenant_id,event_id,event_type,aggregate_type,aggregate_id,payload,status,publish_attempts,created_at)
                                 VALUES (:r,:t,:e,'inv.run.failed','run',:id,'{}','failed',10,now()-interval '30 days')"""
                    ),
                    {"r": new_id("outbox"), "t": t, "e": new_id("outbox"), "id": new_id("run")},
                )
            command.upgrade(config, "0071_outbox_failure_journal")
            assert scalar(old_db, "SELECT count(*) FROM o6.journal WHERE kind='baseline'") == 1
            assert scalar(old_db, "SELECT count(*) FROM o6.journal WHERE kind='failed'") == 0
            assert scalar(
                old_db, "SELECT observed_at >= started_at FROM o6.journal CROSS JOIN o6.coverage"
            )
            command.downgrade(config, "0070_outbox_operator_tenant")
            archive = scalar(
                old_db, "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'o6_archive_%'"
            )
            assert uuid.UUID(hex=archive.removeprefix("o6_archive_"))
            assert (
                scalar(old_db, f"SELECT count(*) FROM {archive}.journal WHERE kind='baseline'") == 1
            )
            assert not scalar(
                old_db,
                "SELECT has_schema_privilege('inv_o6_reader', :archive, 'USAGE')",
                archive=archive,
            )
            command.upgrade(config, "0071_outbox_failure_journal")
            assert scalar(old_db, "SELECT count(*) FROM o6.journal WHERE kind='baseline'") == 1
        finally:
            old_db.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.mark.parametrize("creation_zone,offset", [("UTC", 0), ("Asia/Seoul", 9)])
def test_summary_uses_attached_audit_partition_instants(
    access, owner_engine, two_tenants, creation_zone, offset
):
    from saintvision.db.partitions import ensure_partitions

    _, reader = access
    tenant = two_tenants[0]
    local = dt.timezone(dt.timedelta(hours=offset))
    lower = dt.datetime(2011, 11, 1, tzinfo=local)
    upper = dt.datetime(2011, 12, 1, tzinfo=local)
    with owner_engine.connect() as conn:
        # Keep all historical partitions, synthetic watermark and session changes
        # inside one rolled-back transaction. Use the fixture's bound reader.
        conn.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": creation_zone})
        created = ensure_partitions(
            conn,
            now=dt.datetime(2011, 10, 1, tzinfo=local),
            lead_months=2,
            tables={"audit_events": "occurred_at"},
        )
        assert len(created) == 3
        conn.execute(
            text("UPDATE o6.coverage SET started_at=:watermark"),
            {"watermark": lower - dt.timedelta(days=30)},
        )

        def verify(windows):
            conn.exec_driver_sql(f"SET LOCAL SESSION AUTHORIZATION {reader.url.username}")
            for reader_zone in ("UTC", "Asia/Seoul"):
                conn.execute(
                    text("SELECT set_config('TimeZone', :zone, true)"), {"zone": reader_zone}
                )
                conn.exec_driver_sql("SET LOCAL DateStyle='German, DMY'")
                for lo, hi, include, expected in windows:
                    observed = conn.execute(
                        text(
                            "SELECT (o6.window_summary(:tenant,:lo,:hi,:include)->>'coverage_complete')::boolean"
                        ),
                        {"tenant": tenant, "lo": lo, "hi": hi, "include": include},
                    ).scalar_one()
                    assert observed is expected, (creation_zone, reader_zone, lo, hi, include)
            conn.exec_driver_sql("SET LOCAL SESSION AUTHORIZATION DEFAULT")

        verify(
            [
                (lower - MICRO, lower, True, True),
                (upper - MICRO, upper, True, True),
                (lower, lower, True, True),
                (lower, lower, False, False),
            ]
        )
        conn.exec_driver_sql(
            "ALTER TABLE public.audit_events DETACH PARTITION public.audit_events_p201111"
        )
        gap_windows = [
            (lower - MICRO, lower - MICRO, True, True),
            (lower - MICRO, lower, True, False),
            (lower, upper - MICRO, True, False),
            (lower - MICRO, upper, True, False),
            (upper, upper, True, True),
            (upper, upper, False, False),
            (upper - MICRO, upper, True, False),
            (upper - MICRO, upper, False, True),
        ]
        verify(gap_windows)
        # A DEFAULT leaf has no supported finite interval. It must not fill
        # the gap, and must not invalidate coverage supplied by known leaves.
        conn.exec_driver_sql(
            "CREATE TABLE public.o6_test_default PARTITION OF public.audit_events DEFAULT"
        )
        verify(gap_windows)
        conn.rollback()
