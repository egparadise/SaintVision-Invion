"""The review's probes of the restore role rebind. Each test states the expected behaviour.

Unchanged from the review of 5b0fc581 except for the role count of one installation: the review ran
on a base without the overlap roles (4), this base also installs their three owners and login (8).
The disabled-trigger damage uses the repository's suspension helper instead of raw SQL.
"""

from argparse import Namespace
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_restore_rebind as tool
from install_transition_guards import install
from db_integrity import suspended_triggers
from pg_full_schema import upgrade

A, B = os.environ["REBIND_FIXTURE_PRIMARY"], os.environ["REBIND_FIXTURE_SECONDARY"]
TAG = uuid4().hex[:8]
OPERATOR = "review_op_" + TAG


def run(dsn, text, params=None):
    with psycopg.connect(dsn, autocommit=True) as c:
        cur = c.execute(text, params)
        return cur.fetchall() if cur.description else None


def fresh(server, closed=True):
    name = "review_" + uuid4().hex[:12]
    run(server, f"CREATE DATABASE {name} CONNECTION LIMIT {0 if closed else -1}")
    return make_conninfo(server, dbname=name)


def oid(dsn):
    return run(dsn, "SELECT oid FROM pg_database WHERE datname=current_database()")[0][0]


def dump(dsn):
    return subprocess.check_output(["pg_dump", "-Fc", dsn])


def restore(dsn, archive):
    subprocess.run(["pg_restore", "--exit-on-error", "--dbname", dsn], input=archive, check=True, capture_output=True)


def rebind(dsn, operator=OPERATOR):
    with psycopg.connect(dsn, autocommit=True) as c:
        return tool.rebind(c, operator)


def scoped(server):
    return {r[0] for r in run(server, "SELECT rolname FROM pg_roles WHERE rolname ~ '^sv_(cutover|kill|overlap|restore)'")}


SNAPSHOT = """
SELECT 'proc',p.oid::text,p.proowner::text,p.proacl::text FROM pg_proc p
UNION ALL SELECT 'class',oid::text,relowner::text,relacl::text FROM pg_class
UNION ALL SELECT 'column',attrelid::text||'.'||attnum,NULL,attacl::text FROM pg_attribute WHERE attacl IS NOT NULL
UNION ALL SELECT 'schema',oid::text,nspowner::text,nspacl::text FROM pg_namespace
UNION ALL SELECT 'role',oid::text,rolname,concat(rolconnlimit,'|',rolcanlogin,rolbypassrls,rolsuper,rolinherit) FROM pg_roles
UNION ALL SELECT 'member',roleid::text,member::text,concat(admin_option,inherit_option,set_option) FROM pg_auth_members
UNION ALL SELECT 'setting',setdatabase::text,setrole::text,setconfig::text FROM pg_db_role_setting
UNION ALL SELECT 'database',oid::text,datconnlimit::text,datacl::text FROM pg_database WHERE datname NOT LIKE 'other%'
"""


def snapshot(dsn):
    return sorted(run(dsn, SNAPSHOT), key=str)


@pytest.fixture(scope="module")
def source():
    dsn = fresh(A, closed=False)
    upgrade(dsn)
    run(A, f"CREATE ROLE {OPERATOR} LOGIN NOINHERIT")
    run(dsn, f"DO $$BEGIN EXECUTE format('GRANT CREATE ON DATABASE %I TO {OPERATOR}',current_database()); END$$")
    with psycopg.connect(dsn, autocommit=True) as c:
        install(c, OPERATOR)
    return dsn


@pytest.fixture(scope="module")
def archive(source):
    return dump(source)


@pytest.fixture
def restored(archive):
    dsn = fresh(A)
    restore(dsn, archive)
    return dsn


@pytest.fixture(scope="module")
def independent():
    upgrade(fresh(B, closed=False))
    run(B, f"CREATE ROLE {OPERATOR} LOGIN NOINHERIT")
    for name in ("sv_transition_registration_reader", "sv_withdrawal_guard_owner", "sv_founding_target_reader"):
        run(B, f"CREATE ROLE {name} NOLOGIN NOINHERIT")
    return B


def refused(dsn, operator=OPERATOR):
    before = snapshot(dsn)
    with pytest.raises((ValueError, psycopg.Error)) as error:
        rebind(dsn, operator)
    assert snapshot(dsn) == before
    print("refused:", type(error.value).__name__, str(error.value).splitlines()[0])


