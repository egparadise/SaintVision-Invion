"""Real PostgreSQL evidence for the S08-DB O8 two-point, record-only comparison.

Every case runs in this session's disposable database (``database_url``): two
captures of ``public.audit_events`` and the ``inv_app`` grants, with the
changes the criterion names made between them.
"""

from __future__ import annotations

import datetime as dt
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

from saintvision.ids import new_id
from tools import compare_s08_o8_record_only as o8
from tools.operational_evidence import normalise_dsn


pytestmark = pytest.mark.postgres

CODE = "2" * 40


def _provenance():
    return {
        "commit_sha": CODE,
        "branch": "disposable-o8",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "Claude",
    }


def _capture(dsn, endpoint, observation):
    return o8.build_capture(
        read=o8.collect_capture(dsn),
        endpoint=endpoint,
        observation_id=observation,
        provenance=_provenance(),
    )


def _insert(owner_engine, count, *, detail=None):
    now = dt.datetime.now(dt.timezone.utc)
    events = []
    with owner_engine.begin() as connection:
        for index in range(count):
            event = new_id("audit_event")
            occurred = now - dt.timedelta(seconds=60 - index)
            connection.execute(
                text(
                    "INSERT INTO audit_events(event_id,occurred_at,tenant_id,actor_type,action,outcome,detail) "
                    "VALUES (:event,:occurred,NULL,'system','o8.fixture','deny',CAST(:detail AS jsonb))"
                ),
                {
                    "event": event,
                    "occurred": occurred,
                    "detail": detail or '{"n": %d}' % index,
                },
            )
            events.append((event, occurred))
    return events


def _compare(start, end):
    evidence = o8.build_evidence(start=start, end=end, provenance=_provenance())
    o8.validate_evidence(evidence)
    return evidence["observations"]["O8"], evidence


@pytest.fixture
def audit_rows(owner_engine, clean_tables):
    return _insert(owner_engine, 4)


def test_real_pg_unchanged_and_appended_windows_are_recorded(
    database_url, owner_engine, audit_rows, tmp_path
):
    start = _capture(database_url, "start", "o8-unchanged-start")
    end = _capture(database_url, "end", "o8-unchanged-end")
    item, evidence = _compare(start, end)
    assert item["status"] == "RECORDED_ONLY"
    assert item["metrics"] == {
        "preserved": 4,
        "changed": 0,
        "removed": 0,
        "added": 0,
        "netChange": 0,
    }
    assert evidence["verdict"] == "NOT_OBSERVED" and evidence["acceptanceClaim"] is False
    # The migrated grants of inv_app on audit_events: INSERT only (0047).
    assert start["grants"]["tablePrivileges"] == ["INSERT"]
    assert start["grants"]["columnPrivileges"] == ["INSERT"]
    assert start["database"]["databaseIdentitySha256"] == end["database"]["databaseIdentitySha256"]
    o8.write_evidence(evidence, tmp_path, "unchanged")

    # Legitimate differences: new audit rows and a new monthly partition.
    from saintvision.db.partitions import ensure_partitions

    with owner_engine.begin() as connection:
        created = ensure_partitions(
            connection,
            now=dt.datetime(2031, 1, 1, tzinfo=dt.timezone.utc),
            lead_months=0,
            tables={"audit_events": "occurred_at"},
        )
    assert created
    _insert(owner_engine, 3)
    later = _capture(database_url, "end", "o8-appended-end")
    item, _ = _compare(start, later)
    assert item["status"] == "RECORDED_ONLY"
    assert item["metrics"]["added"] == 3 and item["metrics"]["netChange"] == 0


def test_real_pg_changed_rows_at_equal_counts_fail(database_url, owner_engine, audit_rows):
    start = _capture(database_url, "start", "o8-changed-start")
    (first, first_at), (second, second_at) = audit_rows[0], audit_rows[1]
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE audit_events SET detail='{\"n\": 99}' WHERE event_id=:e AND occurred_at=:t"
            ),
            {"e": first, "t": first_at},
        )
        connection.execute(
            text("DELETE FROM audit_events WHERE event_id=:e AND occurred_at=:t"),
            {"e": second, "t": second_at},
        )
    _insert(owner_engine, 1)
    end = _capture(database_url, "end", "o8-changed-end")
    assert start["audit"]["rowCount"] == end["audit"]["rowCount"] == 4
    item, evidence = _compare(start, end)
    assert item["status"] == "MEASURED_FAIL"
    assert item["metrics"] == {
        "preserved": 2,
        "changed": 1,
        "removed": 1,
        "added": 1,
        "netChange": 2,
    }
    assert evidence["verdict"] == "FAIL"


def test_real_pg_update_restore_and_delete_reinsert_are_invisible(
    database_url, owner_engine, audit_rows
):
    """T5: the reason O8 is record-only, demonstrated on the real table."""
    start = _capture(database_url, "start", "o8-invisible-start")
    (first, first_at), (second, second_at) = audit_rows[0], audit_rows[1]
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE audit_events SET outcome='allow' WHERE event_id=:e AND occurred_at=:t"),
            {"e": first, "t": first_at},
        )
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE audit_events SET outcome='deny' WHERE event_id=:e AND occurred_at=:t"),
            {"e": first, "t": first_at},
        )
        row = (
            connection.execute(
                text("SELECT * FROM audit_events WHERE event_id=:e AND occurred_at=:t"),
                {"e": second, "t": second_at},
            )
            .mappings()
            .one()
        )
        connection.execute(
            text("DELETE FROM audit_events WHERE event_id=:e AND occurred_at=:t"),
            {"e": second, "t": second_at},
        )
        connection.execute(
            text(
                "INSERT INTO audit_events(event_id,occurred_at,tenant_id,actor_type,action,outcome,detail) "
                "VALUES (:event_id,:occurred_at,NULL,:actor_type,:action,:outcome,CAST(:detail AS jsonb))"
            ),
            {**row, "detail": __import__("json").dumps(row["detail"])},
        )
    end = _capture(database_url, "end", "o8-invisible-end")
    item, evidence = _compare(start, end)
    assert item["status"] == "RECORDED_ONLY" and item["metrics"]["netChange"] == 0
    assert evidence["verdict"] != "PASS"


