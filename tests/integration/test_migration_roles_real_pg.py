"""The role check before an upgrade, against what PostgreSQL really stores."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import check_migration_roles as subject  # noqa: E402

ADMIN = os.environ.get("INV_TEST_ADMIN_DSN")
STATE = ("SELECT rolname::text, rolcanlogin, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolreplication, "
         "rolbypassrls, rolconfig::text FROM pg_roles WHERE rolname=ANY(%s) ORDER BY 1",
         "SELECT roleid, member, grantor, admin_option, inherit_option, set_option FROM pg_auth_members "
         "WHERE roleid=ANY(SELECT oid FROM pg_roles WHERE rolname=ANY(%s)) ORDER BY 1,2,3")


def sqlalchemy_url(dsn):
    if "://" in dsn:
        return re.sub(r"^postgresql://", "postgresql+psycopg://", dsn)
    info = {"password": "", **psycopg.conninfo.conninfo_to_dict(dsn)}
    return "postgresql+psycopg://{user}:{password}@{host}:{port}/{dbname}".format(**info)


@pytest.fixture(scope="module")
def script():
    return subject.rendered("base")


def test_every_role_belongs_to_one_revision(script):
    """The check expects a pending role to be unused, so no later revision may change an earlier role."""
    sections = re.split(r"^-- Running upgrade .*-> (\S+?)$", script, flags=re.M)
    owners = {}
    for revision, text in zip(sections[1::2], sections[2::2]):
        for role in subject.declared_roles(f"-- Running upgrade x -> {revision}\n{text}"):
            owners.setdefault(role, []).append(revision)
    assert set(owners) == set(subject.declared_roles(script))
    assert {role: found for role, found in owners.items() if len(found) != 1} == {}


def test_every_role_statement_in_the_sources_is_rendered(script):
    """A role that a migration creates only when it is connected would be missing from the SQL."""
    sources = [*(ROOT / "migrations/versions").glob("*.py"),
               *(ROOT / "services/control-plane/src/inv/migrations").glob("*.sql")]
    written = sum(len(re.findall(r"\bCREATE\s+(?:ROLE|USER|GROUP)\b", path.read_text(encoding="utf-8")))
                  for path in sources)
    assert written == len(re.findall(r"\bCREATE\s+(?:ROLE|USER|GROUP)\b", script)) > 0


def test_only_pending_revisions_are_checked():
    after_0056 = set(subject.declared_roles(subject.rendered("0056_kernel_cancel_audit_bridge")))
    assert {"inv_slo_reader", "inv_renewal_worker"} <= after_0056
    assert not {"inv_app", "inv_audit_writer", "inv_cancel_bridge_owner"} & after_0056
    head = re.findall(r'"(\d{4}_\w+)"', (ROOT / "tools/definer-policy.json").read_text(encoding="utf-8"))[0]
    assert subject.declared_roles(subject.rendered(head)) == {}


@pytest.mark.parametrize("statement", ["CREATE ROLE %I NOLOGIN", "ALTER ROLE ' || name || ' NOLOGIN", "DROP ROLE inv_app",
                                       'CREATE USER "Mixed" NOLOGIN', "CREATE /* new */ ROLE inv_x NOLOGIN",
                                       "EXECUTE 'CREATE ' || 'ROLE inv_x NOLOGIN'", "EXECUTE statement",
                                       "EXECUTE format('CREATE %s inv_x', kind)", "EXECUTE format('GRANT %I TO inv_x', name)",
                                       "EXECUTE format('ALTER TABLE %I ' || rest, name)", "EXECUTE/**/statement",
                                       "EXECUTE format('ALTER TABLE %I ENABLE; CREATE ' 'ROLE inv_x', name)"])
def test_role_sql_that_cannot_be_read_is_not_a_pass(statement):
    with pytest.raises(subject.Unavailable):
        subject.declared_roles(statement + ";")


@pytest.mark.parametrize("statement", ["EXECUTE format('ALTER TABLE inv.%I ENABLE ROW LEVEL SECURITY',tab)",
                                       "EXECUTE pg_catalog.format('GRANT SELECT ON inv.%I TO inv_kernel', tab)",
                                       "CREATE TRIGGER t BEFORE UPDATE ON x FOR EACH ROW EXECUTE FUNCTION f()",
                                       "GRANT EXECUTE ON FUNCTION f() TO inv_kernel", "SELECT purpose IN ('execute','observe')"])
def test_dynamic_sql_that_names_its_command_is_read(statement):
    assert subject.unreadable(statement + ";") == []


def test_a_reviewed_statement_counts_only_in_its_own_revision(script):
    assert subject.unreadable(script) == []
    revision, statement = sorted(subject.REVIEWED)[0]
    header = "-- Running upgrade 0078_x -> {}\n"
    assert subject.unreadable(header.format(revision) + statement) == []
    assert subject.unreadable(header.format("0099_other") + statement) == [("0099_other", statement)]
    # Every entry is still needed.
    assert all(text in script for _, text in subject.REVIEWED)


@pytest.mark.parametrize(("revision", "statement"), sorted(subject.REVIEWED))
def test_a_reviewed_statement_is_compared_character_by_character(revision, statement):
    header = f"-- Running upgrade 0078_x -> {revision}\n"
    spaces = [at for at, letter in enumerate(statement) if letter == " "]
    assert any(statement[:at].count("'") == 1 for at in spaces)
    for at in spaces:
        for other in (statement[:at] + " " + statement[at:], statement[:at] + "\n" + statement[at + 1:]):
            assert subject.unreadable(header + other) == [(revision, other)]


def test_every_upgrade_tool_calls_the_check():
    """These four build a new server or database for a test; the others upgrade somebody's data."""
    fixtures = {"check_migration_upgrade.py", "check_subject_tenant.py", "collect_container_evidence.py",
                "collect_rls_evidence.py", "node_five_fleet_harness.py", "remote_workspace_entry.py",
                "run_ac11_migration_rehearsal.py", "check_migration_roles.py"}
    runs = re.compile(r"""['"]alembic['"]\s*,\s*(?:['"]-c['"]\s*,[^,]+,\s*)?['"]upgrade['"]""")
    upgrades = {path.name: path.read_text(encoding="utf-8") for path in (ROOT / "tools").glob("*.py")}
    upgrades = {name: text for name, text in upgrades.items() if runs.search(text) and name not in fixtures}
    assert set(upgrades) == {"lan_pilot.py", "rehearse_lan_upgrade.py", "rehearse_independent_restore.py"}
    for name, text in upgrades.items():
        assert 0 < text.find("require_ready(") < runs.search(text).start(), name
        assert "INV_MIGRATION_CHECK_ROLES" in text[:runs.search(text).start()], name


