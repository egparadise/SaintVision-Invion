"""The owner of the first-start records keeps its narrow rights through a restore and rebind."""
from uuid import uuid4

import psycopg
import pytest

from pg_restore_rebind_repair import (  # noqa: F401
    A, OPERATOR, archive, call, dump, finding, fresh, independent, oid, operator_role, restore, run, source, tool)

OWNER = "inv_business_start_owner"
FUNCTION = "inv.record_business_start(text,text,text,text,jsonb,text)"
RIGHTS = {
    "function": """SELECT pg_get_userbyid(proowner)::text,prosecdef,proconfig::text,md5(prosrc),
        ARRAY(SELECT coalesce(nullif(pg_get_userbyid(a.grantee)::text,'unknown (OID=0)'),'PUBLIC')||a.privilege_type
              FROM aclexplode(proacl) a ORDER BY 1)::text
        FROM pg_proc WHERE oid=to_regprocedure('""" + FUNCTION + "')",
    "policies": f"""SELECT schemaname::text,tablename::text,policyname::text,permissive,cmd,qual,with_check FROM pg_policies
        WHERE '{OWNER}'=ANY(roles) ORDER BY 1,2,3""",
    "tables": f"""SELECT c.oid::regclass::text,a.privilege_type FROM pg_class c,aclexplode(c.relacl) a
        WHERE a.grantee='{OWNER}'::regrole ORDER BY 1,2""",
    "columns": f"""SELECT t.attrelid::regclass::text,t.attname::text,a.privilege_type FROM pg_attribute t,aclexplode(t.attacl) a
        WHERE a.grantee='{OWNER}'::regrole ORDER BY 1,2,3""",
    "schemas": f"""SELECT n.nspname::text,a.privilege_type FROM pg_namespace n,aclexplode(n.nspacl) a
        WHERE a.grantee='{OWNER}'::regrole ORDER BY 1,2""",
    "role": f"""SELECT rolcanlogin,rolsuper,rolbypassrls,rolinherit,rolcreaterole,rolcreatedb,rolreplication,
        (SELECT count(*) FROM pg_auth_members WHERE roleid=r.oid OR member=r.oid) FROM pg_roles r WHERE rolname='{OWNER}'""",
}


def rights(dsn):
    return {name: run(dsn, query) for name, query in RIGHTS.items()}


def attempt(dsn, role):
    """What a caller gets from the function itself, or from the right to call it."""
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(uuid4()),))
        conn.execute(f"SET LOCAL ROLE {role}")
        try:
            conn.execute("SELECT inv.record_business_start('nobody','prj_x','run_x','one line','{}'::jsonb,%s)", ("0" * 64,))
        except psycopg.Error as error:
            return error.sqlstate, error.diag.message_primary
    return "accepted", ""


@pytest.mark.parametrize("cluster", ["same", "independent"])
def test_the_start_owner_is_unchanged_by_restore_and_rebind(source, archive, independent, cluster):  # noqa: F811
    expected = rights(source)
    assert expected["function"][0][0] == OWNER and expected["function"][0][1] is True
    assert expected["role"] == [(False,) * 7 + (0,)]
    assert expected["tables"] == [] and len(expected["policies"]) and expected["columns"]
    target = fresh(A if cluster == "same" else independent)
    call(target, tool.prepare_archive_roles, oid(source))
    restore(target, archive)
    assert rights(target) == expected
    assert call(target, tool.rebind, OPERATOR) == oid(target)
    assert rights(target) == expected
    assert finding(target)["problems"] == []
    # The kernel still reaches the function, which refuses this stranger itself.
    assert attempt(target, "inv_kernel") == attempt(source, "inv_kernel")
    assert attempt(target, "inv_kernel")[0] != "accepted"
    assert "permission denied for" not in attempt(target, "inv_kernel")[1]
    # The application role reaches neither the schema nor the function, before or after.
    assert attempt(target, "inv_app") == attempt(source, "inv_app")
    code, message = attempt(target, "inv_app")
    assert code == "42501" and message.startswith("permission denied for")
