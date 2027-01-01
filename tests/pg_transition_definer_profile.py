"""Real PostgreSQL: the sv_transition definer profile passes only the exact installation.

Runs in the node transition workflow (TRANSITION_FIXTURE_DSN, a disposable superuser
cluster). Every mutation is committed, observed through a fresh read-only connection, and
undone; the unchanged installation must pass again after each undo.
"""
from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_transition_definer_profile as tool  # noqa: E402
from db_integrity import suspended_triggers  # noqa: E402
from pg_full_schema import upgrade  # noqa: E402

PROFILE = tool.load_profile()
READER = PROFILE["functionOwners"]["registrationReader"]["role"]
WITHDRAWAL = PROFILE["functionOwners"]["withdrawalGuard"]["role"]
TARGET = "sv_transition.guard_truncate()"
OPERATOR = {}


@pytest.fixture(scope="module")
def database():
    admin = os.environ["TRANSITION_FIXTURE_DSN"]
    name = "definer_" + uuid4().hex
    ledger_owner = "ledger_" + uuid4().hex
    dsn = make_conninfo(admin, dbname=name)
    with psycopg.connect(admin, autocommit=True) as provision:
        provision.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            upgrade(dsn)
            provision.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(ledger_owner)))
            provision.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(name), sql.Identifier(ledger_owner)))
            OPERATOR["role"] = ledger_owner
            oid = scalar(admin, "SELECT oid FROM pg_database WHERE datname=%s", (name,))
            yield {"dsn": dsn, "ledger_owner": ledger_owner, "kill_owner": f"sv_kill_proof_{oid}",
                   "overlap_role": f"sv_overlap_operator_{oid}", "clock_owner": f"sv_overlap_clock_{oid}"}
        finally:
            provision.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            provision.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(ledger_owner)))
            for role in (f"sv_kill_proof_{oid}", f"sv_overlap_operator_{oid}",
                         *(f"sv_overlap_{name}_{oid}" for name in ("clock","fence","fleet"))):
                provision.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
            OPERATOR.clear()


