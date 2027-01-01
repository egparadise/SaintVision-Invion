"""The documented rights of the transition operator are enough for its check before each write."""
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
from node_work_preflight import check_pending_work  # noqa: E402
from install_transition_guards import install  # noqa: E402
from transition_operator_rights import operator_check, operator_rights  # noqa: E402

ADMIN = os.environ.get("INV_TEST_ADMIN_DSN")
pytestmark = [pytest.mark.postgres,
              pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")]
NODE = "nod_11111111111111111111111111"


@pytest.fixture(scope="module")
def installed_operator():
    role = "transition_" + uuid4().hex
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {role} LOGIN NOINHERIT")
        try:
            yield role
        finally:
            conn.execute(f"DROP ROLE {role}")


@pytest.fixture(scope="module")
def database(installed_operator):
    # The database owns the grants, so its teardown precedes DROP ROLE.
    name = "operator_" + uuid4().hex
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
        try:
            dsn = make_conninfo(ADMIN, dbname=name)
            info = {"password": "", **conninfo_to_dict(dsn)}
            url = "postgresql+psycopg://{user}:{password}@{host}:{port}/{dbname}".format(**info)
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True,
                           capture_output=True, timeout=180, env={**os.environ, "INV_MIGRATION_DSN": url})
            yield dsn
        finally:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def operator(database):
    role = "transition_" + uuid4().hex
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {role} LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS")
        for statement in operator_rights(role):
            conn.execute(statement)
        yield role
        conn.execute(f"DROP OWNED BY {role}; DROP ROLE {role}")


def check_as(database, role):
    with psycopg.connect(database) as conn:
        conn.execute(f"SET LOCAL SESSION AUTHORIZATION {role}")
        tenant = str(uuid4())
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        check_pending_work(conn, tenant, [NODE])
        conn.rollback()


def test_the_listed_rights_are_enough(database, operator):
    check_as(database, operator)


def test_the_guide_shows_how_to_read_the_rights_back(database, installed_operator):
    operator = installed_operator
    query, expected = operator_check(operator)
    with psycopg.connect(database, autocommit=True) as conn:
        name = conn.info.dbname
        conn.execute(f'GRANT CREATE ON DATABASE "{name}" TO {operator}')
        install(conn, operator)
        with conn.transaction():
            for statement in operator_rights(operator):
                conn.execute(statement)

        def matches():
            return conn.execute(query).fetchall() == expected

        assert matches()
        for command in (
            "REVOKE SELECT (node_state) ON inv.execution_sessions FROM",
            "REVOKE SELECT (offered) ON inv.resources FROM",
            "REVOKE SELECT ON inv.renewal_departures FROM",
            "GRANT SELECT ON inv.approval_requests TO",
            "GRANT SELECT ON inv.resources TO",
        ):
            with conn.transaction(force_rollback=True):
                conn.execute(f"{command} {operator}")
                assert not matches()
        assert matches()


def test_each_listed_read_is_needed(database, operator):
    """A table that the check no longer reads should leave the list as well."""
    reads = [line for line in operator_rights(operator) if line.startswith("GRANT SELECT (")]
    assert len(reads) == 7
    with psycopg.connect(database, autocommit=True) as conn:
        for grant in reads:
            table = re.search(r"ON (inv\.\w+) TO", grant)[1]
            conn.execute(f"REVOKE SELECT ON {table} FROM {operator}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match=table.removeprefix("inv.")):
                check_as(database, operator)
            conn.execute(grant)
    check_as(database, operator)
