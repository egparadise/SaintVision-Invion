"""Restore role rebind after the installation moved on: later tables, retried restores, rehearsal roles.

Two disposable PostgreSQL 16 clusters. Restore the historical baseline before upgrading to head.
"""

from argparse import Namespace
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_definer_functions as base_audit
import check_transition_definer_profile as profile_audit
import node_restore_rebind as tool
import recovery_drill as drill
from install_transition_guards import install
from node_first_record_install import sync_reader_access
from pg_full_schema import upgrade
import released_0090

A, B = os.environ["REBIND_FIXTURE_PRIMARY"], os.environ["REBIND_FIXTURE_SECONDARY"]
OPERATOR = "repair_op_" + uuid4().hex[:8]


def run(dsn, text, params=None):
    with psycopg.connect(dsn, autocommit=True) as c:
        cur = c.execute(text, params)
        return cur.fetchall() if cur.description else None


def name_of(dsn):
    return conninfo_to_dict(dsn)["dbname"]


def fresh(server, closed=True):
    name = "repair_" + uuid4().hex[:12]
    run(server, f"CREATE DATABASE {name} CONNECTION LIMIT {0 if closed else -1}")
    return make_conninfo(server, dbname=name)


def oid(dsn):
    return run(dsn, "SELECT oid FROM pg_database WHERE datname=current_database()")[0][0]


def reader(dsn):
    return "sv_cutover_read_" + str(oid(dsn))


def dump(dsn):
    return subprocess.check_output(["pg_dump", "-Fc", dsn])


def restore(dsn, archive):
    subprocess.run(["pg_restore", "--exit-on-error", "--dbname", dsn], input=archive, check=True, capture_output=True)


def call(dsn, function, *args, **options):
    with psycopg.connect(dsn, autocommit=True) as c:
        return function(c, *args, **options)


def scoped(server):
    return set(call(server, tool.scoped_roles))


def installed(revision="head"):
    dsn = fresh(A, closed=False)
    upgrade(dsn, revision)
    run(dsn, f"DO $$BEGIN EXECUTE format('GRANT CREATE ON DATABASE %I TO {OPERATOR}',current_database()); END$$")
    if revision == "head":
        call(dsn, install, OPERATOR)
    else:
        released_0090.install(dsn, OPERATOR)  # the installer that served these revisions
    return dsn


def copy_of(archive):
    """An installed database in its own right, restored from an archive."""
    dsn = fresh(A)
    restore(dsn, archive)
    call(dsn, tool.rebind, OPERATOR)
    return dsn


def forget_later_objects(dsn):
    """The state of an installation made before the default privileges existed."""
    for schema in ("inv", "public", "sv_transition"):
        for objects in ("TABLES", "SEQUENCES"):
            run(dsn, f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} REVOKE SELECT ON {objects} FROM {reader(dsn)}")


def catalog(dsn):
    """Every owner, right, role, membership and description a rebind could touch."""
    return [run(dsn, query) for query in (
        "SELECT oid,proowner,proacl::text FROM pg_proc ORDER BY 1",
        "SELECT oid,relowner,relacl::text FROM pg_class ORDER BY 1",
        "SELECT attrelid,attnum,attacl::text FROM pg_attribute WHERE attacl IS NOT NULL ORDER BY 1,2",
        "SELECT oid,nspowner,nspacl::text FROM pg_namespace ORDER BY 1",
        "SELECT defaclrole,defaclnamespace,defaclobjtype,defaclacl::text FROM pg_default_acl ORDER BY 1,2,3",
        "SELECT oid,rolname,rolcanlogin,rolbypassrls,shobj_description(oid,'pg_authid') FROM pg_roles ORDER BY 1",
        "SELECT roleid,member FROM pg_auth_members ORDER BY 1,2",
        "SELECT setdatabase,setrole,setconfig FROM pg_db_role_setting ORDER BY 1,2")]


def finding(dsn):
    return profile_audit.reader_finding(dsn)


@pytest.fixture(scope="module")
def operator_role():
    for server in (A, B):
        run(server, f"CREATE ROLE {OPERATOR} LOGIN NOINHERIT")


@pytest.fixture(scope="module")
def source(operator_role):
    return installed()


@pytest.fixture(scope="module")
def archive(source):
    return dump(source)