def execute(dsn, statement, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(statement, params)


def scalar(dsn, statement, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(statement, params).fetchone()[0]


def pinned_from(dsn):
    """Test-only: pin the live digests to exercise the mechanism. Never how the product pins."""
    profile = copy.deepcopy(PROFILE)
    with psycopg.connect(dsn) as conn:
        for signature, spec in [*profile["functions"].items(), *profile["callees"].items()]:
            definition = conn.execute(
                "SELECT pg_get_functiondef(to_regprocedure(%s))", (signature.replace(", ", ","),)
            ).fetchone()[0]
            spec["definitionSHA256"] = hashlib.sha256(definition.encode("utf-8")).hexdigest()
    profile["status"] = "pinned"
    return profile


def draft(profile):
    value = copy.deepcopy(profile)
    for spec in [*value["functions"].values(), *value["callees"].values()]:
        spec["definitionSHA256"] = None
    value["status"] = "draft"
    return value


def problems(dsn, profile, operator=True):
    operator = OPERATOR.get("role") if operator is True else operator
    return {f["function"]: f["problems"] for f in tool.audit(dsn, profile, operator) if f["problems"]}


@contextmanager
def mutated(db, change, undo, profile):
    assert problems(db["dsn"], profile) == {}
    execute(db["dsn"], change)
    try:
        yield
    finally:
        execute(db["dsn"], undo)
        assert problems(db["dsn"], profile) == {}


def test_1_uninstalled_database_passes_and_rejects_lookalike_functions(database):
    dsn = database["dsn"]
    assert problems(dsn, PROFILE) == {}
    execute(dsn, "CREATE SCHEMA sv_transition")
    execute(dsn, "CREATE FUNCTION sv_transition.guard_truncate() RETURNS trigger LANGUAGE plpgsql "
                 "SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$ BEGIN RETURN NULL; END $$")
    try:
        found = problems(dsn, PROFILE)
        assert found["<transition installation>"] == ["transition_installation_incomplete"]
        assert found[TARGET] == ["unrecognized_privileged_function", "transition_function_without_installation"]
    finally:
        execute(dsn, "DROP SCHEMA sv_transition CASCADE")
    execute(dsn, "CREATE FUNCTION public.guard_truncate() RETURNS trigger LANGUAGE plpgsql "
                 "SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$ BEGIN RETURN NULL; END $$")
    try:
        assert problems(dsn, PROFILE)["public.guard_truncate()"] == ["unrecognized_privileged_function"]
    finally:
        execute(dsn, "DROP FUNCTION public.guard_truncate()")


def test_2_draft_profile_fails_closed_on_the_installed_ledger(database):
    from install_transition_guards import install

    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        install(conn, database["ledger_owner"])
    found = problems(database["dsn"], draft(PROFILE))
    for signature in PROFILE["functions"]:
        assert found[signature] == ["transition_definition_not_pinned"], signature
    # Printed for the reviewer who pins the final profile; not read back by any test.
    print(json.dumps({s: v["definitionSHA256"] for s, v in pinned_from(database["dsn"])["functions"].items()},
                     indent=1))


def test_2b_overlap_owners_are_limited_even_when_selected_by_the_installer(database):
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        oid = conn.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        for name, denied in (
            ("clock", "SELECT * FROM inv.node_channels"),
            ("fence", "UPDATE sv_transition.overlap_attempts SET archive_sha=NULL WHERE false"),
            ("fence", "UPDATE inv.node_channels SET enabled=true WHERE false"),
            ("fence", "UPDATE inv.node_channels SET version=version WHERE false"),
            ("fleet", "UPDATE inv.tenant_controls SET kill_switch=false WHERE false"),
            ("fleet", "UPDATE inv.node_channels SET enabled=true WHERE false"),
            ("fleet", "UPDATE inv.control_epoch SET epoch=NULL WHERE false"),
            ("fleet", "UPDATE sv_transition.membership_withdrawals SET generation=1 WHERE false"),
            ("fleet", "SELECT setval('sv_transition.overlap_clock_us',1)"),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"sv_overlap_{name}_{oid}")))
                conn.execute(denied)
        with conn.transaction():
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(database["overlap_role"])))
            assert conn.execute("SELECT sv_transition.overlap_now()").fetchone()[0]
            tenant,epoch = uuid4(),uuid4()
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(tenant),))
            with pytest.raises(psycopg.errors.RaiseException,match="different control epoch"), conn.transaction():
                conn.execute("SELECT * FROM sv_transition.overlap_lock_fleet(%s,%s)",(tenant,epoch))


def test_3_exact_installation_passes_the_committed_pinned_profile(database):
    assert PROFILE["status"] == "pinned"
    assert problems(database["dsn"], PROFILE) == {}
    assert pinned_from(database["dsn"]) == PROFILE


def test_3b_operator_grants_need_the_operator(database):
    # Migration 0091's functions carry installer grants to the operator as well.
    single = ("inv.consume_single_document(uuid, text, uuid, text, text)", "inv.lock_approval_mode(uuid)",
              "inv.register_single_document(uuid, text, uuid, bytea)", "inv.single_use_proof(uuid, text, text)")
    found = problems(database["dsn"], PROFILE, operator=None)
    assert found == {**dict.fromkeys(single, ["transition_operator_unknown"]),
                     "sv_transition.approved_kill(uuid, uuid)": ["transition_operator_unknown"],
                     "sv_transition.withdrawal_now()": ["transition_operator_unknown"]}
    found = problems(database["dsn"], PROFILE, operator=READER)
    assert found == {**dict.fromkeys(single, ["execute_grants_differ_from_policy"]),
                     "sv_transition.approved_kill(uuid, uuid)": ["execute_grants_differ_from_policy"],
                     "sv_transition.withdrawal_now()": ["execute_grants_differ_from_policy"],
                     "<renewal evidence>": ["renewal_protection_differs"]}


