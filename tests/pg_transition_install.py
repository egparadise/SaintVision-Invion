"""Transaction, restricted-login and physical isolation checks on hosted fixture DBs."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from db_integrity import suspended_triggers
import psycopg

ROOT=Path(__file__).resolve().parents[1]
SQL=ROOT/"deploy/lan/transition"
sys.path.insert(0, str(ROOT/"tools"))
import install_transition_guards as guarded
from pg_full_schema import upgrade



def test_restricted_install_and_restore(tmp_path):
    env=dict(os.environ,PGHOST="localhost",PGUSER="postgres",PGPASSWORD="fixture")
    def call(*argv,db="guard_fixture",user="postgres",ok=True):
        result=subprocess.run(argv,env=dict(env,PGDATABASE=db,PGUSER=user),capture_output=True,text=True)
        assert (result.returncode==0)==ok,result.stderr
        return result
    call("createdb","guard_fixture")
    call("createdb","guard_restored")
    dsn="postgresql://postgres:fixture@localhost/guard_fixture"
    upgrade(dsn)
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute("CREATE ROLE guard_owner LOGIN NOINHERIT PASSWORD 'fixture' NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute("CREATE ROLE guard_runtime LOGIN PASSWORD 'fixture' NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute("GRANT CREATE ON DATABASE guard_fixture TO guard_owner")
        conn.execute("GRANT USAGE ON SCHEMA inv TO guard_owner,guard_runtime")
        conn.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON inv.nodes TO guard_runtime")
    installer = [sys.executable, str(ROOT/"tools/install_transition_guards.py"), "--ledger-owner", "guard_owner"]
    call(*installer,user="guard_owner",ok=False)
    with psycopg.connect(dsn,autocommit=True) as conn:
        assert conn.execute("SELECT to_regnamespace('sv_transition')").fetchone()==(None,)
        # This disposable cluster can already have an empty, correctly provisioned
        # verification role from a database dropped by an earlier integration test.
        existing = conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s",(guarded.READER,)).fetchone()
        if not existing:
            conn.execute("CREATE ROLE sv_transition_registration_reader NOLOGIN NOINHERIT")
        conn.execute("ALTER ROLE sv_transition_registration_reader LOGIN")
        try:
            with pytest.raises(ValueError,match="existing verification role differs"):
                guarded.install(conn,"guard_owner")
        finally:
            conn.execute("ALTER ROLE sv_transition_registration_reader NOLOGIN")
        conn.execute("CREATE SCHEMA fixture_reader_property AUTHORIZATION sv_transition_registration_reader")
        try:
            with pytest.raises(ValueError,match="existing verification role differs"):
                guarded.install(conn,"guard_owner")
        finally:
            conn.execute("DROP SCHEMA fixture_reader_property")
        # A restricted table owner could turn off its triggers. Refuse that deployment.
        conn.execute("ALTER TABLE inv.nodes OWNER TO guard_owner")
        with pytest.raises(ValueError,match="untrusted application relation"):
            guarded.install(conn,"guard_owner")
        conn.execute("ALTER TABLE inv.nodes OWNER TO postgres")
        conn.execute("SET ROLE guard_owner")
        conn.execute("CREATE SCHEMA sv_transition")
        conn.execute("RESET ROLE")
        with pytest.raises(ValueError,match="namespace already exists"):
            guarded.install(conn,"guard_owner")
        conn.execute("DROP SCHEMA sv_transition")
        # A no-op event trigger created by the fixture DBA must never run during install.
        conn.execute("CREATE FUNCTION public.fixture_noop() RETURNS event_trigger LANGUAGE plpgsql "
                     "AS $$ BEGIN RETURN; END $$")
        conn.execute("CREATE EVENT TRIGGER fixture_noop ON ddl_command_end EXECUTE FUNCTION public.fixture_noop()")
        with pytest.raises(ValueError,match="event trigger present"):
            guarded.install(conn,"guard_owner")
        conn.execute("DROP EVENT TRIGGER fixture_noop")
        conn.execute("DROP FUNCTION public.fixture_noop()")
        conn.execute("INSERT INTO inv.tenants VALUES ('11111111-1111-4111-8111-111111111111','synthetic')")
        conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) "
                     "VALUES('11111111-1111-4111-8111-111111111111',%s,'offline',"
                     "'22222222-2222-4222-8222-222222222222')",("nod_"+"1"*26,))

        # Fail in the privileged phase after the limited-owner DDL; the existing
        # column and its rows are preserved and none of the fresh ledger remains.
        conn.execute("ALTER TABLE inv.containment_approvals ADD COLUMN r3_device_close jsonb")
        with pytest.raises(psycopg.errors.DuplicateColumn):
            guarded.install(conn,"guard_owner")
        assert conn.execute("SELECT to_regnamespace('sv_transition')").fetchone()==(None,)
        conn.execute("ALTER TABLE inv.containment_approvals DROP COLUMN r3_device_close")
    call(*installer)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT has_database_privilege('guard_owner',current_database(),'CREATE')").fetchone() == (False,)
    call(*installer,ok=False)
    for role in ("guard_owner","guard_runtime"):
        with psycopg.connect(psycopg.conninfo.make_conninfo(dsn, user=role), autocommit=True) as limited:
            for table, trigger in (("inv.containment_approvals", "bind_resume_request"),
                                   ("sv_transition.closed_node_steps", "immutable_signed_close")):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    with suspended_triggers(limited, table, trigger):
                        pass
        for action in (
            "ALTER TABLE inv.containment_approvals DROP COLUMN r3_device_close",
            "ALTER FUNCTION sv_transition.guard_registration() RENAME TO fixture_changed",
            "DROP SCHEMA sv_transition CASCADE",
        ):
            call("psql","-X","-v","ON_ERROR_STOP=1","-c",action,user=role,ok=False)
    scope="11111111-1111-4111-8111-111111111111/22222222-2222-4222-8222-222222222222"
    op="33333333-3333-4333-8333-333333333333"
    tenant,epoch=scope.split("/")
    node="nod_"+"1"*26
    with psycopg.connect(dsn,autocommit=True) as conn:
        assert conn.execute("SELECT node_id,status FROM inv.nodes WHERE tenant_id=%s",(tenant,)).fetchall()==[(node,"offline")]
        conn.execute("INSERT INTO sv_transition.operations(operation,scope,plan_digest,digest,batch,phase) "
                     "VALUES(%s,%s,repeat('a',64),repeat('b',64),repeat('c',64),'prepared')",(op,scope))
    call("psql","-X","-f",str(SQL/"uninstall.sql"),user="guard_owner",ok=False)
    call("psql","-X","-f",str(SQL/"uninstall.sql"),ok=False)
    call("psql","-X","-c","SELECT * FROM sv_transition.operations",user="guard_runtime",ok=False)
    env["PGOPTIONS"] = "-c inv.tenant_id=" + tenant
    updated = call("psql","-X","-c","UPDATE inv.nodes SET heartbeat_at=clock_timestamp(),status='online'",user="guard_runtime")
    assert "UPDATE 1" in updated.stdout
    call("psql","-X","-c","DELETE FROM inv.nodes",user="guard_runtime",ok=False)
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute("UPDATE sv_transition.operations SET phase='complete' WHERE operation=%s",(op,))
    archive=tmp_path/"synthetic.dump"
    service = os.environ["TRANSITION_FIXTURE_POSTGRES_CONTAINER"]
    # Dump and restore with the same major version as the fixture server.
    with archive.open("wb") as output:
        subprocess.run(["docker","exec","-e","PGPASSWORD",service,"pg_dump","-U","postgres","-Fc","guard_fixture"],
                       stdout=output,env=env,check=True)
    with archive.open("rb") as source:
        subprocess.run(["docker","exec","-i","-e","PGPASSWORD",service,"pg_restore","-U","postgres","--exit-on-error",
                        "--dbname=guard_restored"],stdin=source,env=env,check=True)
    with psycopg.connect(dsn.replace("guard_fixture","guard_restored")) as conn:
        assert conn.execute("SELECT phase,scope FROM sv_transition.operations").fetchone()==("complete",scope)
        assert conn.execute("SELECT node_id,status FROM inv.nodes").fetchone()==(node,"online")
        assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'transition_guard_%'").fetchone()==(2,)
    # Only the isolated fixture exercises destructive uninstall; routine operators cannot retire guards.
    call("psql","-X","-f",str(SQL/"uninstall.sql"),user="guard_owner",ok=False)
    call("psql","-X","-f",str(SQL/"uninstall.sql"))
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'transition_guard_%'").fetchone()==(0,)
        assert conn.execute("SELECT phase FROM sv_transition.operations").fetchone()==("complete",)