def test_success_leaves_the_source_and_its_roles_exactly_as_they_were(source, restored):
    before = [r for r in snapshot(source)]
    rebind(restored)
    after = [r for r in snapshot(source)]
    new = str(oid(restored))
    names = {r[2] for r in after if r[0] == "role"} - {r[2] for r in before if r[0] == "role"}
    assert names == {prefix + new for prefix in (
        "sv_cutover_login_", "sv_cutover_read_", "sv_cutover_first_", "sv_kill_proof_",
        "sv_overlap_operator_", "sv_overlap_clock_", "sv_overlap_fence_", "sv_overlap_fleet_",
        "sv_overlap_departure_", "sv_overlap_departure_guard_",
    )}
    ids = {r[1] for r in after if r[0] == "role" and r[2] in names}
    rest = [r for r in after if not (r[0] == "role" and r[1] in ids) and not (r[0] == "member" and r[1] in ids)]
    # The one other change: the restored database itself no longer gives everybody TEMPORARY.
    def target(rows):
        return [r[3] for r in rows if r[0] == "database" and r[1] == new]

    assert target(before) == [None] and target(rest) == ["{=c/postgres,postgres=CTc/postgres}"]
    assert [r for r in rest if r[:2] != ("database", new)] == [r for r in before if r[:2] != ("database", new)]


@pytest.mark.parametrize("damage", [
    "ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) SECURITY INVOKER",
    "ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) RESET ALL",
    "ALTER FUNCTION sv_transition.withdrawal_now() OWNER TO CURRENT_USER",
    "GRANT EXECUTE ON FUNCTION sv_transition.withdrawal_guard() TO PUBLIC",
    "GRANT UPDATE ON inv.tenant_controls TO {kill}",
    "GRANT DELETE ON inv.nodes TO {kill}",
    "GRANT SELECT ON inv.nodes TO {first}",
    "GRANT SELECT ON inv.nodes TO {login}",
    "GRANT SELECT ON inv.nodes TO {read} WITH GRANT OPTION",
    "REVOKE SELECT ON inv.nodes FROM {read}",
    "GRANT CREATE ON SCHEMA inv TO {kill}",
    "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {read}",
    "CREATE FUNCTION inv.planted() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
    "ALTER TABLE inv.nodes OWNER TO {read}",
    "UPDATE sv_transition.installation_authority SET ledger_operator='postgres'",
])
def test_damaged_archives_are_refused_without_a_trace(source, restored, damage):
    old = oid(source)
    names = {k: f"sv_{'kill_proof' if k == 'kill' else 'cutover_' + k}_{old}" for k in ("kill", "first", "login", "read")}
    try:
        run(restored, damage.format(**names))
    except psycopg.Error as error:
        pytest.skip("mutation itself refused: " + type(error).__name__)
    refused(restored)


def test_disabled_guards_in_an_archive_are_refused_without_a_trace(restored):
    with psycopg.connect(restored, autocommit=True) as c, suspended_triggers(c, "inv.project_nodes"):
        before = snapshot(restored)
        with pytest.raises(ValueError) as error:
            tool.rebind(c, OPERATOR)
        assert snapshot(restored) == before
        print("refused:", error.value)


@pytest.mark.parametrize("part", ["kill_proof", "cutover_login", "cutover_read", "cutover_first"])
def test_a_role_planted_under_the_target_name_is_refused(restored, part):
    name = f"sv_{part}_{oid(restored)}"
    run(A, f"CREATE ROLE {name} NOLOGIN NOINHERIT")
    try:
        refused(restored)
    finally:
        run(A, f"DROP ROLE {name}")


@pytest.mark.parametrize("change,undo", [
    ("ALTER ROLE {login} LOGIN", "ALTER ROLE {login} NOLOGIN"),
    ("ALTER ROLE {kill} BYPASSRLS", "ALTER ROLE {kill} NOBYPASSRLS"),
    ("GRANT {read} TO " + OPERATOR, "REVOKE {read} FROM " + OPERATOR),
    ("ALTER ROLE {first} RENAME TO sv_renamed_first", "ALTER ROLE sv_renamed_first RENAME TO {first}"),
])
def test_a_missing_or_changed_source_role_is_refused(source, restored, change, undo):
    old = oid(source)
    names = {k: f"sv_{'kill_proof' if k == 'kill' else 'cutover_' + k}_{old}" for k in ("kill", "first", "login", "read")}
    run(A, change.format(**names))
    try:
        refused(restored)
    finally:
        run(A, undo.format(**names))


