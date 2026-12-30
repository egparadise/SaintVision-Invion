"""CI only. No host database or saved credentials are used."""
import hashlib, json, os, re, secrets, subprocess, sys, tempfile, time
from pathlib import Path
from uuid import uuid4
import psycopg
from psycopg.conninfo import make_conninfo
from inv.ids import new_id
from rehearse_lan_upgrade import retain_snapshot, inventory
from rehearse_independent_restore import docker,rehearse,RehearsalFailure,Postgres

def run(revision, directory):
    assert os.getenv("GITHUB_ACTIONS") == "true"
    name="sv-role-source-"+uuid4().hex
    password=secrets.token_hex(24)
    target="postgres:16"
    container=docker("run","-d","--rm","--name",name,"-p","127.0.0.1::5432","-e","POSTGRES_PASSWORD",target,
                     env={**os.environ,"POSTGRES_PASSWORD":password}).stdout.strip()
    try:
        port=docker("port",container,"5432/tcp").stdout.strip().split(":")[-1]
        owner=make_conninfo(host="127.0.0.1",port=port,user="postgres",dbname="postgres",password=password)
        for _ in range(120):
            try:
                with psycopg.connect(owner):
                    break
            except psycopg.OperationalError:
                time.sleep(.25)
        url=f"postgresql+psycopg://postgres:{password}@127.0.0.1:{port}/postgres"
        proc=subprocess.run([sys.executable,"-m","alembic","upgrade",revision],
            env={**os.environ,"INV_MIGRATION_DSN":url,"INV_DATABASE_URL":url},capture_output=True)
        assert proc.returncode==0, "source migration"
        tenant,epoch=str(uuid4()),str(uuid4())
        with psycopg.connect(owner) as conn:
            conn.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
            conn.execute("INSERT INTO inv.tenants VALUES (%s,'synthetic')",(tenant,))
            conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES (%s,%s,'online',%s,0)",(tenant,new_id("nod"),epoch))
        with psycopg.connect(owner) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            snapshot=conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
            columns, before=inventory(conn)
            roles=conn.execute("""SELECT rolname,rolinherit,rolcanlogin FROM pg_roles WHERE oid IN (
                SELECT refobjid FROM pg_shdepend WHERE refclassid='pg_authid'::regclass AND dbid=(SELECT oid FROM pg_database WHERE datname=current_database())) ORDER BY 1""").fetchall()
            print(revision,roles,flush=True)
            dump=Postgres(container).run("pg_dump",["--dbname",make_conninfo(owner,port=5432),"--format=custom","--snapshot",snapshot])
            assert dump.returncode==0
            archive=dump.stdout
            retain_snapshot(directory,archive,dict(scope="local-pilot-database-snapshot",sourceHeads=[revision],
                columns=columns,sourceInventory=before,tenantId=tenant,recoveryEpoch=epoch))
        pin=hashlib.sha256(archive).hexdigest()
        original=Postgres.run
        def observe(self,program,args,**kw):
            result=original(self,program,args,**kw)
            if program=="pg_restore" and result.returncode:
                missing=re.findall(rb'role "(inv_[a-z_]+)" does not exist',result.stderr)
                print("missing",missing,flush=True)
                assert missing
            return result
        Postgres.run=observe
        try:
            rehearse(directory,pin,target)
        except RehearsalFailure as exc:
            print("baseline",exc.report["failedStage"],exc.report["errorType"],flush=True)
            assert exc.report["failedStage"]=="restore-pinned-archive"
        else:
            raise AssertionError("expected missing role")
    finally:
        docker("rm","-f",container)

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(sys.argv[1],Path(tmp)/"backup")

