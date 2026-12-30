"""0080 makes its cluster-wide role once and never takes over another role of that name."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pg_full_schema import migrate, upgrade  # noqa: E402

ADMIN = os.environ.get("INV_TEST_ADMIN_DSN")
pytestmark = [pytest.mark.postgres, pytest.mark.skipif(not ADMIN, reason="Set INV_TEST_ADMIN_DSN")]
OWNER, BEFORE = "inv_business_start_owner", "0079_fixed_function_search_path"
MARK = "invion 0080 owner of inv.record_business_start"
MADE = "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
MARKED = f"COMMENT ON ROLE {OWNER} IS '{MARK}'"


def run(dsn, text, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(text, params)
        return cursor.fetchall() if cursor.description else None


def role():
    """Everything of the role a migration could have changed, and its rights in no database."""
    return run(ADMIN, """SELECT r.oid,r.rolcanlogin,r.rolsuper,r.rolinherit,r.rolcreaterole,r.rolcreatedb,r.rolreplication,
        r.rolbypassrls,r.rolconnlimit,r.rolvaliduntil::text,r.rolconfig,shobj_description(r.oid,'pg_authid'),
        (SELECT array_agg(m.roleid::text||'>'||m.member ORDER BY 1) FROM pg_auth_members m WHERE r.oid IN (m.roleid,m.member)),
        (SELECT count(*) FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=r.oid)
        FROM pg_roles r WHERE r.rolname=%s""", (OWNER,))


@pytest.fixture(scope="module")
def database():
    name = "inv_start_role_" + uuid4().hex[:12]
    run(ADMIN, f"CREATE DATABASE {name}")
    dsn = make_conninfo(ADMIN, dbname=name)
    upgrade(dsn, BEFORE)
    yield dsn
    run(ADMIN, f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def unnamed():
    """The name is free during the test; a role other databases of the cluster use comes back."""
    aside = "inv_start_aside_" + uuid4().hex[:12]
    kept = bool(role())
    if kept:
        run(ADMIN, f"ALTER ROLE {OWNER} RENAME TO {aside}")
    yield
    if kept:
        run(ADMIN, f"ALTER ROLE {aside} RENAME TO {OWNER}")


@pytest.mark.parametrize("made", [
    (f"CREATE ROLE {OWNER} LOGIN",),
    (f"CREATE ROLE {OWNER} {MADE}",),
    (f"CREATE ROLE {OWNER} {MADE}", f"COMMENT ON ROLE {OWNER} IS 'somebody else'"),
    (f"CREATE ROLE {OWNER} {MADE}".replace("NOLOGIN", "LOGIN"), MARKED),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, f"ALTER ROLE {OWNER} SET work_mem='1MB'"),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, f"GRANT {OWNER} TO start_role_other"),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, f"GRANT start_role_other TO {OWNER}"),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, "HERE", f"CREATE SCHEMA start_role_owned AUTHORIZATION {OWNER}"),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, "HERE", f"GRANT SELECT ON public.users TO {OWNER}"),
    (f"CREATE ROLE {OWNER} {MADE}", MARKED, f"CREATE SCHEMA start_role_owned AUTHORIZATION {OWNER}"),
], ids=["login", "unmarked", "other mark", "marked login", "setting", "has member", "is member",
        "owns here", "has a right here", "owns in another database"])
def test_an_unrelated_role_is_refused_and_left_as_it_was(database, unnamed, made):
    run(ADMIN, "CREATE ROLE start_role_other")
    try:
        where = ADMIN
        for statement in made:
            if statement == "HERE":
                where = database
            else:
                run(where, statement)
        before = role()
        with pytest.raises(subprocess.CalledProcessError) as refused:
            upgrade(database)
        assert b"is not the one this revision makes" in refused.value.stderr
        assert role() == before
        assert run(database, "SELECT version_num FROM public.alembic_version") == [(BEFORE,)]
        assert run(database, "SELECT to_regprocedure('inv.record_business_start(text,text,text,text,jsonb,text)')") == [(None,)]
    finally:
        for dsn in (database, ADMIN):
            run(dsn, f"DROP OWNED BY {OWNER}")
        run(ADMIN, f"DROP ROLE {OWNER}")
        run(ADMIN, "DROP ROLE start_role_other")


def test_its_own_role_is_reused_after_a_downgrade(database):
    upgrade(database)
    first = role()
    assert first[0][11] == MARK
    migrate(database, "downgrade", BEFORE)
    upgrade(database)
    assert role() == first