@pytest.fixture(scope="module")
def independent(operator_role):
    upgrade(fresh(B, closed=False))
    for name in ("sv_transition_registration_reader", "sv_withdrawal_guard_owner", "sv_founding_target_reader"):
        if not run(B, "SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)):
            run(B, f"CREATE ROLE {name} NOLOGIN NOINHERIT")
    return B


# ---- the reviewed state ------------------------------------------------------------------------

def test_the_reader_baseline_is_the_schema_at_its_revision():
    value = json.loads(tool.READER_BASELINE.read_text(encoding="utf-8"))
    dsn = fresh(A, closed=False)
    upgrade(dsn, value["installedRevision"])
    live = [r[0] for r in run(dsn, """
        SELECT n.nspname||'.'||c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('inv','public') AND c.relkind IN ('r','p','v','m','f','S') AND NOT c.relispartition
        ORDER BY 1""")]
    print("ONLY LIVE", json.dumps(sorted(set(live) - set(value["relations"]))))
    print("ONLY PINNED", json.dumps(sorted(set(value["relations"]) - set(live))))
    assert sorted(live) == value["relations"]


RELATIONS = """SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE ' ELSE 'TABLE ' END||n.nspname||'.'||c.relname
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 WHERE n.nspname IN ('inv','public') AND c.relkind IN ('r','p','v','m','f','S')"""


# The installer refuses a cluster whose verification role an earlier installation still uses, so
# this historical installation comes before the shared source and leaves no database behind.
@pytest.fixture
def own_databases():
    listed = "SELECT datname::text FROM pg_database WHERE datname LIKE 'repair\\_%'"
    before = set(run(A, listed))
    yield
    for (name,) in set(run(A, listed)) - before:
        run(A, f"DROP DATABASE {name} WITH (FORCE)")


@pytest.mark.parametrize("installation", ["current", "before the default privileges"])
def test_later_migrations_keep_the_installation_restorable(operator_role, installation, own_databases):
    # 0075 is the oldest revision that can be installed on. Its policy is the one released with that
    # migration (b5ecba28), never inferred from the observed DB.
    source = installed("0075_long_running_executions")
    assert run(source, "SELECT version_num FROM alembic_version") == [("0075_long_running_executions",)]
    assert finding(source)["problems"] == []
    dsn = copy_of(dump(source))  # public rebind, without a policy override
    assert finding(dsn)["problems"] == []
    baseline = json.loads(Path(__file__).with_name("definer-policy-0075.json").read_text(encoding="utf-8"))
    assert tool.catalogue_hash({name: [spec["definitionSHA256"], sorted(spec["executeRoles"])]
                                for name, spec in baseline["functions"].items()}) == (
        "bfc22acf568e4eaf65b13a6450a1a10ac6c2911bfefb98f68b7f39d44eb96ae2")
    result = drill._definer_verdict(dsn, "transition", OPERATOR, rebound=True)
    assert result["status"] == "matches_reviewed_policy" and result["renewalProfile"] == "pre-0090"
    assert drill._definer_verdict(dsn, "transition", OPERATOR)["status"] == "requires_review"
    assert any(item["problems"] == ["renewal_tables_missing"]
               for item in profile_audit.audit_declared(dsn, "transition", OPERATOR))
    run(dsn, "ALTER DATABASE %s CONNECTION LIMIT -1" % name_of(dsn))
    legacy = installation != "current"
    if legacy:
        forget_later_objects(dsn)
    known = set(run(dsn, RELATIONS))
    # The ledger of these releases belongs to revisions up to 0090; 0091 needs its own installer.
    upgrade(dsn, tool.REV90)
    assert run(dsn, "SELECT version_num FROM alembic_version") == [(tool.REV90,)]

    created = {name for (name,) in set(run(dsn, RELATIONS)) - known}
    print(run(dsn, "SELECT version_num FROM alembic_version"), sorted(created))
    assert {"TABLE inv.node_renewal_scopes", "TABLE inv.node_renewal_fences", "TABLE inv.node_renewal_checks",
            "TABLE inv.renewal_stop_events",
            "SEQUENCE inv.operator_quarantine_clock_us"} <= created
    target = fresh(A)
    if not legacy:
        assert finding(dsn)["problems"] == []
        restore(target, dump(dsn))
        assert call(target, tool.rebind, OPERATOR) == oid(target)
    else:
        assert created <= set(finding(dsn)["missing"])
        restore(target, dump(dsn))
        with pytest.raises(tool.ReaderAccessMissing) as refused:
            call(target, tool.rebind, OPERATOR)
        assert created <= set(refused.value.missing)
        names, digest = call(target, tool.list_new_table_rights, OPERATOR)
        assert names == refused.value.missing and created <= set(names)
        assert digest == tool.confirmation(oid(dsn), names)
        wrong = ("0" if digest[0] != "0" else "1") + digest[1:]
        with pytest.raises(ValueError, match="list to fill differs"):
            call(target, tool.rebind_filling_new_tables, OPERATOR, wrong)
        assert call(target, tool.list_new_table_rights, OPERATOR) == (names, digest)
        number, filled = call(target, tool.rebind_filling_new_tables, OPERATOR, digest)
        assert names == filled
        assert number == oid(target) and filled == refused.value.missing
        assert {name for name in filled if not name.startswith("DEFAULT ")} == created
        # The source is repaired in place and its next archive needs no option.
        call(dsn, sync_reader_access, OPERATOR)
        again = fresh(A)
        restore(again, dump(dsn))
        assert call(again, tool.rebind, OPERATOR) == oid(again)
    assert finding(target)["problems"] == []
    # The migration created the tables. The optional extension has not yet been installed.
    result = drill._definer_verdict(target, "transition", OPERATOR, rebound=True)
    assert result["status"] == "matches_reviewed_policy" and result["renewalProfile"] == "migration-only"
    assert drill._definer_verdict(target, "transition", OPERATOR)["status"] == "requires_review"


def test_public_rebind_0089_and_mixed_restore(operator_role, own_databases):
    source = installed("0089_project_authority")
    target = fresh(A)
    restore(target, dump(source))
    details = conninfo_to_dict(target)
    env = dict(os.environ, **{"PG" + ("DATABASE" if k == "dbname" else k.upper()): str(v)
                              for k, v in details.items()})
    cmd = [sys.executable, str(Path(tool.__file__).with_name("install_transition_guards.py")),
           "rebind", "--ledger-owner", OPERATOR]

    def invoke():
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)

    for revision, reason in (("0090_renewal_survivors", "missing 0090 tables"),
                             ("0075_long_running_executions", "restored migration schema differs"),
                             ("0088_account_only", "unsupported restore revision 0088")):
        run(target, "UPDATE alembic_version SET version_num=%s", (revision,))
        before = catalog(target), scoped(A)
        refused = invoke()
        assert refused.returncode == 1 and refused.stderr.strip() == f"Transition installation refused ({reason})."
        assert before == (catalog(target), scoped(A))
    run(target, "UPDATE alembic_version SET version_num='0089_project_authority'")
    run(target, "CREATE TABLE inv.renewal_departures(id int)")
    with pytest.raises(ValueError, match="unexpected 0090 objects"):
        call(target, tool.rebind, OPERATOR)
    run(target, "DROP TABLE inv.renewal_departures")
    result = invoke()
    assert result.returncode == 0, result.stderr
    checked = drill._definer_verdict(target, "transition", OPERATOR, rebound=True)
    assert checked["status"] == "matches_reviewed_policy" and checked["restoreRevision"] == tool.REV89
    assert run(target, "SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE "
                       "oid='sv_transition.approved_kill(uuid,uuid)'::regprocedure") == [("sv_kill_proof_" + str(oid(target)),)]