@pytest.fixture
def database():
    name = "roles_" + uuid4().hex
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
        try:
            yield make_conninfo(ADMIN, dbname=name)
        finally:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def named(monkeypatch):
    """A pending migration that creates a role nobody else on this server uses."""
    tag = uuid4().hex
    names = [f"inv_pending_{tag}", f"login_{tag}", f"group_{tag}"]
    monkeypatch.setattr(subject, "rendered", lambda current:
                        f"DO $$ BEGIN CREATE ROLE {names[0]} NOLOGIN NOSUPERUSER\n NOINHERIT NOBYPASSRLS; END $$;")
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {names[1]} LOGIN; CREATE ROLE {names[2]} NOLOGIN")
        yield names
        conn.execute(f"DROP ROLE IF EXISTS {', '.join(names)}")


@pytest.mark.parametrize(("changes", "problem"), [
    ([], None),
    (["GRANT {role} TO {login} WITH INHERIT FALSE, SET FALSE"], "unexpected_member"),
    (["ALTER ROLE {role} LOGIN"], "attributes_differ"),
    (["ALTER ROLE {role} INHERIT"], "attributes_differ"),
    (["ALTER ROLE {role} BYPASSRLS"], "attributes_differ"),
    (["ALTER ROLE {role} SET search_path=public"], "has_own_settings"),
    (["GRANT {group} TO {role}"], "member_of_another_role"),
    (["GRANT {role} TO {login} WITH INHERIT TRUE"], "unexpected_member"),
    (["GRANT {role} TO {login} WITH ADMIN TRUE, INHERIT FALSE"], "unexpected_member"),
    (["GRANT {role} TO {group} WITH INHERIT FALSE"], "unexpected_member"),
    (["CREATE TABLE held(id int)", "ALTER TABLE held OWNER TO {role}"], "owns_objects"),
    (["ALTER DATABASE {db} OWNER TO {role}"], "owns_objects"),
    (["CREATE TABLE held(id int)", "GRANT SELECT ON held TO {role}"], "has_rights"),
    (["CREATE TABLE held(id int)", "GRANT SELECT(id) ON held TO {role}"], "has_rights"),
    (["CREATE TABLE held(id int)", "CREATE POLICY p ON held TO {role} USING(true)"], "has_rights"),
    (["GRANT CONNECT ON DATABASE {db} TO {role}"], "has_rights"),
    (["ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {role}"], "has_rights"),
])
@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_an_existing_role_is_accepted_only_as_the_migration_makes_it(database, named, changes, problem):
    role, login, group = named
    with psycopg.connect(database, autocommit=True) as conn:
        assert subject.check(database)["absent"] == [role]
        conn.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT")
        for change in changes:
            conn.execute(change.format(role=role, login=login, group=group, db=conn.info.dbname))
        before = [conn.execute(query, (named,)).fetchall() for query in STATE]
        # Naming the login does not excuse how it is a member.
        report = subject.check(database, {(role, login), (role, group)})
        found, = report["existing"]
        assert found["problems"] == ([problem] if problem else []) and report["ready"] is (problem is None)
        if problem:
            with pytest.raises(ValueError, match=f"{role}: {problem}"):
                subject.require_ready(database)
        else:
            subject.require_ready(database)
        assert [conn.execute(query, (named,)).fetchall() for query in STATE] == before
        conn.execute(f"ALTER DATABASE {conn.info.dbname} OWNER TO CURRENT_USER; DROP TABLE IF EXISTS held")
        conn.execute(f"DROP OWNED BY {role}")


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_a_member_is_accepted_only_by_name(database, named):
    role, login, group = named
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT; GRANT {role} TO {login} WITH INHERIT FALSE")
    found, = subject.check(database)["existing"]
    assert found["problems"] == ["member_not_named"]
    assert found["members"] == [{"member": login, "login": True, "inherits": False, "admin": False, "set": True}]
    assert subject.check(database, {(role, group), (group, login)})["ready"] is False
    assert subject.check(database, {(role, login)})["ready"] is True
    with pytest.raises(ValueError, match="member_not_named"):
        subject.require_ready(database)


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_alembic_repeats_the_check_in_the_migrating_transaction(database):
    """A role that appears after the first check stops the upgrade and leaves the database as it was."""
    role = "inv_renewal_worker"
    def upgrade(**extra):
        return subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, capture_output=True, text=True,
                              timeout=180, env={**os.environ, "INV_MIGRATION_DSN": sqlalchemy_url(database), **extra})
    aside = "roles_aside_" + uuid4().hex[:12]
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        kept = conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
        if kept:
            conn.execute(f"ALTER ROLE {role} RENAME TO {aside}")
        try:
            subject_ready = subject.check(database)
            assert role in subject_ready["absent"]
            conn.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT CREATEDB")
            done = upgrade(INV_MIGRATION_CHECK_ROLES="1")
            assert done.returncode != 0 and f"{role}: attributes_differ" in done.stderr
            with psycopg.connect(database) as there:
                assert there.execute("SELECT to_regclass('public.alembic_version')").fetchone() == (None,)
        finally:
            conn.execute(f"DROP ROLE IF EXISTS {role}")
            if kept:
                conn.execute(f"ALTER ROLE {aside} RENAME TO {role}")


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_the_single_operator_revision_upgrades_with_the_check_on(database):
    """The path the upgrade tools take: 0090 is running and only 0091 is pending."""
    role, aside = "inv_single_approval_owner", "roles_aside_" + uuid4().hex[:12]
    def alembic(*step, **extra):
        done = subprocess.run([sys.executable, "-m", "alembic", *step], cwd=ROOT, capture_output=True, text=True,
                              timeout=180, env={**os.environ, "INV_MIGRATION_DSN": sqlalchemy_url(database), **extra})
        assert done.returncode == 0, done.stderr[-2000:]
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        kept = conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone()
        if kept:
            conn.execute(f"ALTER ROLE {role} RENAME TO {aside}")
        try:
            alembic("upgrade", "0090_renewal_survivors")
            report = subject.check(database)
            assert report["pendingRoles"] == report["absent"] == [role]
            alembic("upgrade", "0091_single_operator_approval", INV_MIGRATION_CHECK_ROLES="1")
            # A downgrade keeps the role without any right, so the same check lets the revision return.
            alembic("downgrade", "0090_renewal_survivors")
            assert [found["problems"] for found in subject.check(database)["existing"]] == [[]]
            alembic("upgrade", "0091_single_operator_approval", INV_MIGRATION_CHECK_ROLES="1")
        finally:
            with psycopg.connect(database, autocommit=True) as there:
                if there.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                    there.execute(f"REASSIGN OWNED BY {role} TO CURRENT_USER; DROP OWNED BY {role}; DROP ROLE {role}")
            if kept:
                conn.execute(f"ALTER ROLE {aside} RENAME TO {role}")


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
@pytest.mark.parametrize(("use", "problem"), [("ALTER TABLE held OWNER TO {role}", "owns_objects"),
                                              ("GRANT SELECT ON held TO {role}", "has_rights")])
