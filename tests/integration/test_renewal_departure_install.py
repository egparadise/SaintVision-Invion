"""Installation, recovery-login and rollback boundaries on a disposable cluster."""
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest

from db_integrity import suspended_triggers
import released_0090
from test_migration_role_guard import isolated_cluster  # noqa: F401

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def postgres_admin_dsn(request, postgres_admin_dsn):
    """Select the PC3 owner before the function-scoped postgres fixture runs."""
    import os
    from psycopg.conninfo import conninfo_to_dict

    admin = postgres_admin_dsn
    if not admin or conninfo_to_dict(admin).get("user") != "postgres":
        # Backend's shared service has a different bootstrap role. Never alter it.
        if not os.environ.get("INV_TEST_ROLE_GUARD_IMAGE"):
            pytest.fail("PC3 restore requires a disposable cluster with the installation owner")
        dedicated = request.getfixturevalue("isolated_cluster")
        assert dedicated and dedicated != admin
        assert conninfo_to_dict(dedicated)["user"] == "postgres"
        return dedicated
    return admin


@pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")
def test_renewal_extension_install_and_empty_rollback(postgres, monkeypatch, tmp_path, env):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import install_renewal_departures as ext
    import install_transition_guards as guards

    operator = "renewal_" + uuid4().hex
    with psycopg.connect(postgres.owner, autocommit=True) as c:
        oid = str(c.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0])
        login = "sv_overlap_operator_" + oid
        with pytest.raises(ValueError, match="missing or mismatched"):
            ext.ready(c)
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
        c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
            sql.Identifier(c.info.dbname), sql.Identifier(operator)))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(operator)))
        guards.install(c, operator)
        import check_transition_definer_profile as profile
        failures = [(r["function"], r["problems"]) for r in profile.audit(postgres.owner, operator=operator)
                    if r["problems"]]
        assert not failures, str(failures)
        ext.install(c)
        ext.install(c)
        ext.ready(c)
        for role in (login, "inv_kernel", "inv_renewal_worker", operator):
            for table in ext.TABLES.split(", "):
                for right in ("SELECT", "UPDATE", "DELETE", "TRUNCATE"):
                    assert c.execute("SELECT has_table_privilege(%s,%s,%s)", (role, table, right)).fetchone() == (
                        role == operator and right == "SELECT",)
                assert not c.execute("SELECT has_any_column_privilege(%s,%s,'UPDATE')", (role, table)).fetchone()[0]
                assert c.execute("SELECT has_any_column_privilege(%s,%s,'INSERT')", (role, table)).fetchone() == (
                    role == operator,)
        assert not c.execute("SELECT has_column_privilege(%s,'inv.renewal_departures','applied_at','INSERT')",
                             (operator,)).fetchone()[0]
        with c.transaction():
            c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(login)))
            tenant = str(uuid4())
            c.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            assert c.execute("SELECT * FROM sv_transition.renewal_departure_read(%s,%s,%s)",
                             (tenant, uuid4(), "a" * 64)).fetchall() == []
            for table in (*ext.TABLES.split(", "), "inv.node_channels", "inv.node_channel_audit"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                    c.execute("SELECT * FROM " + table)
        for table in ext.TABLES.split(", "):
            with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
                c.execute("TRUNCATE " + table + " CASCADE")
        def check_protection():
            with pytest.raises(ValueError):
                ext.ready(c)
            assert any("renewal_protection_differs" in r["problems"]
                       for r in profile.audit(c, operator=operator))

        with c.transaction(force_rollback=True), suspended_triggers(c, "inv.renewal_departures", "immutable"):
            check_protection()
        for stmt in ("ALTER TABLE inv.renewal_departure_closures NO FORCE ROW LEVEL SECURITY",
                     "GRANT UPDATE ON inv.renewal_departures TO " + operator,
                     "GRANT SELECT(grant_bytes) ON sv_transition.overlap_attempts TO " + operator,
                     "REVOKE SELECT(grant_sha) ON sv_transition.overlap_attempts FROM " + operator):
            with c.transaction(force_rollback=True):
                c.execute(stmt)
                check_protection()
        ext.install(c, remove=True)
        migrate(postgres.owner, "downgrade", "0089_project_authority")
        assert c.execute("SELECT to_regclass('inv.renewal_departures')").fetchone() == (None,)
        migrate(postgres.owner, "upgrade", "head")
        verify_restore(c, postgres.owner, operator, tmp_path, migration_only=True)
        with pytest.raises(ValueError, match="missing or mismatched"):
            ext.ready(c)
        ext.install(c)
        ext.ready(c)

        import node_restore_rebind as rebind
        rebind.assert_access(c, rebind.role_names(int(oid)))
        from renewal_survivor_fixture import signed_departure
        from types import SimpleNamespace
        signed_departure(c, SimpleNamespace(**{**vars(env), "tenant": env.other}), tmp_path, monkeypatch)
        exercise_ledger(c, env, operator, login, ext)
        for tenant in (env.tenant, env.other):
            with c.transaction():
                c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(operator)))
                c.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
                for name in ext.TABLES.split(", "):
                    assert c.execute("SELECT tenant::text FROM " + name).fetchall() == [(tenant,)]
                    for query in ("UPDATE " + name + " SET epoch=epoch", "DELETE FROM " + name,
                                  "TRUNCATE " + name + " CASCADE"):
                        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                            c.execute(query)
            with c.transaction():
                c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(login)))
                ext.ready(c)
        verify_restore(c, postgres.owner, operator, tmp_path)
        migrate(postgres.owner, "downgrade", "0089_project_authority", refuse=True)
        assert c.execute("SELECT count(*) FROM inv.renewal_departures").fetchone() == (2,)


