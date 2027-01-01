"""Real PostgreSQL: restore and landing checks use exactly the declared definer profile.

Four states of one cluster: a database before the node transition, the same schema after the
transition installation, a partly installed one, and a pg_dump/pg_restore copy of the installed
one. ``recovery_drill._definer_verdict`` (the restore drill, the independent restore and the LAN
upgrade rehearsal) must pass only when the declaration matches the state, and must never pick
the wider transition profile for an undeclared or mixed database.

Runs in the node transition workflow after tests/pg_transition_definer_profile.py
(TRANSITION_FIXTURE_DSN, a disposable superuser cluster). pg_dump and pg_restore run in
TRANSITION_FIXTURE_POSTGRES_CONTAINER when it is set, otherwise from PATH.
"""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_transition_definer_profile as tool  # noqa: E402
from pg_full_schema import upgrade  # noqa: E402
from recovery_drill import _definer_verdict  # noqa: E402

PROFILE = tool.load_profile()
TRANSITION_DEFINERS = set(PROFILE["functions"])
MISMATCH = tool.PROFILE_MISMATCH


def scalar(dsn, statement, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(statement, params).fetchone()[0]


def execute(dsn, statement):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(statement)


def dump_and_restore(admin, source, target):
    container = os.environ.get("TRANSITION_FIXTURE_POSTGRES_CONTAINER")
    params = conninfo_to_dict(admin)
    env = dict(os.environ)
    if params.get("password"):
        env["PGPASSWORD"] = str(params["password"])
    if container:
        # The hosted server asks for the password on its local socket too.
        run_in = ["docker", "exec", "-i", "-e", "PGPASSWORD", container]
        login = ["-U", str(params.get("user") or "postgres")]
    else:
        run_in = login = []
        env.update(PGHOST=str(params.get("host") or "localhost"), PGPORT=str(params.get("port") or 5432),
                   PGUSER=str(params.get("user") or "postgres"))

    def call(program, *arguments, data=None):
        result = subprocess.run([*run_in, program, *login, *arguments], input=data, capture_output=True,
                                timeout=180, env=env)
        assert result.returncode == 0, f"{program}: {result.stderr.decode(errors='replace')[-2000:]}"
        return result.stdout

    call("pg_restore", "--exit-on-error", "--dbname", target,
         data=call("pg_dump", "--format=custom", "--dbname", source))


@pytest.fixture(scope="module")
def cluster():
    admin = os.environ["TRANSITION_FIXTURE_DSN"]
    tag = uuid4().hex
    names = {kind: f"profile_{kind}_{tag}" for kind in ("before", "after", "partial", "restored")}
    ledger_owner = "ledger_" + tag
    kill_roles = []
    dsn = {kind: make_conninfo(admin, dbname=name) for kind, name in names.items()}
    with psycopg.connect(admin, autocommit=True) as provision:
        try:
            for kind in ("before", "after"):
                provision.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(names[kind])))
                upgrade(dsn[kind])
            provision.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(ledger_owner)))
            provision.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(names["after"]), sql.Identifier(ledger_owner)))
            from install_transition_guards import install

            with psycopg.connect(dsn["after"], autocommit=True) as conn:
                install(conn, ledger_owner)
            oid = scalar(admin, "SELECT oid FROM pg_database WHERE datname=%s", (names["after"],))
            kill_roles += [f"sv_kill_proof_{oid}", f"sv_overlap_operator_{oid}",
                           *(f"sv_overlap_{kind}_{oid}" for kind in ("clock","fence","fleet","departure","departure_guard"))]
            # The verification role may own objects in one database only, so the partial state is
            # a copy of the installed database with the withdrawal routines removed, and the
            # restored state is a pg_dump/pg_restore copy; neither runs the installer again.
            provision.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(names["partial"]), sql.Identifier(names["after"])))
            provision.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(names["restored"])))
            dump_and_restore(admin, names["after"], names["restored"])
            yield {"admin": admin, "dsn": dsn, "operator": ledger_owner, "kill_role": kill_roles[0]}
        finally:
            for name in names.values():
                provision.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
            for role in [ledger_owner, *kill_roles]:
                provision.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.fixture(autouse=True)
def undeclared(monkeypatch):
    monkeypatch.delenv("INV_DEFINER_PROFILE", raising=False)
    monkeypatch.delenv("INV_TRANSITION_OPERATOR", raising=False)