def test_use_in_another_database_is_found(database, named, use, problem):
    role = named[0]
    other = "roles_other_" + uuid4().hex
    with psycopg.connect(ADMIN, autocommit=True) as conn:
        conn.execute(f"CREATE ROLE {role} NOLOGIN NOINHERIT")
        conn.execute(f'CREATE DATABASE "{other}"')
        try:
            with psycopg.connect(make_conninfo(ADMIN, dbname=other), autocommit=True) as there:
                there.execute("CREATE TABLE held(id int); " + use.format(role=role))
            found, = subject.check(database)["existing"]
            assert found["problems"] == [problem]
            assert {row["database"] for row in found["used"]} == {other}
        finally:
            conn.execute(f'DROP DATABASE "{other}" WITH (FORCE)')


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_no_role_of_a_migrated_database_is_missing_from_the_list(database, script):
    """However a migration creates a role, giving it a right, a policy or an object is recorded here."""
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True, capture_output=True,
                   timeout=180, env={**os.environ, "INV_MIGRATION_DSN": sqlalchemy_url(database)})
    with psycopg.connect(database) as conn:
        used = {name for (name,) in conn.execute(
            "SELECT DISTINCT r.rolname::text FROM pg_shdepend s JOIN pg_roles r ON r.oid=s.refobjid "
            "WHERE s.refclassid='pg_authid'::regclass AND NOT r.rolsuper "
            "AND s.dbid=(SELECT oid FROM pg_database WHERE datname=current_database())")}
    declared = set(subject.declared_roles(script))
    assert used - declared == set()
    # 0067 took every right of this role back, so nothing in the database refers to it.
    assert declared - used == {"inv_audit_reader"}
    report = subject.check(database)
    assert report["ready"] and report["pendingRoles"] == report["existing"] == []