def test_a_0074_database_is_migrated_before_the_installation(operator_role, monkeypatch, own_databases):
    """The installer refuses the older schema and leaves nothing; after the upgrade it installs."""
    dsn = fresh(A, closed=False)
    upgrade(dsn, "0074_device_withdrawal")
    with monkeypatch.context() as old:
        # The exact 0336032f policy.
        old.setattr(base_audit, "POLICY_PATH", Path(__file__).with_name("definer-policy-0074.json"))
        old.setattr(base_audit, "path_is_fixed", lambda config: True)
        assert [f for f in base_audit.audit(dsn) if f["problems"]
                and f["problems"] != ["temporary_right_granted_to_public"]] == []
    run(dsn, f"GRANT CREATE ON DATABASE {name_of(dsn)} TO {OPERATOR}")
    before = catalog(dsn)
    with pytest.raises(ValueError, match="install migration 0091 first"):
        call(dsn, install, OPERATOR)
    with pytest.raises(AssertionError, match="older than 0075"):
        released_0090.install(dsn, OPERATOR)
    assert catalog(dsn) == before
    upgrade(dsn)
    call(dsn, install, OPERATOR)
    assert finding(dsn)["problems"] == []
    assert drill._definer_verdict(dsn, "transition", OPERATOR)["status"] == "matches_reviewed_policy"


def test_a_restore_loses_the_default_temporary_right_and_reports_any_other(archive):
    held = "SELECT datacl::text FROM pg_database WHERE datname=current_database()"
    everybody = ("SELECT EXISTS (SELECT FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a "
                 "WHERE d.datname=current_database() AND a.grantee=0 AND a.privilege_type='TEMPORARY')")
    target = fresh(A)
    restore(target, archive)
    assert run(target, everybody) == [(True,)]
    run(target, f"GRANT TEMPORARY ON DATABASE {name_of(target)} TO {OPERATOR}")
    before = run(target, held)
    with pytest.raises(ValueError, match="restored transition profile differs"):
        call(target, tool.rebind, OPERATOR)
    assert run(target, held) == before
    # The person who granted it takes it back; the tool never does.
    run(target, f"REVOKE TEMPORARY ON DATABASE {name_of(target)} FROM {OPERATOR}")
    assert call(target, tool.rebind, OPERATOR) == oid(target)
    assert run(target, everybody) == [(False,)]


OWNERS = """SELECT p.proname::text, regexp_replace(pg_get_userbyid(p.proowner),'[0-9]+$','') FROM pg_proc p
 WHERE pronamespace='sv_transition'::regnamespace
   AND proname IN ('approved_kill','overlap_now','overlap_attempt_fence','overlap_lock_fleet','overlap_require_idle') ORDER BY 1"""


@pytest.mark.parametrize("cluster", ["same", "independent"])
def test_an_installation_with_overlap_is_restored_to_its_own_owners(source, archive, independent, cluster):
    target = fresh(A if cluster == "same" else independent)
    call(target, tool.prepare_archive_roles, oid(source))
    restore(target, archive)
    if cluster == "same":  # Independent clusters can reuse the source OID for a placeholder.
        assert not run(target, "SELECT FROM pg_roles WHERE rolname=%s", (reader(target),))
        assert finding(target) == {"function": "<transition backup reader>",
                                   "problems": ["transition_reader_role_missing"], "missing": []}
    assert call(target, tool.rebind, OPERATOR) == oid(target)
    assert run(target, "SELECT 1 FROM pg_roles WHERE rolname=%s", (reader(target),)) == [(1,)]
    assert finding(target) == {"function": "<transition backup reader>", "problems": [], "missing": []}
    assert run(target, OWNERS) == run(source, OWNERS) == [
        ("approved_kill", "sv_kill_proof_"), ("overlap_attempt_fence", "sv_overlap_fence_"),
        ("overlap_lock_fleet", "sv_overlap_fleet_"), ("overlap_now", "sv_overlap_clock_"),
        ("overlap_require_idle", "sv_overlap_fleet_")]
    own = str(oid(target))
    assert all(owner.endswith("_" + own) for (owner,) in run(target, """
        SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE pronamespace='sv_transition'::regnamespace
          AND proname IN ('approved_kill','overlap_now','overlap_attempt_fence','overlap_lock_fleet','overlap_require_idle')"""))
    with psycopg.connect(target) as a, psycopg.connect(source) as b:
        for prefix in tool.ALL_PREFIXES:
            def rights(conn, number):
                return {tuple(re.sub(r"^(sv_(?:overlap_\w+|kill_proof)_)\d+$", r"\1", v) if isinstance(v, str) else v for v in row)
                        for row in tool.acl(conn, prefix + str(number))}
            assert rights(a, oid(target)) == rights(b, oid(source)), prefix
        # The routines work under their new owners.
        a.execute(sql.SQL("SET ROLE {}").format(sql.Identifier("sv_overlap_operator_" + own)))
        assert a.execute("SELECT sv_transition.overlap_now()").fetchone()[0]
    assert finding(target)["problems"] == []


# ---- 1. tables created after the installation -----------------------------------------------------