def detail(dsn, declared, operator=None):
    return {f["function"]: f["problems"] for f in tool.audit_declared(dsn, declared, operator) if f["problems"]}


def test_1_before_the_transition_only_the_base_profile_passes(cluster):
    before = cluster["dsn"]["before"]
    for verdict in (_definer_verdict(before, "base"), _definer_verdict(before)):
        assert verdict["status"] == "matches_reviewed_policy" and verdict["unsafe"] == 0, verdict
        assert verdict["profile"] == "base" and verdict["policy"] == "tools/definer-policy.json"
    verdict = _definer_verdict(before, "transition", cluster["operator"])
    assert verdict["status"] == "requires_review"
    assert detail(before, "transition", cluster["operator"]) == {"<definer profile transition>": [MISMATCH]}


def test_2_after_the_transition_only_the_declared_transition_profile_passes(cluster, monkeypatch):
    after, operator = cluster["dsn"]["after"], cluster["operator"]
    verdict = _definer_verdict(after, "transition", operator)
    assert verdict["status"] == "matches_reviewed_policy" and verdict["unsafe"] == 0, verdict
    assert verdict["profile"] == "transition"
    assert TRANSITION_DEFINERS <= set(verdict["catalogueFunctions"])
    monkeypatch.setenv("INV_DEFINER_PROFILE", "transition")
    monkeypatch.setenv("INV_TRANSITION_OPERATOR", operator)
    assert _definer_verdict(after)["status"] == "matches_reviewed_policy"
    monkeypatch.delenv("INV_DEFINER_PROFILE")
    monkeypatch.delenv("INV_TRANSITION_OPERATOR")
    # Undeclared means base: the installed ledger is never matched against the wider profile.
    for verdict in (_definer_verdict(after), _definer_verdict(after, "base")):
        assert verdict["status"] == "requires_review" and verdict["profile"] == "base"
        assert {"<definer profile base>", *TRANSITION_DEFINERS} <= set(verdict["functions"])
    found = detail(after, "base")
    assert found["<definer profile base>"] == [MISMATCH]
    assert all(found[s] == ["unrecognized_privileged_function"] for s in TRANSITION_DEFINERS)
    assert detail(after, "transition") == {
        "inv.consume_single_document(uuid, text, uuid, text, text)": ["transition_operator_unknown"],
        "inv.lock_approval_mode(uuid)": ["transition_operator_unknown"],
        "inv.register_single_document(uuid, text, uuid, bytea)": ["transition_operator_unknown"],
        "inv.single_use_proof(uuid, text, text)": ["transition_operator_unknown"],
        "sv_transition.approved_kill(uuid, uuid)": ["transition_operator_unknown"],
        "sv_transition.withdrawal_now()": ["transition_operator_unknown"]}
    assert _definer_verdict(after, "auto", operator) == {"checked": None, "unsafe": None, "error": "ValueError"}


def test_3_partly_installed_databases_fail_under_either_declaration(cluster):
    partial, before, operator = cluster["dsn"]["partial"], cluster["dsn"]["before"], cluster["operator"]
    execute(partial, "DROP FUNCTION sv_transition.withdrawal_guard() CASCADE; "
                     "DROP FUNCTION sv_transition.withdrawn_command_guard() CASCADE")
    found = detail(partial, "transition", operator)
    for signature in ("sv_transition.withdrawal_guard()", "sv_transition.withdrawn_command_guard()"):
        assert found[signature] == ["expected_privileged_function_missing"]
    assert "transition_trigger_bindings_differ" in found["<transition trigger bindings>"]
    # Its EXECUTE grant still names the source DB's departure guard.
    assert found["sv_transition.withdrawal_now()"] == ["execute_grants_differ_from_policy"]
    assert found["<transition function owner departureGuard>"] == ["transition_owner_role_missing"]
    assert found["<renewal evidence>"] == ["renewal_guard_role_missing"]
    assert detail(partial, "base")["<definer profile base>"] == [MISMATCH]
    for declared in ("base", "transition"):
        assert _definer_verdict(partial, declared, operator)["status"] == "requires_review"
    # A ledger schema without its installation marker (an interrupted or hand-made namespace).
    execute(before, "CREATE SCHEMA sv_transition")
    try:
        assert detail(before, "base") == {"<definer profile base>": [MISMATCH]}
        found = detail(before, "transition", operator)
        assert found["<definer profile transition>"] == [MISMATCH]
        assert found["<transition installation>"] == ["transition_installation_incomplete"]
        assert _definer_verdict(before)["status"] == "requires_review"
    finally:
        execute(before, "DROP SCHEMA sv_transition")
    assert _definer_verdict(before)["status"] == "matches_reviewed_policy"


