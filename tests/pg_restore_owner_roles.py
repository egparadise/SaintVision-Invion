"""The owners of the narrow functions keep their rights through a restore and rebind."""
import re
from uuid import uuid4

import psycopg
import pytest

from pg_restore_rebind_repair import (  # noqa: F401
    A, OPERATOR, archive, call, dump, finding, fresh, independent, oid, operator_role, restore, run, source, tool)

OWNERS = {
    "inv_model_lineage_owner": {"model_execution_confirmed(text)"},
    "inv_stored_measurement_owner": {"bind_stored_model(uuid,text,text,uuid,uuid,text,bigint)"},
    "inv_business_start_owner": {"inv.record_business_start(text,text,text,text,jsonb,text)"},
    "inv_project_link_owner": {"create_linked_project(uuid,text,text,text,text)"},
    "inv_deployment_guard_owner": {"consume_deployment_approval()"},
    "inv_business_fleet_owner": {"business_node_state(uuid,text,text,boolean)", "link_observed_node(uuid,text)"},
    "inv_project_authority_owner": {"reduce_project_authority()"},
}
# The definer policy pins what this owner's functions say. Here: its rights and triggers survive.
SINGLE_APPROVAL = "inv_single_approval_owner"
NEW_PROJECT_TRIGGER = (
    "inv.project_grants", "O", "CREATE TRIGGER grant_new_project_operator BEFORE INSERT ON inv.project_grants FOR EACH ROW "
    "WHEN ((CURRENT_USER = 'inv_project_link_owner'::name)) EXECUTE FUNCTION inv.grant_new_project_operator()")
# This owner has no policy of its own: the tenant policies for PUBLIC limit what it sees.
PUBLIC_POLICIES_ONLY = {"inv_project_authority_owner"}
RIGHTS = {
    "functions": """SELECT p.oid::regprocedure::text,prosecdef,proconfig::text,md5(prosrc),
        ARRAY(SELECT coalesce(nullif(pg_get_userbyid(a.grantee)::text,'unknown (OID=0)'),'PUBLIC')||a.privilege_type
              FROM aclexplode(proacl) a ORDER BY 1)::text
        FROM pg_proc p WHERE proowner='{0}'::regrole ORDER BY 1""",
    "policies": """SELECT schemaname::text,tablename::text,policyname::text,permissive,cmd,qual,with_check FROM pg_policies
        WHERE '{0}'=ANY(roles) ORDER BY 1,2,3""",
    "triggers": """SELECT t.tgrelid::regclass::text,t.tgenabled::text,pg_get_triggerdef(t.oid) FROM pg_trigger t
        JOIN pg_proc p ON p.oid=t.tgfoid WHERE p.proowner='{0}'::regrole ORDER BY 1,3""",
    "tables": """SELECT c.oid::regclass::text,a.privilege_type FROM pg_class c,aclexplode(c.relacl) a
        WHERE a.grantee='{0}'::regrole ORDER BY 1,2""",
    "columns": """SELECT t.attrelid::regclass::text,t.attname::text,a.privilege_type FROM pg_attribute t,aclexplode(t.attacl) a
        WHERE a.grantee='{0}'::regrole ORDER BY 1,2,3""",
    "schemas": """SELECT n.nspname::text,a.privilege_type FROM pg_namespace n,aclexplode(n.nspacl) a
        WHERE a.grantee='{0}'::regrole ORDER BY 1,2""",
    "role": """SELECT rolcanlogin,rolsuper,rolbypassrls,rolinherit,rolcreaterole,rolcreatedb,rolreplication,
        (SELECT count(*) FROM pg_auth_members WHERE roleid=r.oid OR member=r.oid) FROM pg_roles r WHERE rolname='{0}'""",
}


# These roles carry the number of the database they serve at the end of their name.
NUMBERED = r"\b(sv_overlap_fleet|sv_overlap_operator|sv_kill_proof|sv_overlap_departure)_%d(?!\d)"


def own_roles(value, number):
    """Only this one number becomes the same mark. Any other database's number stays and differs."""
    return re.sub(NUMBERED % number, r"\1_{databaseOid}", value) if isinstance(value, str) else value


def rights(dsn, number=None):
    number = number or oid(dsn)
    return {owner: {name: [tuple(own_roles(value, number) for value in row) for row in run(dsn, query.replace("{0}", owner))]
                    for name, query in RIGHTS.items()}
            for owner in (*OWNERS, SINGLE_APPROVAL)}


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
def test_function_owners_are_unchanged_by_restore_and_rebind(source, archive, independent, cluster):  # noqa: F811
    for other in ("sv_kill_proof_163850EXECUTE", "sv_kill_proof_16386EXECUTE", "sv_overlap_clock_16385EXECUTE"):
        assert own_roles(other, 16385) == other
    expected = rights(source)
    held = str(expected[SINGLE_APPROVAL]["functions"])
    assert "_{databaseOid}EXECUTE" in held and not re.search(r"sv_\w*_\d+", held)
    for owner, functions in OWNERS.items():
        held = expected[owner]
        assert {row[0] for row in held["functions"]} == functions and all(row[1] is True for row in held["functions"])
        assert held["role"] == [(False,) * 7 + (0,)] and held["columns"], owner
        assert bool(held["policies"]) is (owner not in PUBLIC_POLICIES_ONLY), owner
    assert {row[0] for row in expected["inv_project_authority_owner"]["triggers"]} == {
        "project_members", "users", "inv.business_subjects"}
    assert NEW_PROJECT_TRIGGER in expected[SINGLE_APPROVAL]["triggers"]
    assert expected[SINGLE_APPROVAL]["role"] == [(False,) * 7 + (0,)]
    target = fresh(A if cluster == "same" else independent)
    call(target, tool.prepare_archive_roles, oid(source))
    restore(target, archive)
    # Until the rebind the archive's own number is still there. Afterwards only the restored database's number is right.
    assert rights(target, oid(source)) == expected
    assert rights(target) != expected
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