def test_the_periodic_check_and_the_check_before_a_dump_find_a_missing_grant(source, archive, monkeypatch):
    dsn = copy_of(archive)
    run(dsn, "ALTER DATABASE %s CONNECTION LIMIT -1" % name_of(dsn))
    assert finding(dsn)["problems"] == []
    assert drill._definer_verdict(dsn, "transition", OPERATOR)["status"] == "matches_reviewed_policy"
    forget_later_objects(dsn)
    run(dsn, "CREATE TABLE inv.repair_later(id bigint GENERATED ALWAYS AS IDENTITY)")
    found = finding(dsn)
    assert found["problems"] == ["transition_reader_access_missing"]
    assert set(found["missing"]) == {"TABLE inv.repair_later", "SEQUENCE inv.repair_later_id_seq", *(
        f"DEFAULT {schema}.{kind}" for schema in ("inv", "public", "sv_transition") for kind in "rS")}
    assert drill._definer_verdict(dsn, "transition", OPERATOR)["status"] == "requires_review"
    dumped = []
    monkeypatch.setattr(drill.Postgres, "run", lambda *a, **k: dumped.append(a))
    before = scoped(A)
    with pytest.raises(ValueError, match="source transition profile"):
        drill.rehearse(arguments(dsn, A))
    assert not dumped and scoped(A) == before
    assert set(call(dsn, sync_reader_access, OPERATOR)) == set(found["missing"])
    assert finding(dsn)["problems"] == [] and call(dsn, sync_reader_access, OPERATOR) == []
    assert drill._definer_verdict(dsn, "transition", OPERATOR)["status"] == "matches_reviewed_policy"


def test_the_later_grant_is_select_for_the_reader_only(archive):
    dsn = copy_of(archive)
    run(dsn, "CREATE TABLE inv.repair_later(id int)")
    rows = run(dsn, """SELECT pg_get_userbyid(a.grantee),a.privilege_type,a.is_grantable FROM pg_class c
        CROSS JOIN LATERAL aclexplode(c.relacl) a WHERE c.oid='inv.repair_later'::regclass AND a.grantee<>c.relowner""")
    assert rows == [(reader(dsn), "SELECT", False)]
    assert run(dsn, "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member "
                    "WHERE r.rolname=%s", (reader(dsn),)) == [(0,)]


def test_sync_refuses_another_operator(source):
    with pytest.raises(Exception, match="INSTALLATION_OPERATOR"):
        call(source, sync_reader_access, "postgres")


@pytest.mark.parametrize("grant,undo", [
    ("GRANT {read} TO " + OPERATOR, "REVOKE {read} FROM " + OPERATOR),
    ("GRANT {read} TO {login} WITH INHERIT TRUE", "GRANT {read} TO {login} WITH INHERIT FALSE"),
    ("GRANT pg_monitor TO {read}", "REVOKE pg_monitor FROM {read}"),
])
def test_sync_refuses_a_reader_with_another_membership(archive, grant, undo):
    dsn = copy_of(archive)
    forget_later_objects(dsn)
    names = {"read": reader(dsn), "login": reader(dsn).replace("_read_", "_login_")}
    run(A, grant.format(**names))
    try:
        before = finding(dsn)["missing"]
        with pytest.raises(Exception, match="READER_MEMBERSHIP"):
            call(dsn, sync_reader_access, OPERATOR)
        assert before and finding(dsn)["missing"] == before
    finally:
        run(A, undo.format(**names))
    assert call(dsn, sync_reader_access, OPERATOR) == before


@pytest.mark.parametrize("overlap", [True, False], ids=["with overlap", "without overlap"])
def test_a_restored_installation_older_than_0075_is_refused_unchanged(archive, overlap):
    target = fresh(A)
    restore(target, archive)
    run(target, "DROP TABLE inv.execution_sessions CASCADE")
    run(target, "UPDATE alembic_version SET version_num='0074_device_withdrawal'")
    if not overlap:
        run(target, "DROP TABLE sv_transition.overlap_attempts CASCADE")
    before = catalog(target), scoped(A)
    for step in (tool.rebind, tool.list_new_table_rights,
                 lambda c, operator: tool.rebind_filling_new_tables(c, operator, "0" * 64)):
        with pytest.raises(ValueError, match="older than 0075"):
            call(target, step, OPERATOR)
        assert (catalog(target), scoped(A)) == before
    run(A, f"DROP DATABASE {name_of(target)} WITH (FORCE)")


# ---- the explicit choice for an existing archive -------------------------------------------------

@pytest.fixture(scope="module")
def gap(archive):
    dsn = copy_of(archive)
    forget_later_objects(dsn)
    parent = run(dsn, "SELECT inhparent::regclass::text FROM pg_inherits i JOIN pg_class c ON c.oid=inhparent "
                      "WHERE c.relkind='p' LIMIT 1")[0][0]
    run(dsn, "CREATE TABLE inv.repair_later(id int)")
    run(dsn, f"CREATE TABLE repair_partition PARTITION OF {parent} FOR VALUES FROM ('2031-01-01') TO ('2031-02-01')")
    return dsn, dump(dsn)


def test_only_the_explicit_choice_fills_and_records_the_new_tables(gap):
    dsn, archived = gap
    target = fresh(A)
    restore(target, archived)
    before = scoped(A)
    with pytest.raises(tool.ReaderAccessMissing) as refused:
        call(target, tool.rebind, OPERATOR)
    assert scoped(A) == before
    # The first step runs every check and leaves no trace.
    state = catalog(target)
    names, digest = call(target, tool.list_new_table_rights, OPERATOR)
    assert names == refused.value.missing and catalog(target) == state
    assert call(target, tool.list_new_table_rights, OPERATOR) == (names, digest)
    for wrong in (None, "", "yes", "0" * 64, digest.upper()):
        with pytest.raises(ValueError):
            call(target, tool.rebind_filling_new_tables, OPERATOR, wrong)
        assert catalog(target) == state
    number, filled = call(target, tool.rebind_filling_new_tables, OPERATOR, digest)
    assert filled == names
    assert {n for n in filled if not n.startswith("DEFAULT ")} == {
        "TABLE inv.repair_later", "TABLE public.repair_partition"}
    record = run(target, "SELECT shobj_description(oid,'pg_authid') FROM pg_roles WHERE rolname=%s", (reader(target),))
    assert record == [(f"sv_restore filled reader rights from source {oid(dsn)}, confirmed as {digest}: "
                       f"{json.dumps(filled)}",)]
    assert call(target, tool.rebind, OPERATOR) == number
    with pytest.raises(ValueError, match="already rebound"):
        call(target, tool.rebind_filling_new_tables, OPERATOR, digest)


