"""Real tenant boundaries for the three 0075 tables, including non-empty controls."""

import psycopg
from psycopg import sql
import pytest

from inv.long_run_gate import LongRunGate
from test_approvals import approval  # noqa: F401
from test_long_run_sessions_real_pg import session  # noqa: F401
from test_tool_admission import gateway  # noqa: F401

pytestmark = pytest.mark.postgres
TABLES = ("execution_sessions", "long_run_gate_audit", "node_execution_limits")


def test_long_run_tables_are_forced_and_tenant_scoped(session):  # noqa: F811
    e = session.e
    LongRunGate(e.db).close(e.tenant, "operator")
    with psycopg.connect(e.owner) as owner:
        owner.execute(
            """INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)
               VALUES(%s,%s,2,13,'operator')""",
            (e.tenant, e.node),
        )
        for table in TABLES:
            assert owner.execute(
                """SELECT c.relrowsecurity,c.relforcerowsecurity,p.policyname,p.cmd,
                          p.qual IS NOT NULL,p.with_check IS NOT NULL,p.qual=p.with_check,
                          position('inv.tenant_id' in p.qual)>0
                     FROM pg_class c JOIN pg_policies p ON p.tablename=c.relname
                    WHERE c.oid=to_regclass(%s) AND p.schemaname='inv'""",
                ("inv." + table,),
            ).fetchall() == [(True, True, "tenant_isolation", "ALL", True, True, True, True)]
    with psycopg.connect(e.runtime) as reader:
        assert reader.execute(
            """SELECT NOT rolsuper AND NOT rolbypassrls AND pg_has_role(current_user,'inv_kernel','USAGE')
               FROM pg_roles WHERE rolname=current_user"""
        ).fetchone() == (True,)
        for tenant, expected in ((None, []), (e.tenant, [(e.tenant,)]), (e.other, []), (e.tenant, [(e.tenant,)])):
            if tenant:
                reader.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            for table in TABLES:
                query = sql.SQL("SELECT tenant_id::text FROM inv.{}").format(sql.Identifier(table))
                assert reader.execute(query).fetchall() == expected, table
