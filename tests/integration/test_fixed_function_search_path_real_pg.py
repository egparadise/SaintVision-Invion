"""Every privileged function resolves names through one fixed path, on new and upgraded databases."""

import importlib.util
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
import check_definer_functions as audit_tool
from pg_full_schema import migrate, upgrade

SPEC = importlib.util.spec_from_file_location(
    "fixed_search_path", ROOT / "migrations/versions/0079_fixed_function_search_path.py")
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)
ADMIN = os.environ.get("INV_TEST_ADMIN_DSN")
pytestmark = [pytest.mark.postgres,
              pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")]
BEFORE, HEAD = "0078_renewal_stop_proof", "0079_fixed_function_search_path"
# Functions that later revisions add; they are created with the fixed path.
LATER = {
    "inv.renewal_departure_immutable()",
    "public.model_execution_confirmed(text)",
    "public.bind_stored_model(uuid, text, text, uuid, uuid, text, bigint)",
    "inv.guard_part_progress()",
    "inv.guard_user_file()",
    "inv.record_business_start(text, text, text, text, jsonb, text)",
    "public.business_node_state(uuid, text, text, boolean)",
    "public.consume_deployment_approval()",
    "public.create_linked_project(uuid, text, text, text, text)",
    "public.guard_deployment_state()",
    "public.hold_contribution_identity()",
    "public.link_observed_node(uuid, text)",
    "public.reduce_project_authority()",
    # 0091
    "inv.change_approval_mode(uuid, text, bigint, uuid, text, text, uuid, text, text, bytea, text, text, text)",
    "inv.close_admission(uuid, text, text)",
    "inv.consume_single(uuid, text, text, text)",
    "inv.consume_single_document(uuid, text, uuid, text, text)",
    "inv.decide_single_request(uuid, uuid, text, text, text, text, text, timestamp with time zone, text[])",
    "inv.enforce_approval_mode()",
    "inv.finish_login_measurement(uuid, uuid, text, text, text, timestamp with time zone, text[])",
    "inv.grant_new_project_operator()",
    "inv.guard_single_closure()",
    "inv.issue_single_challenge(uuid, uuid, text, text, text)",
    "inv.lock_approval_mode(uuid)",
    "inv.open_single_request(uuid, text, text)",
    "inv.record_bootstrap_closure(uuid, text, text, text)",
    "inv.refuse_single_contribution()",
    "inv.refuse_single_deployment()",
    "inv.refuse_single_vote()",
    "inv.register_single_document(uuid, text, uuid, bytea)",
    "inv.require_approval_tenant(uuid)",
    "inv.require_single_document_use()",
    "inv.require_single_document_work()",
    "inv.single_operator_permitted(uuid, text, text, text, text, uuid)",
    "inv.single_record_immutable()",
    "inv.single_use_proof(uuid, text, text)",
    "inv.stamp_approval_mode()",
    "inv.start_login_measurement(uuid, text, text, text)",
    "inv.suggest_containment(uuid, uuid, text, text, text, text)",
}
# Two functions from before 0079 whose text 0091 replaces. Going back must return the earlier text.
REPLACED = {"inv.guard_approval_request()", "inv.guard_business_binding()"}
FIXED = "search_path=pg_catalog, pg_temp"
PROBLEM = "search_path_not_fixed"

# Independent of the tool: every function outside the system schemas, from the live catalogue.
CATALOGUE = """
SELECT n.nspname||'.'||p.proname||'('||pg_catalog.oidvectortypes(p.proargtypes)||')',
       p.prosecdef, (SELECT c FROM unnest(p.proconfig) c WHERE c LIKE 'search_path=%'),
       pg_get_functiondef(p.oid), pg_get_userbyid(p.proowner), p.proacl::text
FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname !~ '^pg_' AND p.prokind='f'
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid=p.oid AND d.classid='pg_proc'::regclass AND d.deptype='e')
"""


@contextmanager
def disposable(revision=None):
    name = "inv_path_" + uuid4().hex
    dsn = make_conninfo(ADMIN, dbname=name)
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        if revision:
            upgrade(dsn, revision)
        yield dsn
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def catalogue(dsn):
    with psycopg.connect(dsn) as conn:
        conn.execute("SET search_path=pg_catalog")
        return {row[0]: row[1:] for row in conn.execute(CATALOGUE).fetchall()}


def not_fixed(functions):
    return {name for name, (definer, path, *_rest) in functions.items()
            if (definer or path is not None) and path != FIXED}


def until_here(functions):
    return {name: found for name, found in functions.items() if name not in LATER}


def without_path(functions):
    return {name: (definer, re.sub(r"\n SET search_path TO [^\n]*", "", text), owner, acl)
            for name, (definer, _path, text, owner, acl) in functions.items()}


def without_text(found):
    """Definer flag, search path, owner and grants: everything a replaced body must leave alone."""
    definer, path, _text, owner, acl = found
    return definer, path, owner, acl


def public_temporary(dsn):
    with psycopg.connect(dsn) as conn:
        return conn.execute(
            "SELECT EXISTS (SELECT FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a "
            "WHERE d.datname=current_database() AND a.grantee=0 AND a.privilege_type='TEMPORARY')").fetchone()[0]


def problems(dsn):
    return {f["function"]: f["problems"] for f in audit_tool.audit(dsn) if f["problems"]}


@pytest.fixture(scope="module")
def upgraded():
    """An existing database at the previous revision, then upgraded."""
    with disposable(BEFORE) as dsn:
        before = catalogue(dsn)
        reported = {name.removeprefix("<search path ").removesuffix(">")
                    for name, found in problems(dsn).items() if PROBLEM in found}
        upgrade(dsn)
        yield dsn, before, reported


def test_an_existing_database_is_fixed_and_nothing_else_changes(upgraded):
    dsn, before, reported = upgraded
    after = catalogue(dsn)
    assert not_fixed(before) and reported == not_fixed(before)
    assert not_fixed(after) == set()
    assert any(definer for definer, *_rest in after.values())
    assert set(after) - set(before) == LATER
    earlier, kept = without_path(before), without_path(until_here(after))
    assert kept.keys() == earlier.keys()
    assert {name for name in earlier if kept[name] != earlier[name]} == REPLACED
    assert all(without_text(after[name]) == without_text(before[name]) for name in REPLACED)
    assert problems(dsn) == {}
    assert public_temporary(dsn) is False


def test_a_new_database_ends_in_the_same_state(upgraded):
    with disposable("head") as dsn:
        assert catalogue(dsn) == catalogue(upgraded[0])
        assert problems(dsn) == {}
        assert public_temporary(dsn) is False


def test_downgrade_keeps_the_fixed_path_and_the_upgrade_repeats(upgraded):
    with disposable("head") as dsn:
        head = catalogue(dsn)
        migrate(dsn, "downgrade", BEFORE)
        lowered = catalogue(dsn)
        here = until_here(head)
        assert lowered.keys() == here.keys()
        assert {name for name in here if lowered[name] != here[name]} == REPLACED
        assert all(without_text(lowered[name]) == without_text(here[name]) for name in REPLACED)
        assert without_path(lowered) == without_path(upgraded[1])
        assert public_temporary(dsn) is False
        upgrade(dsn)
        assert catalogue(dsn) == head and problems(dsn) == {}


@pytest.mark.parametrize("path", ["", "SET search_path=pg_catalog,public", "SET search_path=public",
                                  "SET search_path=pg_temp,pg_catalog", "SET search_path=pg_catalog,inv,pg_temp"])
def test_an_unreviewed_path_stops_the_migration(path):
    with disposable() as dsn, psycopg.connect(dsn) as conn:
        conn.execute(f"CREATE FUNCTION public.fixture_path() RETURNS int LANGUAGE sql SECURITY DEFINER {path} AS 'SELECT 1'")
        with pytest.raises(psycopg.errors.RaiseException, match="unreviewed search_path"):
            conn.execute(MIGRATION.FIX_SEARCH_PATHS)


def test_other_schemas_other_owners_and_helpers_are_found_in_the_catalogue():
    """A migration login without superuser borrows the owner role and gives it back."""
    login, owner = "path_login_" + uuid4().hex, "path_owner_" + uuid4().hex
    memberships = ("SELECT m.roleid::regrole::text, m.admin_option, m.grantor::regrole::text FROM pg_auth_members m "
                   "WHERE m.member=%s::regrole ORDER BY 1,2,3")
    with disposable() as dsn, psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(f'CREATE ROLE "{login}" NOSUPERUSER; CREATE ROLE "{owner}" NOLOGIN NOINHERIT; '
                         f'GRANT "{owner}" TO "{login}" WITH ADMIN OPTION; REVOKE INHERIT OPTION FOR "{owner}" FROM "{login}"; '
                         f'CREATE SCHEMA other; GRANT ALL ON SCHEMA other TO "{owner}","{login}"')
            conn.execute('CREATE FUNCTION other."Mixed Name"(a int, OUT b int) LANGUAGE sql SECURITY DEFINER '
                         f"SET search_path=pg_catalog AS 'SELECT a'; ALTER FUNCTION other.\"Mixed Name\" OWNER TO \"{owner}\"")
            conn.execute("CREATE FUNCTION other.helper() RETURNS int LANGUAGE sql SET search_path=pg_catalog AS 'SELECT 1'; "
                         f'ALTER FUNCTION other.helper() OWNER TO "{login}"')
            conn.execute("CREATE FUNCTION other.inherits_path() RETURNS int LANGUAGE sql AS 'SELECT 1'")
            granted = conn.execute(memberships, (f'"{login}"',)).fetchall()
            conn.execute(f'SET SESSION AUTHORIZATION "{login}"')
            conn.execute(MIGRATION.FIX_SEARCH_PATHS)
            conn.execute("RESET SESSION AUTHORIZATION")
            assert conn.execute(memberships, (f'"{login}"',)).fetchall() == granted
            found = catalogue(dsn)
            assert found["other.Mixed Name(integer)"][1] == found["other.helper()"][1] == FIXED
            assert found["other.Mixed Name(integer)"][3] == owner
            assert found["other.inherits_path()"][1] is None
        finally:
            conn.execute("RESET SESSION AUTHORIZATION")
            conn.execute(f'DROP OWNED BY "{owner}","{login}" CASCADE; DROP ROLE "{owner}","{login}"')


@pytest.mark.parametrize(
    ("function", "path", "where"),
    [
        ("public.subject_kernel_link(uuid,character)", "SET search_path=pg_catalog", "public.subject_kernel_link(uuid, character)"),
        ("public.subject_kernel_link(uuid,character)", "SET search_path=pg_temp,pg_catalog", "public.subject_kernel_link(uuid, character)"),
        ("public.subject_kernel_link(uuid,character)", "SET search_path=pg_catalog,public,pg_temp", "public.subject_kernel_link(uuid, character)"),
        ("public.subject_kernel_link(uuid,character)", "RESET search_path", "public.subject_kernel_link(uuid, character)"),
        ("inv.capture_stop_clock()", "SET search_path=pg_catalog", "<search path inv.capture_stop_clock()>"),
        ("inv.require_restart_proof()", "SET search_path=inv,pg_temp", "<search path inv.require_restart_proof()>"),
    ],
)
def test_the_audit_reports_every_other_path(upgraded, function, path, where):
    dsn = upgraded[0]
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(f"ALTER FUNCTION {function} {path}")
            found = problems(dsn)
            assert set(found) == {where} and PROBLEM in found[where]
        finally:
            conn.execute(f"ALTER FUNCTION {function} SET search_path=pg_catalog,pg_temp")
    assert problems(dsn) == {}


@contextmanager
def two_roles(dsn):
    """A login and a group, each new and without any right or membership."""
    names = ["right_login_" + uuid4().hex, "right_group_" + uuid4().hex]
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute(f'CREATE ROLE "{names[0]}" LOGIN NOSUPERUSER; CREATE ROLE "{names[1]}" NOLOGIN NOSUPERUSER')
            yield conn, *names
        finally:
            conn.execute("RESET SESSION AUTHORIZATION")
            conn.execute(f'DROP OWNED BY "{names[0]}","{names[1]}"; DROP ROLE "{names[0]}","{names[1]}"')


def can_create_temporary(conn, login, role=None):
    """What PostgreSQL itself allows, independent of the tool."""
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f'SET LOCAL SESSION AUTHORIZATION "{login}"')
            if role:
                conn.execute(f'SET LOCAL ROLE "{role}"')
            conn.execute("CREATE TEMPORARY TABLE right_probe(id int)")
        return True
    except psycopg.errors.InsufficientPrivilege:
        return False