@pytest.mark.parametrize(
    ("grant", "revoke"),
    [
        (
            "GRANT UPDATE ON public.audit_events TO inv_app",
            "REVOKE UPDATE ON public.audit_events FROM inv_app",
        ),
        (
            "GRANT UPDATE (detail) ON public.audit_events TO inv_app",
            "REVOKE UPDATE (detail) ON public.audit_events FROM inv_app",
        ),
        (
            "GRANT SELECT ON public.audit_events TO inv_app",
            "REVOKE SELECT ON public.audit_events FROM inv_app",
        ),
    ],
    ids=["table-update", "column-update", "select"],
)
def test_real_pg_changed_grants_fail(database_url, owner_engine, audit_rows, grant, revoke):
    start = _capture(database_url, "start", "o8-grant-start")
    with owner_engine.begin() as connection:
        connection.execute(text(grant))
    try:
        end = _capture(database_url, "end", "o8-grant-end")
    finally:
        with owner_engine.begin() as connection:
            connection.execute(text(revoke))
    item, _ = _compare(start, end)
    assert item["status"] == "MEASURED_FAIL"
    assert item["metrics"]["netChange"] == 0
    assert item["endpoints"]["end"]["insertOnly"] is False
    assert end["grants"]["tablePrivileges"] != ["INSERT"] or end["grants"]["columnPrivileges"] != [
        "INSERT"
    ]
    restored = _capture(database_url, "end", "o8-grant-restored")
    assert restored["grants"]["tablePrivileges"] == ["INSERT"]


def test_real_pg_wrong_database_and_reversed_endpoints_are_refused(
    database_url, test_admin_dsn, audit_rows
):
    first = _capture(database_url, "start", "o8-order-a")
    second = _capture(database_url, "end", "o8-order-b")
    # Reversed: the later read labelled start, the earlier labelled end.
    late_start = dict(second, endpoint="start", observationId="o8-late-start")
    early_end = dict(first, endpoint="end", observationId="o8-early-end")
    with pytest.raises(ValueError, match="not earlier"):
        o8.check_pair(late_start, early_end)

    name = "inv_o8_other_" + uuid.uuid4().hex
    with psycopg.connect(test_admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        other = make_conninfo(test_admin_dsn, dbname=name)
        with psycopg.connect(other, autocommit=True) as conn:
            conn.execute(
                "CREATE TABLE public.audit_events (event_id text, occurred_at timestamptz,"
                " PRIMARY KEY (event_id, occurred_at))"
            )
            conn.execute("CREATE TABLE public.alembic_version (version_num text)")
            conn.execute("GRANT INSERT ON public.audit_events TO inv_app")
        other_end = _capture(other, "end", "o8-other-database")
        with pytest.raises(ValueError, match="different databases"):
            o8.check_pair(first, other_end)
    finally:
        with psycopg.connect(test_admin_dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_real_pg_a_reader_subject_to_rls_cannot_capture_a_partial_set(
    database_url, owner_engine, app_engine, audit_rows
):
    """Completeness: with row_security=off a filtered read raises, not shrinks.

    The reader is given everything else a capture reads, so the only thing that
    can stop it is the audit_events policy that applies to inv_app's members.
    """
    login = app_engine.url.username
    grants = (
        'GRANT SELECT ON public.audit_events TO "{0}"',
        'GRANT SELECT ON public.alembic_version TO "{0}"',
        'GRANT EXECUTE ON FUNCTION pg_control_system() TO "{0}"',
    )
    with owner_engine.begin() as connection:
        for statement in grants:
            connection.execute(text(statement.format(login)))
    try:
        dsn = normalise_dsn(app_engine.url.render_as_string(hide_password=False))
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            o8.collect_capture(dsn)
        # Control: with row security on, the same reader silently sees no rows.
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM public.audit_events").fetchone()[0] == 0
    finally:
        with owner_engine.begin() as connection:
            for statement in grants:
                revoke = statement.replace("GRANT", "REVOKE").replace(" TO ", " FROM ")
                connection.execute(text(revoke.format(login)))
    full = _capture(database_url, "start", "o8-complete")
    assert full["audit"]["rowCount"] == len(audit_rows)


def test_real_pg_capture_is_read_only_and_binds_one_snapshot(database_url, audit_rows):
    capture = _capture(database_url, "start", "o8-snapshot")
    assert capture["database"]["transactionIsolation"] == "repeatable read"
    assert capture["database"]["transactionReadOnly"] == "on"
    assert capture["audit"]["columnCount"] >= 13
    url = make_url(database_url)
    text_form = __import__("json").dumps(capture)
    for secret in (url.password, url.database, url.host):
        assert secret and secret not in text_form