@pytest.mark.parametrize("postgres", ["0090_renewal_survivors"], indirect=True, scope="function")
def test_archives_of_the_0090_release_stay_restorable(postgres, monkeypatch, tmp_path):
    """Every archive a 0090 or 0089 installation left is judged by the policies of that release."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    operator = "renewal_" + uuid4().hex
    with psycopg.connect(postgres.owner, autocommit=True) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(operator)))
        c.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
            sql.Identifier(c.info.dbname), sql.Identifier(operator)))
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA inv TO {}").format(sql.Identifier(operator)))
        released_0090.install(postgres.owner, operator)
        import pc3_restore as pc3
        login = "sv_overlap_operator_" + str(c.execute(
            "SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0])
        pc3.check_renewal(c, operator, "extended", "0090_renewal_survivors")
        for change in (("inv.renewal_departures", "renewal_admit"),
                       "DROP TRIGGER renewal_exclusion ON sv_transition.membership_withdrawals",
                       "ALTER FUNCTION sv_transition.renewal_departure_guard() OWNER TO CURRENT_USER",
                       f"REVOKE EXECUTE ON FUNCTION sv_transition.renewal_departure_read(uuid,uuid,text) FROM {login}",
                       "ALTER FUNCTION sv_transition.check_withdrawal_clear(uuid,bigint) RESET search_path",
                       "ALTER TABLE inv.renewal_departure_closures NO FORCE ROW LEVEL SECURITY"):
            with pytest.raises(ValueError), c.transaction(force_rollback=True), changed(c, change):
                pc3.check_renewal(c, operator, "extended", "0090_renewal_survivors")
        # The two releases never pass for each other.
        with pytest.raises(ValueError, match="missing or mismatched"):
            pc3.check_renewal(c, operator, "extended", "0091_single_operator_approval")
        verify_restore(c, postgres.owner, operator, tmp_path)
        released_0090.extension(postgres.owner, remove=True)
        migrate(postgres.owner, "downgrade", "0089_project_authority")
        assert c.execute("SELECT to_regclass('inv.renewal_departures')").fetchone() == (None,)
        verify_restore(c, postgres.owner, operator, tmp_path, legacy=True)
        migrate(postgres.owner, "upgrade", "0090_renewal_survivors")
        verify_restore(c, postgres.owner, operator, tmp_path, migration_only=True)


def migrate(owner, direction, revision, *, refuse=False):
    import os
    import subprocess
    import sys
    from psycopg.conninfo import conninfo_to_dict
    from sqlalchemy.engine import URL
    info = conninfo_to_dict(owner)
    url = URL.create("postgresql+psycopg",username=info["user"],password=info.get("password"),
                     host=info.get("host"),port=int(info.get("port",5432)),database=info["dbname"])
    dsn = url.render_as_string(hide_password=False)
    result = subprocess.run([sys.executable,"-m","alembic",direction,revision],
        env=dict(os.environ,INV_MIGRATION_DSN=dsn,INV_DATABASE_URL=dsn),capture_output=True)
    if refuse:
        assert result.returncode != 0 and b"cannot discard renewal evidence" in result.stderr
    else:
        assert result.returncode == 0


def pg_client(conn, tool, env, *args, **streams):
    """Use the Core fixture's own tools, or locate a matching local major."""
    import os
    import re
    import shutil
    import subprocess

    major = conn.info.server_version // 10000
    if container := os.environ.get("CX01_CONTAINER"):
        # Stream the archive through stdin/stdout. The file stays on the runner.
        command = ["docker", "exec", "-i", "-e", "PGPASSWORD", container, tool]
    elif image := os.environ.get("INV_TEST_ROLE_GUARD_IMAGE"):
        command = ["docker", "run", "--pull=never", "--rm", "-i", "--network", "host",
                   "-e", "PGPASSWORD", image, tool]
    else:
        versioned = shutil.which(tool, path=f"/usr/lib/postgresql/{major}/bin")
        command = [versioned or shutil.which(tool) or pytest.fail(f"Missing PostgreSQL {major} {tool}")]
    version = subprocess.check_output([*command, "--version"], env=env, text=True)
    assert re.search(rf"PostgreSQL\) {major}\.", version), f"Expected PostgreSQL {major} {tool}, got {version}"
    subprocess.run([*command, "-w", "-U", env["PGUSER"], "-h", env["PGHOST"], "-p", env["PGPORT"], *args],
                   env=env, check=True, **streams)