def test_4_restored_copy_keeps_the_source_database_named_roles(cluster):
    restored, operator = cluster["dsn"]["restored"], cluster["operator"]
    # The installer names the approved_kill and overlap owners and recovery login after the
    # installing database's OID, so a restored copy keeps the source database's roles. The
    # profile pins the roles of the database being checked and therefore refuses the copy
    # (owner, EXECUTE entries, missing roles); every other pin still holds.
    extra = {
        "sv_transition.renewal_departure_read(uuid, uuid, text)":
            ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "sv_transition.renewal_departure_guard()": ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "sv_transition.withdrawal_now()": ["execute_grants_differ_from_policy"],
        "inv.lock_approval_mode(uuid)": ["execute_grants_differ_from_policy"],
        "inv.single_use_proof(uuid, text, text)": ["execute_grants_differ_from_policy"],
        "<transition function owner departureReader>": ["transition_owner_role_missing"],
        "<transition function owner departureGuard>": ["transition_owner_role_missing"],
        "<renewal evidence>": ["renewal_guard_role_missing"],
    }
    assert detail(restored, "transition", operator) == {
        **extra,
        "sv_transition.approved_kill(uuid, uuid)": ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "<transition function owner killProof>": ["transition_owner_role_missing"],
        "sv_transition.overlap_now()": ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "sv_transition.overlap_lock_fleet(uuid, uuid)": ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "sv_transition.overlap_attempt_fence()": ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "sv_transition.overlap_require_idle(uuid, uuid, text)":
            ["transition_owner_differs", "execute_grants_differ_from_policy"],
        "<temporary right PUBLIC>": ["temporary_right_granted_to_public"],
        "<transition function owner overlapClock>": ["transition_owner_role_missing"],
        "<transition function owner overlapFence>": ["transition_owner_role_missing"],
        "<transition function owner overlapFleet>": ["transition_owner_role_missing"],
        "<transition access role overlapOperator>": ["transition_owner_role_missing"],
        "<transition backup reader>": ["transition_reader_role_missing"],
    }
    # These two differ only by those role names: the copy holds exactly the grants the installed
    # database passed with, including roles named after that database.
    for signature in ("inv.lock_approval_mode(uuid)", "inv.single_use_proof(uuid,text,text)"):
        copied, source = (scalar(dsn, "SELECT array_agg(a::text ORDER BY a::text) FROM pg_proc, unnest(proacl) a "
                                      "WHERE oid=%s::regprocedure", (signature,))
                          for dsn in (restored, cluster["dsn"]["after"]))
        oid = cluster["kill_role"].rsplit("_", 1)[1]
        assert copied == source and any(f"_{oid}=" in entry for entry in copied), signature
    assert scalar(restored, "SELECT pg_get_userbyid(proowner) FROM pg_proc "
                            "WHERE oid='sv_transition.approved_kill(uuid,uuid)'::regprocedure") == cluster["kill_role"]
    verdict = _definer_verdict(restored, "transition", operator)
    assert verdict["status"] == "requires_review"
    assert set(verdict["functions"]) == {
        *extra,
        "sv_transition.approved_kill(uuid, uuid)", "<transition function owner killProof>",
        "sv_transition.overlap_now()", "sv_transition.overlap_lock_fleet(uuid, uuid)",
        "sv_transition.overlap_attempt_fence()", "<transition function owner overlapClock>",
        "sv_transition.overlap_require_idle(uuid, uuid, text)", "<temporary right PUBLIC>",
        "<transition function owner overlapFence>", "<transition function owner overlapFleet>",
        "<transition access role overlapOperator>", "<transition backup reader>"}
    assert detail(restored, "base")["<definer profile base>"] == [MISMATCH]
    assert _definer_verdict(restored)["status"] == "requires_review"