def test_an_open_or_shared_or_wrong_operator_target_is_refused(source, restored):
    refused(source)
    refused(restored, "postgres")
    other = psycopg.connect(restored)
    try:
        refused(restored)
    finally:
        other.close()
    run(A, f"ALTER DATABASE {psycopg.conninfo.conninfo_to_dict(restored)['dbname']} CONNECTION LIMIT -1")
    refused(restored)


def test_running_on_the_closed_source_changes_nothing(source):
    name = psycopg.conninfo.conninfo_to_dict(source)["dbname"]
    run(A, f"ALTER DATABASE {name} CONNECTION LIMIT 0")
    try:
        before = snapshot(source)
        assert rebind(source) == oid(source)
        assert snapshot(source) == before
    finally:
        run(A, f"ALTER DATABASE {name} CONNECTION LIMIT -1")


@pytest.mark.parametrize("point", ["create_roles", "access", "validate_roles", "assert_access"])
def test_a_failure_at_each_stage_rolls_everything_back(restored, monkeypatch, point):
    original, calls = getattr(tool, point), []

    def broken(*args):
        value = original(*args)
        calls.append(1)
        if len(calls) == (2 if point == "validate_roles" else 1):
            raise RuntimeError("injected")
        return value

    before = snapshot(restored)
    with monkeypatch.context() as patch:
        patch.setattr(tool, point, broken)
        with pytest.raises(RuntimeError, match="injected"):
            rebind(restored)
    assert snapshot(restored) == before
    assert rebind(restored) == rebind(restored) == oid(restored)


@pytest.mark.parametrize("later", ["migration table", "monthly partition"])
def test_a_source_that_gained_tables_after_installation_can_still_be_rebound(source, later):
    copy = fresh(A)
    restore(copy, dump(source))
    rebind(copy)  # An installed database in its own right.
    if later == "monthly partition":
        parent = run(copy, "SELECT inhparent::regclass::text FROM pg_inherits i JOIN pg_class c ON c.oid=inhparent "
                           "WHERE c.relkind='p' LIMIT 1")[0][0]
        run(copy, f"CREATE TABLE review_partition PARTITION OF {parent} FOR VALUES FROM ('2031-01-01') TO ('2031-02-01')")
    else:
        run(copy, "CREATE TABLE inv.review_later(id int)")
    from recovery_drill import _definer_verdict
    print("definer verdict of the live source:", _definer_verdict(copy, "transition", OPERATOR)["status"])
    target = fresh(A)
    restore(target, dump(copy))
    rebind(target)


def test_a_failed_independent_restore_can_be_retried_on_a_fresh_target(source, archive, independent):
    first = fresh(B)
    with psycopg.connect(first, autocommit=True) as c:
        tool.prepare_archive_roles(c, oid(source))
    with pytest.raises(subprocess.CalledProcessError):
        restore(first, archive[: len(archive) // 2])
    run(B, "DROP DATABASE " + psycopg.conninfo.conninfo_to_dict(first)["dbname"])
    leftovers = scoped(B)
    print("left after dropping the failed target:", sorted(leftovers))
    try:
        second = fresh(B)
        with psycopg.connect(second, autocommit=True) as c:
            tool.prepare_archive_roles(c, oid(source))
        restore(second, archive)
        rebind(second)
    finally:
        for name in leftovers & scoped(B):
            try:
                run(B, f"DROP ROLE {name}")
            except psycopg.Error:
                pass


def test_the_rehearsal_leaves_no_roles_behind(source):
    import recovery_drill as drill

    before = scoped(A)
    args = Namespace(source=source, admin=A, container_dsn=None, from_backup=None, save_backup=None,
                     app_role="inv_app", kernel_role="inv_kernel", keep=False, backup_taken_at=None,
                     definer_profile="transition", transition_operator=OPERATOR, docker=None)
    report = drill.rehearse(args)
    print({k: report.get(k) for k in ("restoreExitCode", "transitionRebound", "transitionRebindError",
                                      "definerFunctionsSafe", "serviceResumed", "integrityVerified")})
    print("roles left by one rehearsal:", sorted(scoped(A) - before))
    assert report["transitionRebound"] is True
    assert report["integrityVerified"] is True
    assert scoped(A) == before