@pytest.mark.parametrize("change", [
    "CREATE TABLE inv.repair_second(id int)",
    "DROP TABLE inv.repair_later",
    "GRANT SELECT ON repair_partition TO {read}",
    "ALTER TABLE inv.repair_later RENAME TO repair_renamed",
])
def test_a_list_that_changed_after_the_confirmation_is_refused(gap, change):
    dsn, archived = gap
    target = fresh(A)
    restore(target, archived)
    names, digest = call(target, tool.list_new_table_rights, OPERATOR)
    run(target, change.format(read=reader(dsn)))
    state = catalog(target)
    with pytest.raises(ValueError, match="differs from the confirmed"):
        call(target, tool.rebind_filling_new_tables, OPERATOR, digest)
    assert catalog(target) == state
    again, other = call(target, tool.list_new_table_rights, OPERATOR)
    assert again != names and other != digest
    assert call(target, tool.rebind_filling_new_tables, OPERATOR, other)[1] == again


def test_a_complete_archive_has_nothing_to_confirm(archive):
    target = fresh(A)
    restore(target, archive)
    state = catalog(target)
    names, digest = call(target, tool.list_new_table_rights, OPERATOR)
    assert names == [] and catalog(target) == state
    with pytest.raises(ValueError, match="differs from the confirmed"):
        call(target, tool.rebind_filling_new_tables, OPERATOR, digest)
    assert call(target, tool.rebind, OPERATOR) == oid(target)


def test_the_two_steps_on_the_command_line(gap):
    target = fresh(A)
    restore(target, gap[1])
    detail = conninfo_to_dict(target)
    env = dict(os.environ, PGHOST=detail["host"], PGPORT=detail["port"], PGUSER=detail["user"],
               PGPASSWORD=detail["password"], PGDATABASE=detail["dbname"])

    def step(*options):
        return subprocess.run([sys.executable, str(Path(tool.__file__).with_name("install_transition_guards.py")),
                               "rebind", "--ledger-owner", OPERATOR, *options], env=env, capture_output=True, text=True)
    plain = step()
    assert plain.returncode == 1 and "TABLE inv.repair_later" in plain.stderr
    listed = json.loads(step("--list-new-table-select").stdout)
    assert step("--fill-new-table-select", "0" * 64).returncode == 1
    done = step("--fill-new-table-select", listed["sha256"])
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"databaseOid": oid(target), "readerFilled": listed["readerWouldBeFilled"]}


@pytest.mark.parametrize("change", [
    "REVOKE SELECT ON inv.nodes FROM {read}",
    "REVOKE SELECT ON sv_transition.operations FROM {read}",
    "REVOKE USAGE ON SCHEMA inv FROM {read}",
    "GRANT UPDATE ON inv.repair_later TO {read}",
    "GRANT SELECT(id) ON inv.repair_later TO {read}",
    "GRANT SELECT ON inv.repair_later TO {kill}",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA inv GRANT SELECT ON TABLES TO {read}",
    "ALTER FUNCTION sv_transition.overlap_now() OWNER TO CURRENT_USER",
    "GRANT EXECUTE ON FUNCTION sv_transition.overlap_now() TO PUBLIC",
    "REVOKE SELECT ON SEQUENCE sv_transition.overlap_clock_us FROM {clock}",
    "CREATE SCHEMA repair_other",
    "CREATE VIEW inv.repair_view AS SELECT 1 AS id",
    "CREATE MATERIALIZED VIEW inv.repair_view AS SELECT 1 AS id",
])
def test_any_other_difference_is_refused_with_the_choice_too(gap, change):
    dsn, archived = gap
    number = oid(dsn)
    target = fresh(A)
    restore(target, archived)
    run(target, change.format(read=reader(dsn), kill=f"sv_kill_proof_{number}", clock=f"sv_overlap_clock_{number}"))
    before = scoped(A)
    known = sorted({"TABLE inv.repair_later", "TABLE public.repair_partition", *(
        f"DEFAULT {schema}.{kind}" for schema in ("inv", "public", "sv_transition") for kind in "rS")})
    for function, *more in ((tool.rebind,), (tool.list_new_table_rights,),
                            (tool.rebind_filling_new_tables, tool.confirmation(number, known))):
        with pytest.raises((ValueError, psycopg.Error)) as refused:
            call(target, function, OPERATOR, *more)
        assert not isinstance(refused.value, tool.ReaderAccessMissing), refused.value.missing
    assert scoped(A) == before


# ---- 2. retry on a fresh target --------------------------------------------------------------------