def verify_restore(c, owner, operator, root, *, migration_only=False, legacy=False):
    import os
    import node_restore_rebind as rebind
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    target = "inv_test_" + uuid4().hex
    env = dict(os.environ)
    for key, value in conninfo_to_dict(owner).items():
        if key in ("host", "port", "user", "password"):
            env["PG" + key.upper()] = value
    import pc3_restore as pc3
    with c.transaction():
        oid = c.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        names = sorted(r[0] for r in c.execute("""SELECT DISTINCT r.rolname
            FROM pg_shdepend d JOIN pg_roles r ON r.oid=d.refobjid
            WHERE d.refclassid='pg_authid'::regclass AND d.dbid=%s
            AND r.rolname NOT IN ('postgres','pg_database_owner')""", (oid,)))
        inventory = pc3.inventory(c)
        manifest = dict(revision=c.execute("SELECT version_num FROM public.alembic_version").fetchone()[0],
                        roles=names,
                        sourceOid=oid, inventory=inventory, contentSha256=pc3.content_digest(c, inventory))
        expected = None if legacy else ("migration-only" if migration_only else "extended")
        if expected:
            manifest["renewalProfile"] = expected
            pc3.check_renewal(c, operator, expected, manifest["revision"])
        assert operator in pc3.role_plan(manifest["revision"],oid,operator,names,expected=expected)
        for wrong in {None,"no-ledger","migration-only","extended"} - {expected}:
            with pytest.raises(pc3.Refused):
                pc3.role_plan(manifest["revision"],oid,operator,names,expected=wrong)
        with pytest.raises(pc3.Refused):
            pc3.role_plan("unknown",oid,operator,names)
        with pytest.raises(pc3.Refused):
            pc3.role_plan("0090_renewal_survivors",oid,None,names,expected="migration-only")
        with pytest.raises(pc3.Refused):
            extras = rebind.role_names(oid,rebind.EXTRA_PREFIXES)
            pc3.role_plan(manifest["revision"],oid,operator,(set(names)-set(extras))|{extras[0]},expected="extended")
    archive = root / "db.dump"
    with archive.open("wb") as stream:
        pg_client(c, "pg_dump", env, "-Fc", c.info.dbname, stdout=stream)
    c.execute(sql.SQL("CREATE DATABASE {} CONNECTION LIMIT 0").format(sql.Identifier(target)))
    try:
        with archive.open("rb") as stream:
            pg_client(c, "pg_restore", env, "-e", "-d", target, stdin=stream)
        with psycopg.connect(make_conninfo(owner, dbname=target), autocommit=True) as restored:
            pc3.verify_transition(restored, operator, manifest)
            if legacy:
                return
            if manifest["revision"] == rebind.REV90:
                # Its own release installs the optional extension; the archived profile judges the result.
                if migration_only:
                    released_0090.extension(make_conninfo(owner, dbname=target))
                findings, found = rebind.audit_rebound(restored, operator)
                assert found == {"restoreRevision": rebind.REV90, "renewalProfile": "extended"}
                assert not [item for item in findings if item["problems"]]
                return
            from install_renewal_departures import ready
            if migration_only:
                with pytest.raises(ValueError, match="missing or mismatched"):
                    ready(restored)
                from install_renewal_departures import install
                install(restored)
            ready(restored)
            for table in ("renewal_departures", "renewal_departure_closures"):
                assert restored.execute("SELECT * FROM inv." + table).fetchall() == c.execute(
                    "SELECT * FROM inv." + table).fetchall()
    finally:
        c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))