@pytest.mark.parametrize(
    ("change", "undo", "where", "expected"),
    [
        (f"ALTER FUNCTION {TARGET} OWNER TO CURRENT_USER", f"ALTER FUNCTION {TARGET} OWNER TO {READER}",
         TARGET, "transition_owner_differs"),
        (f"ALTER FUNCTION {TARGET} SET search_path=public", f"ALTER FUNCTION {TARGET} SET search_path=pg_catalog,pg_temp",
         TARGET, "transition_search_path_differs"),
        (f"GRANT EXECUTE ON FUNCTION {TARGET} TO PUBLIC", f"REVOKE EXECUTE ON FUNCTION {TARGET} FROM PUBLIC",
         TARGET, "execute_grants_differ_from_policy"),
        (f"ALTER FUNCTION {TARGET} SECURITY INVOKER", f"ALTER FUNCTION {TARGET} SECURITY DEFINER",
         TARGET, "expected_privileged_function_missing"),
        ("CREATE TRIGGER fixture_extra BEFORE INSERT ON inv.runs FOR EACH ROW "
         "EXECUTE FUNCTION sv_transition.preserve_unlinked()",
         "DROP TRIGGER fixture_extra ON inv.runs",
         "<transition trigger bindings>", "transition_trigger_bindings_differ"),
        (f"ALTER ROLE {READER} BYPASSRLS", f"ALTER ROLE {READER} NOBYPASSRLS",
         "<transition function owner registrationReader>", "transition_owner_attributes_differ"),
        (f"GRANT INSERT ON inv.runs TO {READER}", f"REVOKE INSERT ON inv.runs FROM {READER}",
         "<transition function owner registrationReader>", "transition_owner_can_write"),
        ("CREATE FUNCTION sv_transition.fixture_extra() RETURNS void LANGUAGE sql SECURITY DEFINER "
         "SET search_path=pg_catalog,pg_temp AS 'SELECT'", "DROP FUNCTION sv_transition.fixture_extra()",
         "sv_transition.fixture_extra()", "unrecognized_privileged_function"),
        ("ALTER SCHEMA sv_transition OWNER TO {ledger_owner}", "ALTER SCHEMA sv_transition OWNER TO CURRENT_USER",
         "<transition installation>", "transition_schema_owner_untrusted"),
        ("GRANT CREATE ON SCHEMA sv_transition TO {ledger_owner}",
         "REVOKE CREATE ON SCHEMA sv_transition FROM {ledger_owner}",
         "<transition installation>", "transition_schema_owner_untrusted"),
        ("DROP TRIGGER transition_guard_truncate ON inv.nodes; CREATE TRIGGER transition_guard_truncate "
         "AFTER TRUNCATE ON inv.nodes FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_truncate()",
         "DROP TRIGGER transition_guard_truncate ON inv.nodes; CREATE TRIGGER transition_guard_truncate "
         "BEFORE TRUNCATE ON inv.nodes FOR EACH STATEMENT EXECUTE FUNCTION sv_transition.guard_truncate()",
         "<transition trigger bindings>", "transition_trigger_bindings_differ"),
        ("CREATE OR REPLACE FUNCTION sv_transition.resume_device_lock(t uuid, n text) RETURNS void "
         "LANGUAGE sql VOLATILE SET search_path=pg_catalog AS 'SELECT'", None,
         "sv_transition.resume_device_lock(uuid, text)", "definition_differs_from_policy"),
        (f"GRANT INSERT ON inv.runs TO {WITHDRAWAL}", f"REVOKE INSERT ON inv.runs FROM {WITHDRAWAL}",
         "<transition function owner withdrawalGuard>", "transition_owner_can_write"),
        (f"GRANT UPDATE(authorization_id) ON sv_transition.withdrawal_releases TO {WITHDRAWAL}",
         f"REVOKE UPDATE(authorization_id) ON sv_transition.withdrawal_releases FROM {WITHDRAWAL}",
         "<transition function owner withdrawalGuard>", "transition_owner_can_write"),
        (f"GRANT USAGE ON SEQUENCE sv_transition.withdrawal_clock_us TO {READER}",
         f"REVOKE USAGE ON SEQUENCE sv_transition.withdrawal_clock_us FROM {READER}",
         "<transition function owner registrationReader>", "transition_owner_can_write"),
        (f"REVOKE UPDATE(used_by) ON sv_transition.withdrawal_releases FROM {WITHDRAWAL}",
         f"GRANT UPDATE(used_by) ON sv_transition.withdrawal_releases TO {WITHDRAWAL}",
         "<transition function owner withdrawalGuard>", "transition_owner_writes_missing"),
        ("GRANT UPDATE(version) ON inv.tenant_controls TO {kill_owner}",
         "REVOKE UPDATE(version) ON inv.tenant_controls FROM {kill_owner}",
         "<transition function owner killProof>", "transition_owner_can_write"),
        ("ALTER ROLE {kill_owner} LOGIN", "ALTER ROLE {kill_owner} NOLOGIN",
         "<transition function owner killProof>", "transition_owner_attributes_differ"),
        (f"ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO {WITHDRAWAL}",
         "ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO {kill_owner}",
         "sv_transition.approved_kill(uuid, uuid)", "transition_owner_differs"),
        ("REVOKE EXECUTE ON FUNCTION sv_transition.withdrawal_now() FROM {ledger_owner}",
         "GRANT EXECUTE ON FUNCTION sv_transition.withdrawal_now() TO {ledger_owner}",
         "sv_transition.withdrawal_now()", "execute_grants_differ_from_policy"),
        ("GRANT EXECUTE ON FUNCTION sv_transition.check_withdrawal_clear(uuid,bigint) TO {ledger_owner}",
         "REVOKE EXECUTE ON FUNCTION sv_transition.check_withdrawal_clear(uuid,bigint) FROM {ledger_owner}",
         "sv_transition.check_withdrawal_clear(uuid, bigint)", "execute_grants_differ_from_policy"),
        ("ALTER FUNCTION sv_transition.withdrawal_guard() SET search_path=pg_catalog",
         "ALTER FUNCTION sv_transition.withdrawal_guard() SET search_path=pg_catalog,pg_temp",
         "sv_transition.withdrawal_guard()", "transition_search_path_differs"),
        ("DROP TRIGGER withdrawal_clear ON inv.tenant_controls; CREATE TRIGGER withdrawal_clear "
         "BEFORE UPDATE ON inv.tenant_controls FOR EACH ROW EXECUTE FUNCTION sv_transition.withdrawal_guard()",
         "DROP TRIGGER withdrawal_clear ON inv.tenant_controls; CREATE TRIGGER withdrawal_clear "
         "BEFORE UPDATE OF kill_switch ON inv.tenant_controls FOR EACH ROW "
         "EXECUTE FUNCTION sv_transition.withdrawal_guard()",
         "<transition trigger bindings>", "transition_trigger_bindings_differ"),
        ("DROP TRIGGER withdrawal_stop ON inv.node_stop_receipts",
         "CREATE TRIGGER withdrawal_stop BEFORE INSERT ON inv.node_stop_receipts FOR EACH ROW "
         "EXECUTE FUNCTION sv_transition.withdrawn_command_guard()",
         "<transition trigger bindings>", "transition_trigger_bindings_differ"),
        ("GRANT UPDATE ON inv.node_channels TO {overlap_role}", "REVOKE UPDATE ON inv.node_channels FROM {overlap_role}",
         "<transition access role overlapOperator>", "transition_owner_can_write"),
        ("GRANT UPDATE ON SEQUENCE sv_transition.overlap_clock_us TO {overlap_role}",
         "REVOKE UPDATE ON SEQUENCE sv_transition.overlap_clock_us FROM {overlap_role}",
         "<transition access role overlapOperator>", "transition_owner_can_write"),
        ("ALTER ROLE {overlap_role} BYPASSRLS", "ALTER ROLE {overlap_role} NOBYPASSRLS",
         "<transition access role overlapOperator>", "transition_owner_attributes_differ"),
        ("GRANT EXECUTE ON FUNCTION sv_transition.overlap_attempt_fence() TO {overlap_role}",
         "REVOKE EXECUTE ON FUNCTION sv_transition.overlap_attempt_fence() FROM {overlap_role}",
         "sv_transition.overlap_attempt_fence()", "execute_grants_differ_from_policy"),
        ("GRANT EXECUTE ON FUNCTION sv_transition.overlap_lock_fleet(uuid,uuid) TO {ledger_owner}",
         "REVOKE EXECUTE ON FUNCTION sv_transition.overlap_lock_fleet(uuid,uuid) FROM {ledger_owner}",
         "sv_transition.overlap_lock_fleet(uuid, uuid)", "execute_grants_differ_from_policy"),
        (f"ALTER FUNCTION sv_transition.overlap_now() OWNER TO {READER}",
         "ALTER FUNCTION sv_transition.overlap_now() OWNER TO {clock_owner}",
         "sv_transition.overlap_now()", "transition_owner_differs"),
        ("DROP TRIGGER unresolved_overlap ON sv_transition.membership_withdrawals",
         "CREATE TRIGGER unresolved_overlap BEFORE INSERT ON sv_transition.membership_withdrawals FOR EACH ROW "
         "EXECUTE FUNCTION sv_transition.overlap_attempt_fence()",
         "<transition trigger bindings>", "transition_trigger_bindings_differ"),
    ],
)
def test_4_each_change_fails_and_its_undo_passes(database, change, undo, where, expected):
    dsn = database["dsn"]
    profile = pinned_from(dsn)
    for name in ("ledger_owner", "kill_owner", "overlap_role", "clock_owner"):
        change = change.replace("{" + name + "}", '"' + database[name] + '"')
        if undo is not None:
            undo = undo.replace("{" + name + "}", '"' + database[name] + '"')
    if undo is None:
        name = where.replace(", ", ",")
        undo = scalar(dsn, "SELECT pg_get_functiondef(to_regprocedure(%s))", (name,))
    with mutated(database, change, undo, profile):
        assert expected in problems(dsn, profile).get(where, []), problems(dsn, profile)