@pytest.fixture
def abandoned(source, archive, independent):
    """Placeholders whose failed target has been dropped."""
    known = scoped(B)
    first = fresh(B)
    call(first, tool.prepare_archive_roles, oid(source))
    with pytest.raises(subprocess.CalledProcessError):
        restore(first, archive[: len(archive) // 2])
    yield first
    if run(B, "SELECT 1 FROM pg_database WHERE datname=%s", (name_of(first),)):
        run(B, f"DROP DATABASE {name_of(first)}")
    for name in {n for n in scoped(B) - known if n.endswith("_" + str(oid(source)))}:
        run(B, f"DROP ROLE {name}")


def test_placeholders_of_a_dropped_target_are_replaced(source, archive, abandoned):
    run(B, f"DROP DATABASE {name_of(abandoned)}")
    old = call(B, tool.scoped_roles)
    second = fresh(B)
    call(second, tool.prepare_archive_roles, oid(source))
    new = call(B, tool.scoped_roles)
    assert set(new) == set(old) and not {o for o, _ in new.values()} & {
        o for o, number in old.values() if number == oid(source)}
    restore(second, archive)
    assert call(second, tool.rebind, OPERATOR) == oid(second)
    assert not [n for n in scoped(B) if n.endswith("_" + str(oid(source)))]


@pytest.mark.parametrize("change", [
    "COMMENT ON ROLE {role} IS NULL",
    "COMMENT ON ROLE {role} IS 'sv_restore placeholder role 1 for source {source} target 1'",
    "ALTER ROLE {role} LOGIN",
    "ALTER ROLE {role} BYPASSRLS",
    "GRANT {role} TO " + OPERATOR,
    "GRANT CONNECT ON DATABASE postgres TO {role}",
    "DROP ROLE {role}; CREATE ROLE {role} NOLOGIN NOINHERIT",
])
def test_a_leftover_role_of_uncertain_origin_is_refused(source, abandoned, change):
    run(B, f"DROP DATABASE {name_of(abandoned)}")
    role = reader(source)
    for part in change.format(role=role, source=oid(source)).split("; "):
        run(B, part)
    before = call(B, tool.scoped_roles)
    second = fresh(B)
    try:
        with pytest.raises((ValueError, psycopg.Error)):
            call(second, tool.prepare_archive_roles, oid(source))
        assert call(B, tool.scoped_roles) == before
    finally:
        if "CONNECT" in change:
            run(B, f"REVOKE CONNECT ON DATABASE postgres FROM {role}")


def test_placeholders_of_a_target_that_still_exists_are_refused(source, abandoned):
    before = call(B, tool.scoped_roles)
    with pytest.raises(ValueError, match="still exists|no longer inert"):
        call(fresh(B), tool.prepare_archive_roles, oid(source))
    assert call(B, tool.scoped_roles) == before


# ---- 3. rehearsal roles -----------------------------------------------------------------------------

def arguments(source, admin, **changes):
    return Namespace(**{**dict(
        source=source, admin=admin, container_dsn=None, from_backup=None, save_backup=None, app_role="inv_app",
        kernel_role="inv_kernel", keep=False, backup_taken_at="2026-01-01T00:00:00+00:00",
        definer_profile="transition", transition_operator=OPERATOR, docker=None), **changes})


BYPASS = "SELECT rolname::text FROM pg_roles WHERE rolbypassrls ORDER BY 1"


@pytest.mark.parametrize("server", [A, B], ids=["source cluster", "independent cluster"])
@pytest.mark.parametrize("failure", [None, "truncated archive", "rebind", "exception"])
def test_a_rehearsal_removes_its_own_roles_and_only_those(
    source, archive, independent, tmp_path, monkeypatch, server, failure
):
    if server == B:
        # A later migration test may have added a global product role to the source cluster only.
        for (role,) in run(A, "SELECT rolname::text FROM pg_roles WHERE rolname LIKE 'inv%'"):
            if not run(B, "SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)):
                run(B, f"CREATE ROLE {role} NOLOGIN NOINHERIT")
    orphan = "sv_cutover_read_4294967001"
    run(server, f"CREATE ROLE {orphan} NOLOGIN NOINHERIT BYPASSRLS")
    try:
        before, bypass = call(server, tool.scoped_roles), run(server, BYPASS)
        changes = {}
        if failure == "truncated archive":
            path = tmp_path / "half.dump"
            path.write_bytes(archive[: len(archive) // 2])
            changes["from_backup"] = str(path)
        elif failure == "rebind":
            def broken(*args):
                raise ValueError("injected")
            monkeypatch.setattr(tool, "assert_access", broken)
        elif failure == "exception":
            def stop(*args):
                raise KeyboardInterrupt
            monkeypatch.setattr(drill, "_service_resumption", stop)
        if failure == "exception":
            with pytest.raises(KeyboardInterrupt):
                drill.rehearse(arguments(source, server, **changes))
        else:
            report = drill.rehearse(arguments(source, server, **changes))
            print({k: report.get(k) for k in ("restoreExitCode", "transitionRebound", "integrityVerified",
                                              "authorisationChanged", "rehearsalRolesRemoved")})
            assert report["transitionRebound"] is (failure is None)
            assert {"role": orphan, "canLogin": False, "bypassRLS": True, "restorePlaceholder": False} \
                in report["leftoverRoles"]
        assert call(server, tool.scoped_roles) == before
        assert run(server, BYPASS) == bypass
        assert not run(server, "SELECT 1 FROM pg_database WHERE datname LIKE 'inv_drill%'")
    finally:
        run(server, f"DROP ROLE {orphan}")


@pytest.mark.parametrize("change", ["planted", "replaced", "renamed", "member", "used elsewhere"])
@pytest.mark.parametrize("server", [A, B], ids=["rebound roles", "placeholders"])
def test_a_rehearsal_refuses_all_cleanup_when_a_role_is_not_provably_its_own(
    source, independent, monkeypatch, server, change
):
    """Another administrator acts between the last step of the rehearsal and its cleanup."""
    before = call(server, tool.scoped_roles)
    original, seen = tool.drop_rehearsal_roles, {}
    if server == B:
        def broken(*args):
            raise ValueError("injected")
        monkeypatch.setattr(tool, "assert_access", broken)

    def interfere(conn, target, created):
        present = call(server, tool.scoped_roles)
        role = next(n for n in sorted(created) if n in present and n.startswith("sv_overlap_clock_"))
        seen.update(role=role, target=target)
        if change == "planted":
            seen["planted"] = f"sv_overlap_clock_{target}" if server == B else f"sv_cutover_read_{oid(source)}9"
            run(server, f"CREATE ROLE {seen['planted']} NOLOGIN NOINHERIT")
        elif change == "replaced":
            run(server, f"DROP ROLE {role}")
            run(server, f"CREATE ROLE {role} NOLOGIN NOINHERIT")
        elif change == "renamed":
            run(server, f"ALTER ROLE {role} RENAME TO repair_renamed_role")
        elif change == "member":
            run(server, f"GRANT {role} TO {OPERATOR}")
        else:
            run(server, f"GRANT CONNECT ON DATABASE postgres TO {role}")
        seen["roles"] = run(server, "SELECT oid,rolname::text FROM pg_roles ORDER BY 1")
        result = original(conn, target, created)
        seen["after"] = run(server, "SELECT oid,rolname::text FROM pg_roles ORDER BY 1")
        return result

    monkeypatch.setattr(tool, "drop_rehearsal_roles", interfere)
    try:
        report = drill.rehearse(arguments(source, server))
        print(report["rehearsalRolesRemoved"], report["rehearsalCleanupProblems"])
        listed = {row["role"] for row in report["leftoverRoles"]}
        if change == "planted":
            # Its own roles go; the foreign role with a matching name stays and is reported.
            assert report["rehearsalCleanupProblems"] == [] and report["rehearsalRolesRemoved"]
            assert seen["planted"] in listed and seen["planted"] in call(server, tool.scoped_roles)
        else:
            assert report["rehearsalRolesRemoved"] == [] and seen["after"] == seen["roles"]
            assert any((seen["role"] if change != "renamed" else "repair_renamed_role") in p
                       for p in report["rehearsalCleanupProblems"])
            assert drill._passed(report) is False
            assert any(n.startswith("sv_cutover_read_") for n in listed - set(before))
    finally:
        role = seen.get("role")
        if change == "used elsewhere" and role:
            run(server, f"REVOKE CONNECT ON DATABASE postgres FROM {role}")
        for name in [*(set(call(server, tool.scoped_roles)) - set(before)), "repair_renamed_role"]:
            run(server, f"DROP ROLE IF EXISTS {name}")


def listed(server, kept=False):
    return call(server, tool.list_rehearsals, kept=kept)


@pytest.mark.parametrize("server,failure", [(A, False), (B, False), (B, True)],
                         ids=["rebound", "rebound elsewhere", "placeholders"])
def test_a_kept_rehearsal_is_not_abandoned(source, independent, monkeypatch, server, failure):
    before, abandoned, kept = call(server, tool.scoped_roles), listed(server), listed(server, kept=True)
    if failure:
        def broken(*args):
            raise ValueError("injected")
        monkeypatch.setattr(tool, "assert_access", broken)
    report = drill.rehearse(arguments(source, server, keep=True))
    (found,) = [row for row in listed(server, kept=True) if row not in kept]
    assert found["database"] == report["keptDatabase"] and listed(server) == abandoned
    assert set(found["roles"]) == set(call(server, tool.scoped_roles)) - set(before)
    number, state = found["targetOid"], catalog(server)
    with pytest.raises(ValueError, match="kept on request"):
        call(server, tool.reclaim_rehearsal, number)
    assert catalog(server) == state
    # Its roles still say so after somebody dropped the database by hand.
    run(server, f"DROP DATABASE {found['database']}")
    assert listed(server) == abandoned
    with pytest.raises(ValueError, match="kept on request"):
        call(server, tool.reclaim_rehearsal, number)
    removed, problems = call(server, tool.reclaim_rehearsal, number, kept=True)
    assert set(removed) == set(found["roles"]) and problems == []
    assert call(server, tool.scoped_roles) == before and listed(server, kept=True) == kept


def test_neither_a_name_nor_a_restore_is_taken_for_a_rehearsal(source, abandoned):
    name = "inv_drill_" + uuid4().hex
    run(B, f"CREATE DATABASE {name} CONNECTION LIMIT 0")
    try:
        # A closed database with a matching name, and the placeholders of a failed real restore,
        # both while their target exists and after it was dropped.
        restored = oid(abandoned)
        lookalike = run(B, "SELECT oid FROM pg_database WHERE datname=%s", (name,))[0][0]
        for step in range(2):
            state, roles = run(B, "SELECT oid,datname FROM pg_database ORDER BY 1"), call(B, tool.scoped_roles)
            assert not {row["targetOid"] for row in listed(B) + listed(B, kept=True)} & {lookalike, restored}
            for number in (lookalike, restored):
                for kept in (False, True):
                    with pytest.raises(ValueError, match="no such rehearsal"):
                        call(B, tool.reclaim_rehearsal, number, kept=kept)
            assert run(B, "SELECT oid,datname FROM pg_database ORDER BY 1") == state
            assert call(B, tool.scoped_roles) == roles
            if not step:
                run(B, f"DROP DATABASE {name_of(abandoned)}")
    finally:
        run(B, f"DROP DATABASE {name}")


KILLED = """
import json, os, sys
from argparse import Namespace
import node_restore_rebind as tool, recovery_drill as drill
owner, name = {"tool": tool, "drill": drill}[sys.argv[2]], sys.argv[3]
setattr(owner, name, lambda *a, **k: os._exit(9))
drill.rehearse(Namespace(**json.loads(sys.argv[1])))
"""


@pytest.mark.parametrize("server,step", [
    (A, ("drill", "_service_resumption")), (B, ("drill", "_service_resumption")), (B, ("tool", "rebind")),
], ids=["rebound", "rebound elsewhere", "placeholders"])
def test_a_killed_rehearsal_is_found_and_removed_by_another_process(source, independent, server, step):
    before, databases = call(server, tool.scoped_roles), run(server, "SELECT oid FROM pg_database ORDER BY 1")
    known, kept = listed(server), listed(server, kept=True)
    code = subprocess.run(
        [sys.executable, "-c", KILLED, json.dumps(vars(arguments(source, server))), *step],
        env={**os.environ, "PYTHONPATH": str(Path(tool.__file__).parent)}).returncode
    assert code == 9
    (found,) = [row for row in listed(server) if row not in known]
    left = {n: v for n, v in call(server, tool.scoped_roles).items() if n not in before}
    assert set(found["roles"]) == set(left) and len(left) == len(tool.ALL_PREFIXES)
    assert re.fullmatch(tool.REHEARSAL_DATABASE, found["database"])
    number = found["targetOid"]

    def refused(match):
        state = catalog(server)
        with pytest.raises(ValueError, match=match):
            call(server, tool.reclaim_rehearsal, number)
        assert catalog(server) == state

    # Running, seen from the same and from another administration database.
    for admin in (server, make_conninfo(server, dbname="template1")):
        with psycopg.connect(admin, autocommit=True) as alive:
            tool.hold_rehearsal(alive, number)
            assert found not in listed(server)
            refused("still running")
    # Another name or an opened database is not a rehearsal.
    run(server, f"ALTER DATABASE {found['database']} RENAME TO repair_not_a_drill")
    refused("not a closed rehearsal")
    run(server, f"ALTER DATABASE repair_not_a_drill RENAME TO {found['database']}")
    run(server, f"ALTER DATABASE {found['database']} CONNECTION LIMIT 5")
    refused("not a closed rehearsal")
    run(server, f"ALTER DATABASE {found['database']} CONNECTION LIMIT 0")

    # A database that lost its record is not one either, even while its roles still have theirs.
    record = tool.rehearsal_database_record(number, False)
    run(server, f"COMMENT ON DATABASE {found['database']} IS NULL")
    refused("not a closed rehearsal")
    run(server, f"COMMENT ON DATABASE {found['database']} IS '{record}'")

    # A foreign use keeps every role; after it is resolved the same step finishes.
    role = next(iter(sorted(left)))
    run(server, f"GRANT CONNECT ON DATABASE postgres TO {role}")
    removed, problems = call(server, tool.reclaim_rehearsal, number)
    assert removed == [] and problems == [f"{role} is still used"]
    assert run(server, "SELECT oid FROM pg_database ORDER BY 1") == databases
    run(server, f"REVOKE CONNECT ON DATABASE postgres FROM {role}")
    parts = conninfo_to_dict(server)
    done = subprocess.run(
        [sys.executable, str(Path(tool.__file__).with_name("install_transition_guards.py")),
         "reclaim-rehearsal", "--target-oid", str(number)], capture_output=True, text=True,
        env={**os.environ, "PGHOST": parts["host"], "PGPORT": str(parts.get("port", 5432)), "PGUSER": parts["user"],
             "PGPASSWORD": parts.get("password", ""), "PGDATABASE": parts["dbname"]})
    assert done.returncode == 0, done.stderr
    assert set(json.loads(done.stdout)["rolesRemoved"]) == set(left)
    assert call(server, tool.scoped_roles) == before and listed(server) == known
    assert listed(server, kept=True) == kept
    with pytest.raises(ValueError, match="no such rehearsal"):
        call(server, tool.reclaim_rehearsal, number)


def test_a_role_without_its_own_record_is_not_reclaimed(source, independent):
    target = 4294967002
    names = [f"sv_cutover_first_{target}", f"sv_cutover_read_{target}"]
    for name in names:
        run(B, f"CREATE ROLE {name} NOLOGIN NOINHERIT")
    try:
        first = run(B, "SELECT oid FROM pg_roles WHERE rolname=%s", (names[0],))[0][0]
        for name in names:  # The second carries a copy of the first one's record.
            run(B, f"COMMENT ON ROLE {name} IS '{tool.REHEARSAL.format(role=first, source=target, target=target)}'")
        assert call(B, tool.reclaim_rehearsal, target) == ([names[0]], [])
        assert names[1] in scoped(B)
    finally:
        for name in names:
            run(B, f"DROP ROLE IF EXISTS {name}")


def test_a_rehearsal_does_not_replace_placeholders_of_an_earlier_restore(source, abandoned):
    run(B, f"DROP DATABASE {name_of(abandoned)}")
    before = call(B, tool.scoped_roles)
    with pytest.raises(ValueError, match="earlier restore"):
        drill.rehearse(arguments(source, B))
    assert call(B, tool.scoped_roles) == before
    listed = {row["role"] for row in call(B, tool.leftover_roles) if row["restorePlaceholder"]}
    assert {n for n in before if n.endswith("_" + str(oid(source)))} <= listed


def test_a_placeholder_named_like_a_database_of_this_cluster_is_still_reported(independent):
    # OIDs repeat between clusters: this source OID is also the OID of a database here.
    number = run(B, "SELECT oid FROM pg_database WHERE datname='postgres'")[0][0]
    target = fresh(B)
    call(target, tool.prepare_archive_roles, number)
    names = {n for n in scoped(B) if n.endswith(f"_{number}")}
    try:
        def listed():
            return {row["role"] for row in call(B, tool.leftover_roles)} & names
        assert len(names) == len(tool.ALL_PREFIXES) and not listed()
        run(B, f"DROP DATABASE {name_of(target)}")
        assert listed() == names
    finally:
        for name in names:
            run(B, f"DROP ROLE {name}")