def exercise_ledger(c, env, operator, login, ext):
    import json
    from datetime import timedelta
    from hashlib import sha256
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding
    from inv.node_channels import provision_channel, revoke_channel
    from inv.tooling import NodePrincipal
    from test_regular_renewal_fence import fixture_leaf
    from node_renewal_survivors import SWITCHED, close_record, history

    def digest(raw):
        return sha256(raw).hexdigest()

    node = NodePrincipal(env.tenant, env.node)
    key = Ed25519PrivateKey.generate()
    for i in range(2):
        leaf = fixture_leaf(env, node, key, i + 1).public_bytes(Encoding.DER)
        provision_channel(c, node, epoch=env.epoch, endpoint="https://192.0.2.2",
                          certificate_der=leaf, expected_version=i)
    # Model an admitted recovery with an unknown remote outcome.
    c.execute("SELECT set_config('inv.tenant_id',%s,false)", (env.tenant,))
    c.execute("INSERT INTO inv.tenant_controls(tenant_id,kill_switch) VALUES(%s,true) "
              "ON CONFLICT (tenant_id) DO UPDATE SET kill_switch=true",(env.tenant,))
    attempt = str(uuid4())
    issued = c.execute("SELECT clock_timestamp()").fetchone()[0]
    expiry = issued + timedelta(seconds=1)
    grant = json.dumps(dict(issuedAt=issued.isoformat(),expiresAt=expiry.isoformat())).encode()
    c.execute("""INSERT INTO sv_transition.overlap_attempts
        (attempt_id,tenant,epoch,node_id,original_commit,grant_sha,issued_at,expires_at,grant_bytes,signatures)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (attempt,env.tenant,env.epoch,env.node,"b"*64,digest(grant),issued,expiry,grant,b"fixture"))
    survivor = str(uuid4())
    c.execute("""INSERT INTO sv_transition.overlap_attempts
        (attempt_id,tenant,epoch,node_id,original_commit,grant_sha,issued_at,expires_at,grant_bytes,signatures)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (survivor,env.tenant,env.epoch,"survivor","b"*64,digest(grant),issued,expiry,grant,b"fixture"))
    c.execute("UPDATE inv.nodes SET status='quarantined' WHERE tenant_id=%s AND node_id=%s",
              (env.tenant, env.node))
    revoke_channel(c, node, expected_version=2)
    now = c.execute("SELECT clock_timestamp()").fetchone()[0]
    doc = dict(tenant=env.tenant, epoch=env.epoch, purpose=SWITCHED, authorization=str(uuid4()),
               batchSHA256=digest(b"fixture"), originalCommitSHA256="b"*64, removedNodeId=env.node,
               revokedVersion=3, generation=1, previousApprovalSHA256=None, nextCertificate=digest(leaf),
               attempts=[[attempt,"overlap",digest(grant)]],
               issuedAt=now.isoformat(), expires=(now+timedelta(minutes=1)).isoformat())
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    values = (doc["authorization"],env.tenant,env.epoch,doc["batchSHA256"],"b"*64,env.node,raw,digest(raw))
    statement = """INSERT INTO inv.renewal_departures
        (authorization_id,tenant,epoch,batch_sha,original_commit,removed_node,revoked_version,
         generation,approval,signatures,approval_sha) VALUES (%s,%s,%s,%s,%s,%s,3,1,%s,'{}',%s)"""
    c.execute("SELECT set_config('inv.tenant_id',%s,false)", (env.tenant,))
    with c.transaction():
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(operator)))
        with pytest.raises(psycopg.errors.RaiseException), c.transaction():
            c.execute(statement, (*values[:3], "f"*64, *values[4:]))
        for attempts in ([], [[attempt,"overlap","f"*64]], [[str(uuid4()),"overlap",digest(grant)]]):
            wrong = json.dumps(dict(doc,attempts=attempts)).encode()
            with pytest.raises(psycopg.errors.RaiseException, match="recovery attempts differ"), c.transaction():
                c.execute(statement, (*values[:-2],wrong,digest(wrong)))
        c.execute(statement, values)
        archive = json.dumps(dict(batchManifest="fixture", departureApprovalSHA256=digest(raw))).encode()
    clear = "UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s"
    with pytest.raises(psycopg.errors.RaiseException,match="unsettled overlap"), c.transaction():
        c.execute(clear,(env.tenant,))
    c.execute("SELECT pg_sleep(greatest(0,extract(epoch from %s::timestamptz-clock_timestamp())))",(expiry,))
    with c.transaction():
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(operator)))
        with pytest.raises(psycopg.errors.RaiseException,match="settle surviving"), c.transaction():
            close_record(c, doc, archive)
    from node_transition_closure import require_settled_recoveries
    state = dict(tenantId=env.tenant, epoch=env.epoch)
    with c.transaction():
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(operator)))
        with pytest.raises(ValueError,match="settle surviving"):
            require_settled_recoveries(c,state,{"survivor"})
    c.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=repeat('d',64) WHERE attempt_id=%s",
              (survivor,))
    with c.transaction():
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(operator)))
        require_settled_recoveries(c,state,{"survivor"})
        close_record(c, doc, archive)
        close_record(c, doc, archive)
    assert c.execute("SELECT archive_sha,superseded_by FROM sv_transition.overlap_attempts "
                     "WHERE attempt_id=%s",(attempt,)).fetchone() == (None,None)
    with pytest.raises(psycopg.errors.RaiseException,match="inactive recovery target"), c.transaction():
        c.execute("UPDATE sv_transition.overlap_attempts SET archive_sha=repeat('a',64) WHERE attempt_id=%s",
                  (attempt,))
    with c.transaction(force_rollback=True):
        assert c.execute(clear,(env.tenant,)).rowcount == 1
    with c.transaction():
        c.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(login)))
        assert c.execute("SELECT * FROM sv_transition.renewal_departure_read(%s,%s,%s)",
                         (env.tenant,env.epoch,"c"*64)).fetchall() == []
        row = c.execute("SELECT * FROM sv_transition.renewal_departure_read(%s,%s,%s)",
                        (env.tenant,env.epoch,"b"*64)).fetchone()
        assert bytes(row[0]) == raw and row[4] == digest(archive) and len(row[10]) == 3
    with pytest.raises(ValueError, match="invalid departure document"), c.transaction():
        history(c, dict(tenantId=env.tenant, epoch=env.epoch))
    with pytest.raises(ValueError, match="cannot remove"):
        ext.install(c, remove=True)