@pytest.mark.parametrize(
    ("changes", "login_problem", "group_problem", "direct", "as_group"),
    [
        (['GRANT TEMPORARY ON DATABASE "{db}" TO "{login}"'], "temporary_right_granted", None, True, False),
        (['GRANT TEMPORARY ON DATABASE "{db}" TO "{group}"', 'GRANT "{group}" TO "{login}" WITH INHERIT TRUE, SET FALSE'],
         "temporary_right_inherited", "temporary_right_granted", True, False),
        (['GRANT TEMPORARY ON DATABASE "{db}" TO "{group}"', 'GRANT "{group}" TO "{login}" WITH INHERIT FALSE, SET TRUE'],
         "temporary_right_through_set_role", "temporary_right_granted", False, True),
        # An ADMIN option alone gives nothing yet, but its holder can add the SET option.
        (['GRANT TEMPORARY ON DATABASE "{db}" TO "{group}"',
          'GRANT "{group}" TO "{login}" WITH ADMIN TRUE, INHERIT FALSE, SET FALSE'],
         "temporary_right_through_set_role", "temporary_right_granted", False, False),
        (['ALTER ROLE "{group}" SUPERUSER', 'GRANT "{group}" TO "{login}" WITH INHERIT TRUE, SET TRUE'],
         "temporary_right_through_set_role", None, False, True),
        (['ALTER DATABASE "{db}" OWNER TO "{group}"', 'GRANT "{group}" TO "{login}" WITH INHERIT FALSE, SET TRUE'],
         "temporary_right_through_set_role", None, False, True),
    ],
    ids=["direct", "inherited", "set-role", "admin-only", "superuser-role", "database-owner-role"],
)
def test_the_audit_fails_on_each_way_to_the_temporary_right(changes, login_problem, group_problem, direct, as_group):
    with disposable("head") as dsn:
        with two_roles(dsn) as (conn, login, group):
            assert problems(dsn) == {} and not can_create_temporary(conn, login)
            for change in changes:
                conn.execute(change.format(db=conn.info.dbname, login=login, group=group))
            assert can_create_temporary(conn, login) is direct
            assert can_create_temporary(conn, login, group) is as_group
            wanted = {f"<temporary right {login}>": [login_problem]}
            if group_problem:
                wanted[f"<temporary right {group}>"] = [group_problem]
            before = conn.execute("SELECT datacl::text FROM pg_database WHERE datname=current_database()").fetchone()
            assert problems(dsn) == wanted
            done = subprocess.run([sys.executable, str(ROOT / "tools/check_definer_functions.py")], check=False,
                                  capture_output=True, text=True, timeout=60, env={**os.environ, "INV_AUDIT_DSN": dsn})
            assert done.returncode == 1 and f"<temporary right {login}>: {login_problem}" in done.stdout
            holders = {h["role"]: h["reason"] for h in audit_tool.temporary_right_holders(dsn)}
            assert login not in holders
            if direct is False and not group_problem:
                assert holders[group] == ("superuser" if "SUPERUSER" in changes[0] else "database owner")
                assert f"temporary right by nature: {group} ({holders[group]})" in done.stdout
            # Reported, never taken away.
            assert conn.execute(
                "SELECT datacl::text FROM pg_database WHERE datname=current_database()").fetchone() == before
            conn.execute(f'ALTER ROLE "{group}" NOSUPERUSER; ALTER DATABASE "{conn.info.dbname}" OWNER TO CURRENT_USER')
        assert problems(dsn) == {}


