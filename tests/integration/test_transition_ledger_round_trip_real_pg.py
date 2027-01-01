"""An installed transition ledger is the same after 0091 was taken back and applied again.

The installer refuses a server on which another database already holds a ledger, so use a disposable one.
"""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
import check_transition_definer_profile as profile  # noqa: E402
import install_renewal_departures as departures  # noqa: E402
import install_transition_guards as guards  # noqa: E402

ADMIN = os.environ.get("INV_TEST_ADMIN_DSN")
pytestmark = [pytest.mark.postgres,
              pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")]
OURS = "('inv','public','sv_transition')"
RIGHT = "CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE x.grantee::regrole::text END,x.privilege_type,x.is_grantable"
STATE = (
    f"""SELECT 'function',p.oid::regprocedure::text,{RIGHT} FROM pg_proc p
        CROSS JOIN aclexplode(coalesce(proacl,acldefault('f',proowner))) x WHERE pronamespace::regnamespace::text IN {OURS}""",
    f"""SELECT 'definition',p.oid::regprocedure::text,proowner::regrole::text,prosecdef,proconfig::text,prosrc
        FROM pg_proc p WHERE pronamespace::regnamespace::text IN {OURS}""",
    f"""SELECT 'relation',c.oid::regclass::text,c.relowner::regrole::text,c.relrowsecurity,c.relforcerowsecurity,{RIGHT}
        FROM pg_class c CROSS JOIN aclexplode(coalesce(relacl,acldefault(
            CASE c.relkind WHEN 'S' THEN 's' ELSE 'r' END::"char",relowner))) x
        WHERE relkind IN ('r','p','v','S') AND relnamespace::regnamespace::text IN {OURS}""",
    f"""SELECT 'column',c.oid::regclass::text,attname::text,{RIGHT} FROM pg_attribute a JOIN pg_class c ON c.oid=attrelid
        CROSS JOIN aclexplode(attacl) x WHERE NOT attisdropped AND relnamespace::regnamespace::text IN {OURS}""",
    f"""SELECT 'trigger',pg_get_triggerdef(t.oid),tgenabled::text FROM pg_trigger t JOIN pg_class c ON c.oid=tgrelid
        WHERE NOT tgisinternal AND relnamespace::regnamespace::text IN {OURS}""",
    f"""SELECT 'constraint',conrelid::regclass::text,pg_get_constraintdef(k.oid) FROM pg_constraint k
        JOIN pg_class c ON c.oid=conrelid WHERE relnamespace::regnamespace::text IN {OURS}""",
)


def alembic(dsn, *step):
    url = "postgresql+psycopg://{user}:{password}@{host}:{port}/{dbname}".format(
        **{"password": "", **conninfo_to_dict(dsn)})
    done = subprocess.run([sys.executable, "-m", "alembic", *step], cwd=ROOT, capture_output=True, text=True,
                          timeout=180, env={**os.environ, "INV_MIGRATION_DSN": url})
    assert done.returncode == 0, done.stderr[-2000:]


def state(dsn):
    with psycopg.connect(dsn) as conn:
        return {row for query in STATE for row in conn.execute(query).fetchall()}


@pytest.fixture
def installed():
    name, operator = "ledger_" + uuid4().hex, "ledger_op_" + uuid4().hex[:12]
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
        oid, = conn.execute("SELECT oid FROM pg_database WHERE datname=%s", (name,)).fetchone()
        try:
            dsn = make_conninfo(ADMIN, dbname=name)
            alembic(dsn, "upgrade", "0091_single_operator_approval")
            conn.execute(f"CREATE ROLE {operator} LOGIN NOINHERIT")
            with psycopg.connect(dsn, autocommit=True) as there:
                there.execute(f'GRANT CREATE ON DATABASE "{name}" TO {operator}')
                there.execute(f"GRANT USAGE ON SCHEMA inv TO {operator}")
                there.execute(f'REVOKE TEMPORARY ON DATABASE "{name}" FROM PUBLIC')
                guards.install(there, operator)
                departures.install(there)
            yield dsn, operator
        finally:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
            # Only the roles this installation named after its own database, and its operator.
            for role, in conn.execute("SELECT rolname FROM pg_roles WHERE rolname=%s OR rolname ~ %s",
                                      (operator, f"^sv_[a-z_]+_{oid}$")).fetchall():
                conn.execute(f'DROP ROLE "{role}"')


def test_taking_0091_back_and_applying_it_again_changes_no_right(installed):
    dsn, operator = installed
    before = state(dsn)
    assert [row for row in profile.audit(dsn, operator=operator) if row["problems"]] == []
    alembic(dsn, "downgrade", "0090_renewal_survivors")
    assert state(dsn) != before
    alembic(dsn, "upgrade", "0091_single_operator_approval")
    after = state(dsn)
    assert (sorted(map(str, before - after)), sorted(map(str, after - before))) == ([], [])
    assert [row for row in profile.audit(dsn, operator=operator) if row["problems"]] == []
