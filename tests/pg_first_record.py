"""PostgreSQL-only assertions on the inspection login's three privilege states."""
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from db_integrity import suspended_triggers
import psycopg
from psycopg import sql

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from node_first_record import roles
from node_first_record_install import install
from pg_restore_guard import database


def grants(conn, role):
    return conn.execute("""
        SELECT n.nspname,c.relname,has_table_privilege(%s,c.oid,'SELECT'),
               has_any_column_privilege(%s,c.oid,'INSERT'),
               has_any_column_privilege(%s,c.oid,'UPDATE'),has_table_privilege(%s,c.oid,'DELETE')
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind='r' ORDER BY c.oid
    """,(role,)*4).fetchall()


def test_target_install_preserves_existing_roles_and_limits_first_writer():
    with database() as cluster:
        reader=cluster.role
        application="fixture_app_"+uuid4().hex
        names=()
        try:
            with cluster.writer() as setup:
                setup.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(application)))
                setup.execute("CREATE SCHEMA sv_transition")
                setup.execute(sql.SQL("GRANT SELECT ON public.work TO {}").format(sql.Identifier(application)))
                original=[grants(setup,role) for role in (reader,application)]
                names=roles(setup)
                with setup.transaction():
                    install(setup,"postgres")
                assert [grants(setup,role) for role in (reader,application)]==original
                login,read,first=names
                assert setup.execute("SELECT rolcanlogin,rolsuper,rolinherit,rolbypassrls,rolcreaterole,"
                                     "rolcreatedb,rolreplication,rolconnlimit FROM pg_roles WHERE rolname=%s",
                                     (login,)).fetchone()==(False,False,False,False,False,False,False,1)
                assert not any(any(row[2:]) for row in grants(setup,login))
                assert setup.execute("SELECT count(*) FROM pg_auth_members WHERE member=%s::regrole "
                                     "AND set_option AND NOT inherit_option AND NOT admin_option",
                                     (login,)).fetchone()==(2,)
                setup.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(first)))
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with suspended_triggers(setup, "public.approval", "ALL"):
                        pass
                for cmd in ("SELECT * FROM public.approval","DELETE FROM public.approval",
                            "UPDATE public.approval SET payload=NULL","DELETE FROM sv_transition.first_records",
                            "CREATE FUNCTION sv_transition.extra() RETURNS int LANGUAGE SQL AS 'SELECT 1'"):
                    try:
                        setup.execute(cmd)
                    except psycopg.errors.InsufficientPrivilege:
                        pass
                    else:
                        raise AssertionError("first-record role received additional privileges")
                setup.execute("RESET ROLE")
        finally:
            # Drop only roles created for this disposable database, after releasing their grants.
            with cluster.writer() as cleanup:
                for name in (*names,application):
                    if cleanup.execute("SELECT FROM pg_roles WHERE rolname=%s",(name,)).fetchone() is not None:
                        cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
                        cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))



def test_wal_diagnostics_public_classes_only(tmp_path, monkeypatch):
    from first_record_wal_diagnostics import WAL_LINE, monitor, summarize

    path = tmp_path / "public"
    monkeypatch.setenv("TRANSITION_ADMISSION_LOG", str(path))
    with database() as cluster, cluster.writer() as writer:
        with monitor(cluster.dsn) as activity:
            start = writer.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
            writer.execute("CREATE TABLE public.private_wal_fixture (id int PRIMARY KEY)")
            writer.execute("INSERT INTO public.private_wal_fixture VALUES (1)")
            writer.execute("CHECKPOINT")
            end = writer.execute("SELECT pg_current_wal_insert_lsn()").fetchone()[0]
        summarize(cluster.dsn, "baseline", f"wal-window {start} {end}".encode(), activity)
        lines = path.read_text().splitlines()
        assert lines and all(WAL_LINE.fullmatch(line) for line in lines)
        assert all("checkpoint=seen" in line and "evidence=records" in line for line in lines)
        assert any(" Heap INSERT " in line and "relation=business " in line for line in lines)
        assert any("relation=system " in line for line in lines)
        assert any("relation=index " in line for line in lines)
        assert any(" CHECKPOINT_ONLINE " in line for line in lines)
        assert not WAL_LINE.fullmatch(lines[0] + " " + cluster.db)
        assert not WAL_LINE.fullmatch(lines[0].replace("relation=", "relation=private_wal_fixture"))
        summarize(cluster.dsn, "seal", b"not a window")
        assert path.read_text().splitlines()[-1].endswith("evidence=no-window")