@pytest.mark.postgres
@pytest.mark.skipif(not ADMIN, reason="requires disposable INV_TEST_ADMIN_DSN")
def test_the_command_reports_what_it_could_not_judge(database):
    def command(*arguments, **environment):
        clean = {k: v for k, v in os.environ.items() if k != "INV_MIGRATION_DSN"}
        done = subprocess.run([sys.executable, str(ROOT / "tools/check_migration_roles.py"), *arguments], check=False,
                              capture_output=True, encoding="utf-8", timeout=120, env={**clean, **environment})
        return done.returncode, json.loads(done.stdout)

    assert command() == (2, {"ready": False, "unavailable": "INV_MIGRATION_DSN is not set"})
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("CREATE TABLE public.alembic_version(version_num text)")
        assert command(INV_MIGRATION_DSN=database)[0] == 2
        assert command("--allow-member", "no-equals-sign", INV_MIGRATION_DSN=database)[1]["unavailable"].startswith("--allow")
        conn.execute("INSERT INTO public.alembic_version VALUES('0999_unknown')")
        code, report = command(INV_MIGRATION_DSN=database)
        assert code == 2 and "rendered" in report["unavailable"]
        conn.execute("UPDATE public.alembic_version SET version_num='0072_slo_reader'")
        code, report = command(INV_MIGRATION_DSN=database)
        assert code == (0 if report["ready"] else 1) and "inv_renewal_worker" in report["pendingRoles"]
