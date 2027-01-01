"""Real disposable PG16 and real retained archive. No connection string enters the wire."""
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import subprocess
import sys

from hosted import ok, safe

sys.path.insert(0, str(Path("src").absolute()))


def run(argv, env=None):
    result = subprocess.run(argv, capture_output=True, env=env, timeout=240)
    if result.returncode:
        safe(result.stderr)
        raise RuntimeError("local command failed")
    return result.stdout


def migrate(target):
    ok("start migration "+target)
    run([sys.executable,"-m","alembic","upgrade",target],
        dict(os.environ,INV_MIGRATION_DSN="postgresql+psycopg://postgres@127.0.0.1/rehearsal"))
    ok("migrated "+target)


def primary():
    import psycopg
    from psycopg import sql
    pw=secrets.token_hex(32)
    with psycopg.connect("dbname=rehearsal") as admin:
        assert admin.info.server_version//10000==16
        admin.execute(sql.SQL("ALTER ROLE postgres PASSWORD {}").format(sql.Literal(pw)))
    pgpass=Path("/root/.pgpass")
    with pgpass.open("x") as stream:
        stream.write("127.0.0.1:5432:rehearsal:postgres:"+pw+"\n")
    os.environ["PGPASSFILE"]=str(pgpass)
    migrate("0090_renewal_survivors")
    return "host=127.0.0.1 user=postgres dbname=rehearsal"


def snapshot(db, dsn, tenant, epoch, root):
    from rehearse_lan_upgrade import inventory,retain_snapshot
    ok("retaining source snapshot")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot_id=db.execute("SELECT pg_export_snapshot()").fetchone()[0]
        columns,source=inventory(db)
        archive=run(["/usr/lib/postgresql/16/bin/pg_dump","--dbname",dsn,"--format=custom","--snapshot",snapshot_id])
        heads=[r[0] for r in db.execute("SELECT version_num FROM public.alembic_version")]
    assert heads==["0090_renewal_survivors"]
    retain_snapshot(root,archive,dict(scope="local-pilot-database-snapshot",sourceHeads=heads,
                    createdAt=datetime.now(timezone.utc).isoformat(),columns=columns,sourceInventory=source,
                    tenantId=tenant,recoveryEpoch=epoch))
    ok("retained PG16 snapshot")


def deploy_args():
    args=["--serve","--tls-cert","/config/node-cert.pem","--tls-key","/config/node-key.pem",
          "--client-ca","/config/client-ca.pem","--peer-policy","/state/peer-policy.json"]
    container=run(["docker","create","--network","none","postgres:16",*args]).decode().strip()
    try:
        return run(["docker","inspect","--format","{{json .Config.Cmd}}",container]).strip()
    finally:
        run(["docker","rm","-v",container])


def guards(db):
    import install_transition_guards as guards
    migrate("head")
    db.execute("CREATE ROLE rehearsal_ledger LOGIN NOINHERIT")
    db.execute("GRANT CREATE ON DATABASE rehearsal TO rehearsal_ledger")
    guards.install(db,"rehearsal_ledger")
    ok("transition guards installed")