@pytest.mark.parametrize(
    ("first", "second", "reachable"),
    [
        ("INHERIT FALSE, SET FALSE", None, False),
        ("INHERIT FALSE, SET TRUE", "INHERIT FALSE, SET TRUE", True),
        ("INHERIT TRUE, SET FALSE", "INHERIT TRUE, SET FALSE", True),
        ("INHERIT TRUE, SET FALSE", "INHERIT FALSE, SET TRUE", False),
        ("INHERIT FALSE, SET FALSE", "INHERIT TRUE, SET TRUE", False),
        ("ADMIN TRUE, INHERIT FALSE, SET FALSE", "INHERIT FALSE, SET TRUE", True),
        ("INHERIT TRUE, SET FALSE", "ADMIN TRUE, INHERIT FALSE, SET FALSE", True),
        ("INHERIT FALSE, SET FALSE", "ADMIN TRUE, INHERIT TRUE, SET TRUE", False),
    ],
)
def test_only_memberships_that_give_something_count(upgraded, first, second, reachable):
    """The tool agrees with what the login can really do, also after it uses an ADMIN option."""
    dsn = upgraded[0]
    with two_roles(dsn) as (conn, login, holder), two_roles(dsn) as (_, _other, middle):
        conn.execute(f'GRANT TEMPORARY ON DATABASE "{conn.info.dbname}" TO "{holder}"')
        if second is None:
            conn.execute(f'GRANT "{holder}" TO "{login}" WITH {first}')
        else:
            conn.execute(f'GRANT "{middle}" TO "{login}" WITH {first}')
            conn.execute(f'GRANT "{holder}" TO "{middle}" WITH {second}')

        def usable():
            return any(can_create_temporary(conn, login, role) for role in (None, middle, holder))

        possible = usable()
        with conn.transaction(force_rollback=True):
            for role in (middle, holder):
                try:
                    with conn.transaction():
                        conn.execute(f'SET LOCAL SESSION AUTHORIZATION "{login}"')
                        conn.execute(f'GRANT "{role}" TO "{login}" WITH SET TRUE')
                        conn.execute("RESET SESSION AUTHORIZATION")
                # PostgreSQL reports "no possible grantors" when the ADMIN option is out of reach.
                except (psycopg.errors.InsufficientPrivilege, psycopg.errors.InternalError_):
                    continue
            possible = possible or usable()
        assert possible is reachable
        assert (f"<temporary right {login}>" in problems(dsn)) is reachable


def test_the_default_right_of_everybody_fails_until_it_is_revoked():
    with disposable("head") as dsn, psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f'GRANT TEMPORARY ON DATABASE "{conn.info.dbname}" TO PUBLIC')
        assert problems(dsn) == {"<temporary right PUBLIC>": ["temporary_right_granted_to_public"]}
        conn.execute(MIGRATION.REVOKE_TEMPORARY)
        assert problems(dsn) == {}


def test_the_migration_renders_offline():
    done = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", f"{BEFORE}:{HEAD}", "--sql"],
                          cwd=ROOT, check=False, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "INV_MIGRATION_DSN": "postgresql+psycopg://offline@127.0.0.1/offline"})
    assert done.returncode == 0, done.stderr[-500:]
    assert "format('ALTER %s %s SET search_path = pg_catalog, pg_temp'" in done.stdout