@pytest.mark.parametrize(
    ("table", "trigger"),
    [("inv.nodes", "transition_guard_truncate"), ("sv_transition.membership_withdrawals", "withdrawal_unlink")],
)
def test_4b_a_disabled_trigger_fails_and_passes_once_enabled(database, table, trigger):
    dsn = database["dsn"]
    profile = pinned_from(dsn)
    assert problems(dsn, profile) == {}
    with psycopg.connect(dsn, autocommit=True) as conn, suspended_triggers(conn, table, trigger):
        assert "transition_trigger_disabled" in problems(dsn, profile)["<transition trigger bindings>"]
    assert problems(dsn, profile) == {}


def test_5_body_change_with_the_same_signature_fails(database):
    dsn = database["dsn"]
    profile = pinned_from(dsn)
    original = scalar(dsn, "SELECT pg_get_functiondef(to_regprocedure(%s))", (TARGET,))
    changed = original.replace("RETURN NULL;", "RETURN NULL; -- changed", 1)
    assert changed != original
    with mutated(database, changed, original, profile):
        assert problems(dsn, profile)[TARGET] == ["definition_differs_from_policy"]


def test_6_partial_then_complete_retirement(database):
    dsn = database["dsn"]
    profile = pinned_from(dsn)
    execute(dsn, "DROP TRIGGER transition_guard_truncate ON inv.nodes")
    execute(dsn, "DROP FUNCTION sv_transition.guard_truncate()")
    found = problems(dsn, profile)
    assert found["<transition group registrationGuard>"] == ["transition_group_partially_retired"]
    assert found[TARGET] == ["expected_privileged_function_missing"]
    execute(dsn, "DROP TRIGGER transition_guard_registration ON inv.nodes")
    execute(dsn, "DROP FUNCTION sv_transition.guard_registration()")
    assert problems(dsn, profile) == {}