@contextmanager
def changed(c, change):
    """Apply one statement, or suspend the named trigger when given (table, trigger)."""
    if isinstance(change, tuple):
        with suspended_triggers(c, *change):
            yield
    else:
        c.execute(change)
        yield


def single_guard_changes(revision):
    """Each keeps the number of triggers on the table."""
    if not revision.startswith("0091"):
        return ()
    table, name = "inv.renewal_departures", "single_document_use"
    guard = "FOR EACH ROW {} EXECUTE FUNCTION inv.require_single_document_use()"
    return ((table, name), f"ALTER TABLE {table} ENABLE REPLICA TRIGGER {name}",
            f"DROP TRIGGER {name} ON {table}; CREATE TRIGGER {name} AFTER UPDATE ON {table} " + guard.format(""),
            f"DROP TRIGGER {name} ON {table}; CREATE TRIGGER {name} AFTER INSERT ON {table} "
            + guard.format("WHEN (NEW.generation>1)"),
            f"DROP TRIGGER {name} ON {table}; CREATE TRIGGER {name} AFTER INSERT ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION inv.renewal_departure_immutable()")


@pytest.mark.parametrize("postgres", ["0074_device_withdrawal"], indirect=True, scope="function")
def test_pc3_preledger_upgrade(postgres, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import pc3_restore as pc3
    import os
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    env = dict(os.environ)
    for key, value in conninfo_to_dict(postgres.owner).items():
        if key in ("host","port","user","password"):
            env["PG"+key.upper()] = value
    with psycopg.connect(postgres.owner, autocommit=True) as c:
        for revision in ("0074_device_withdrawal","0090_renewal_survivors","0091_single_operator_approval"):
            target = "pc3_verify"
            dump = tmp_path / (revision+".dump")
            if revision[:4] in ("0090","0091"):
                migrate(postgres.owner,"upgrade",revision)
            with c.transaction():
                if revision[:4] in ("0090","0091"):
                    pc3.check_base_renewal(c, revision)
                    from restore_roles import policy
                    names = set(policy([revision],set()))
                    assert set(pc3.role_plan(revision,1,None,names,expected="no-ledger")) == names
                    for wrong in (None,"migration-only","extended"):
                        with pytest.raises(pc3.Refused):
                            pc3.role_plan(revision,1,None,names,expected=wrong)
                    with c.transaction(force_rollback=True):
                        with suspended_triggers(c, "inv.renewal_departures", "immutable"):
                            with pytest.raises(pc3.Refused):
                                pc3.check_base_renewal(c, revision)
                    for stmt in ("ALTER TABLE inv.renewal_departure_closures NO FORCE ROW LEVEL SECURITY",
                                 "GRANT SELECT ON inv.renewal_departures TO inv_kernel",
                                 "DROP POLICY tenant_isolation ON inv.renewal_departures",
                                 "DROP FUNCTION inv.renewal_departure_immutable() CASCADE",
                                 *single_guard_changes(revision)):
                        with (pytest.raises(pc3.Refused), c.transaction(force_rollback=True),
                              changed(c, stmt)):
                            pc3.check_base_renewal(c, revision)
                inventory = pc3.inventory(c)
                content = pc3.content_digest(c,inventory)
            with dump.open("wb") as stream:
                pg_client(c, "pg_dump", env, "-Fc", c.info.dbname, stdout=stream)
            c.execute(sql.SQL("CREATE DATABASE {} CONNECTION LIMIT 0").format(sql.Identifier(target)))
            try:
                with dump.open("rb") as stream:
                    pg_client(c, "pg_restore", env, "-e", "-d", target, stdin=stream)
                with psycopg.connect(make_conninfo(postgres.owner,dbname=target)) as restored:
                    pc3.restore_acl(restored,pc3.db_acl(c))
                    assert restored.execute("SELECT version_num FROM public.alembic_version").fetchall()==[(revision,)]
                    if revision[:4] in ("0090","0091"):
                        pc3.check_base_renewal(restored, revision)
                    assert inventory == pc3.inventory(restored)
                    assert content == pc3.content_digest(restored,inventory)
                if revision.startswith("0074"):
                    copy = make_conninfo(postgres.owner,dbname=target)
                    for later in ("0090_renewal_survivors","0091_single_operator_approval"):
                        migrate(copy,"upgrade",later)
                        with psycopg.connect(copy) as upgraded:
                            assert upgraded.execute("SELECT to_regnamespace('sv_transition')").fetchone() == (None,)
                            pc3.check_base_renewal(upgraded, later)
            finally:
                c.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
