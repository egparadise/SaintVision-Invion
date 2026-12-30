"""Transaction, restricted-login and physical isolation checks on hosted fixture DBs."""
import os
from pathlib import Path
import subprocess

import psycopg

ROOT=Path(__file__).resolve().parents[1]
SQL=ROOT/"deploy/lan/transition"


def test_restricted_install_and_restore(tmp_path):
    env=dict(os.environ,PGHOST="localhost",PGUSER="postgres",PGPASSWORD="fixture")
    def call(*argv,db="guard_fixture",user="postgres",ok=True):
        result=subprocess.run(argv,env=dict(env,PGDATABASE=db,PGUSER=user),capture_output=True,text=True)
        assert (result.returncode==0)==ok,result.stderr
        return result
    call("createdb","guard_fixture")
    call("createdb","guard_restored")
    dsn="postgresql://postgres:fixture@localhost/guard_fixture"
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute("CREATE ROLE guard_owner LOGIN PASSWORD 'fixture' NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute("CREATE ROLE guard_runtime LOGIN PASSWORD 'fixture' NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute("GRANT CREATE ON DATABASE guard_fixture TO guard_owner")
        for migration in sorted((ROOT/"services/control-plane/src/inv/migrations").glob("*.sql"))[:5]:
            conn.execute(migration.read_text(encoding="utf-8-sig"))
        conn.execute("GRANT USAGE ON SCHEMA inv TO guard_owner,guard_runtime")
        conn.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON inv.nodes TO guard_runtime")
    # No trigger privilege yet: the schema creation must also roll back.
    call("psql","-X","-f",str(SQL/"install.sql"),user="guard_owner",ok=False)
    with psycopg.connect(dsn,autocommit=True) as conn:
        assert conn.execute("SELECT to_regnamespace('sv_transition')").fetchone()==(None,)
        conn.execute("ALTER TABLE inv.nodes OWNER TO guard_owner")
    call("psql","-X","-f",str(SQL/"install.sql"),user="guard_owner")
    scope="11111111-1111-4111-8111-111111111111/22222222-2222-4222-8222-222222222222"
    op="33333333-3333-4333-8333-333333333333"
    tenant,epoch=scope.split("/")
    node="nod_"+"1"*26
    with psycopg.connect(dsn,autocommit=True) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES (%s,'synthetic')",(tenant,))
        conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",(tenant,node,epoch))
        conn.execute("INSERT INTO sv_transition.operations(operation,scope,plan_digest,digest,batch,phase) "
                     "VALUES(%s,%s,repeat('a',64),repeat('b',64),repeat('c',64),'prepared')",(op,scope))
    call("psql","-X","-f",str(SQL/"uninstall.sql"),user="guard_owner",ok=False)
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
        subprocess.run(["docker","exec",service,"pg_dump","-U","postgres","-Fc","guard_fixture"],
                       stdout=output,check=True)
    with archive.open("rb") as source:
        subprocess.run(["docker","exec","-i",service,"pg_restore","-U","postgres","--exit-on-error",
                        "--dbname=guard_restored"],stdin=source,check=True)
    with psycopg.connect(dsn.replace("guard_fixture","guard_restored")) as conn:
        assert conn.execute("SELECT phase,scope FROM sv_transition.operations").fetchone()==("complete",scope)
        assert conn.execute("SELECT node_id,status FROM inv.nodes").fetchone()==(node,"online")
        assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'transition_guard_%'").fetchone()==(2,)
    call("psql","-X","-f",str(SQL/"uninstall.sql"),user="guard_owner")
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'transition_guard_%'").fetchone()==(0,)
        assert conn.execute("SELECT phase FROM sv_transition.operations").fetchone()==("complete",)
