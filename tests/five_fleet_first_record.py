"""First-record CLI proof for the disposable five-node database and encrypted backup."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from five_fleet_bootstrap import ROOT, private_write
from five_fleet_backup import recovery_set
from node_first_record import CONFIRM, reconcile, roles
from node_transition_approval import digest


CATEGORIES = {"inv.runs": "work", "inv.resource_leases": "lease", "inv.node_stop_receipts": "result",
              "inv.containment_approvals": "approval", "inv.node_resource_snapshots": "evidence",
              "inv.node_channel_audit": "audit", "inv.nodes": "registration", "inv.node_channels": "certificate"}


class FixtureGuardRefusal(ValueError):
    def __init__(self, action, code):
        self.action, self.code = action, code
        super().__init__(f"First-record {action} refused ({code}).")


def settle(dsn):
    """Finish the maintenance that building this disposable cluster made due, in every connectable database.

    An automatic analyze left over from the fixture writes WAL into a guarded scan, which is then refused.
    Autovacuum stays on, and the guard, its comparison, its refusals and the attempt limit are unchanged.
    """
    def drain(admin):
        # Wait for running autovacuum workers. Never cancel one.
        deadline = time.monotonic() + 30
        while admin.execute("SELECT EXISTS (SELECT FROM pg_stat_activity "
                            "WHERE backend_type='autovacuum worker')").fetchone()[0]:
            if time.monotonic() >= deadline:
                raise ValueError("an autovacuum worker is still running in the disposable cluster")
            time.sleep(0.05)

    with psycopg.connect(dsn, autocommit=True) as admin:
        if admin.execute("SHOW autovacuum").fetchone() != ("on",):
            raise ValueError("the disposable cluster must keep autovacuum on")
        names = [name for name, in admin.execute("SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname")]
        # ANALYZE rewrites pg_statistic, so that table needs the second pass.
        for command in ("VACUUM (FREEZE, ANALYZE)", "VACUUM (FREEZE)"):
            drain(admin)
            for name in names:
                with psycopg.connect(dsn, dbname=name, autocommit=True) as session:
                    session.execute(command)
                    session.execute("SELECT pg_stat_force_next_flush()")
        drain(admin)


def note_attempt(number, outcome, start):
    # Only fixed phase/code labels and elapsed time may leave the private fixture.
    line = f"first-record attempt={number} outcome={outcome} seconds={time.monotonic()-start:.2f}"
    print(line, flush=True)
    if path := os.getenv("TRANSITION_ADMISSION_LOG"):
        with open(path, "a", encoding="ascii") as report:
            print(line, file=report)


def capture_attempts(state, home, initial, trust, execute, capture, limit, review=None):
    if not 1 <= limit <= 3:
        raise ValueError("invalid capture limit")
    for number in range(1, limit + 1):
        attempt = state / f"capture-{number}"
        attempt.mkdir(mode=0o700)
        start = time.monotonic()
        try:
            options = ("--capture-dir", attempt) if review is not None and number < limit else ()
            execute("baseline", "--output", attempt/"before", *options)
            capture()
            execute("seal", "--before", attempt/"before", "--output", attempt/"sealed", "--recovery", home/"recovery", *options)
            execute("insert",
                    "--attempts", state/"attempts", "--recovery", home/"recovery", "--sealed", attempt/"sealed",
                    "--confirm", CONFIRM, *options)
        except FixtureGuardRefusal as error:
            note_attempt(number, f"REFUSED_{error.action}_{error.code}", start)
            if number == limit or any((state/"attempts").iterdir()):
                raise
            if error.code != "INTERVENING_WAL":
                handoff = error.action == "insert" and error.code == "HANDOFF_CHANGED"
                if review is None or not (handoff or error.code == "DURING_SCAN_CHANGE"):
                    raise
                review(attempt)
                if any((state/"attempts").iterdir()):
                    raise
            if (home/"recovery").exists():
                from uuid import UUID
                operation = str(UUID(json.loads((initial/"approval.json").read_bytes())["operation"]))
                pin = trust / "first-release-inventories" / (operation + ".sha256")
                # Trust may be a different mount. Preserve the exact old pin before
                # releasing its fixture slot for the independently generated archive.
                previous_pin = pin.read_bytes()
                if previous_pin.decode("ascii").strip() != digest((home/"recovery"/"backup.json").read_bytes()):
                    raise ValueError("refused capture inventory differs from its installed pin")
                private_write(attempt/"inventory.sha256", previous_pin)
                (home/"recovery").rename(attempt/"recovery")
                pin.unlink()
        else:
            note_attempt(number, "RECORDED", start)
            break


def admit(request, initial):
    home = Path(request["workspace"]) / "operator"
    state = home / "first-record"
    state.mkdir(mode=0o700)
    (state / "attempts").mkdir(mode=0o700)
    details = conninfo_to_dict(request["database"]["dsn"])
    import re
    if (os.getenv("GITHUB_ACTIONS") != "true" or details["host"] not in {"localhost","127.0.0.1"} or
            not re.fullmatch(r"postgres|serving_fixture|fixture_(before|database|file)",details["dbname"])):

        raise ValueError("dedicated hosted database required")
    independent_restore(request, initial)
    db = sql.Identifier(details["dbname"])
    password = secrets.token_urlsafe(36)
    with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
        login, reader, _ = roles(admin)
        ident = sql.Identifier(login)
        names = admin.execute("""
            SELECT n.nspname||'.'||c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE c.relkind IN ('r','p','S','m','f')
              AND NOT (n.nspname IN ('pg_catalog','information_schema') AND c.oid<16384)
              AND NOT (n.nspname='pg_toast' AND EXISTS(SELECT FROM pg_class p WHERE p.reltoastrelid=c.oid))
        """).fetchall()
        inventory = {name: CATEGORIES.get(name, "other") for name, in names}
        if not CATEGORIES.keys() <= inventory.keys():
            raise ValueError("required product relations missing")
        private_write(state / "relations.json", json.dumps(inventory).encode())
        private_write(state / "key", os.urandom(32))
        expiry = datetime.now(timezone.utc) + timedelta(minutes=12)
        verifier = admin.pgconn.encrypt_password(password.encode(), login.encode(), b"scram-sha-256").decode()
        if admin.execute("SELECT EXISTS(SELECT FROM pg_hba_file_rules WHERE error IS NOT NULL OR "
                         "auth_method NOT IN ('scram-sha-256','reject'))").fetchone() != (False,):
            raise ValueError("disposable server requires SCRAM-only authentication")
        with admin.transaction():
            if admin.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname=%s", (login,)).fetchone() != (False,):
                raise ValueError("inspection window already open")
            for setting, value in {"statement_timeout": "120s", "idle_in_transaction_session_timeout": "15s",
                                   "idle_session_timeout": "30s", "client_connection_check_interval": "1s",
                                   "tcp_keepalives_idle": "10", "tcp_keepalives_interval": "3",
                                   "tcp_keepalives_count": "3"}.items():
                admin.execute(sql.SQL("ALTER ROLE {} SET {} TO {}").format(ident, sql.Identifier(setting),
                                                                          sql.Literal(value)))
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(db))
            admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 1").format(db))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db,ident))
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} VALID UNTIL {}").format(
                ident, sql.Literal(verifier), sql.Literal(expiry.isoformat())))
    env = dict(os.environ, PGHOST=details["host"], PGPORT=details.get("port","5432"), PGUSER=login,
               PGDATABASE=details["dbname"], PGPASSWORD=password)
    common = ["--guard-key", str(state/"key"), "--inventory", str(state/"relations.json"), "--generation", "1"]
    proof = home / "independent"
    common.extend(["--approval", str(initial/"approval.json"), "--signature", str(initial/"approval.sig"),
                   "--restore-report",str(proof/"verified.json"),"--independent-backup",str(proof/"baseline.dump"),
                   "--backup-sha256", (proof/"backup.sha256").read_text("ascii")])
    cli = [sys.executable, str(Path(__file__).with_name("first_record_wal_diagnostics.py"))]
    def review(attempt):
        import node_first_record_command as command
        # Disposable cluster only. The operational inspector never installs extensions.
        with psycopg.connect(request["database"]["dsn"], dbname="template1") as inspector:
            inspector.execute("CREATE EXTENSION IF NOT EXISTS pg_walinspect")
            command.review_scan(inspector, attempt, (state/"key").read_bytes(),
                                (initial/"approval.json").read_bytes())
            inspector.rollback()

    def execute(action, *args):
        if action == "baseline":
            settle(request["database"]["dsn"])
            with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
                admin.execute("VACUUM (FREEZE)")
                admin.execute("CHECKPOINT")
        from first_record_wal_diagnostics import monitor, summarize
        with monitor(request["database"]["dsn"]) as activity:
            result = subprocess.run([*cli, action, *common, *map(str, args)], env=env, capture_output=True)
        if result.returncode:
            safe = result.stdout.strip().decode("ascii", "replace")
            import re
            match = re.fullmatch(r"First-record admission refused \(([A-Za-z_]+)\)\.", safe)
            if not match:
                raise ValueError("first-record command failed")
            summarize(request["database"]["dsn"], action, result.stderr, activity)
            raise FixtureGuardRefusal(action, match[1])
    try:
        from node_transition_approval import TRUST
        capture_attempts(state, home, initial, TRUST, execute,
                         lambda: recovery_set(request, create=True, inspection=(login, reader, password)),
                         3, review=review)
    finally:
        with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
            admin.execute("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE usename=%s", (login,))
            closed = admin.execute(
                "SELECT NOT rolcanlogin AND NOT EXISTS (SELECT FROM pg_catalog.pg_stat_activity WHERE usename=%s) "
                "FROM pg_catalog.pg_roles WHERE rolname=%s", (login, login)).fetchone()
            if closed != (True,):
                raise ValueError("inspection login or session remains")
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(db,ident))
            admin.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT -1").format(db))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO PUBLIC").format(db))
    raw = (initial/"approval.json").read_bytes()
    with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
        if reconcile(admin, json.loads(raw)["operation"], digest(raw)) != "RECORDED_FULL_RESTORE_CLOSED":
            raise ValueError("first record was not committed")


def independent_restore(request, initial):
    '''Exercise an independent full PG archive in an isolated hosted database.'''
    from uuid import uuid4
    from psycopg.conninfo import make_conninfo
    from node_transition_approval import TRUST

    home = Path(request["workspace"])/"operator/independent"
    home.mkdir(mode=0o700)
    dsn = request["database"]["dsn"]
    info = conninfo_to_dict(dsn)
    service = os.environ.get("TRANSITION_FIXTURE_POSTGRES_CONTAINER") or ("sv5h-"+request["runId"]+"-pg")
    target = "restore_" + uuid4().hex
    cmd = ["docker","exec","-i","-e","PGPASSWORD",service]
    env = dict(os.environ,PGPASSWORD=info["password"])
    query = "SELECT tenant_id,node_id,status,recovery_epoch FROM inv.nodes ORDER BY tenant_id,node_id"
    with psycopg.connect(dsn,autocommit=True) as admin:
        oid, system = admin.execute("SELECT oid,(pg_control_system()).system_identifier::text FROM pg_database WHERE datname=current_database()").fetchone()
        rows = admin.execute(query).fetchall()
        archive=home/"baseline.dump"
        with os.fdopen(os.open(archive,os.O_RDWR|os.O_CREAT|os.O_EXCL,0o600),"w+b") as stream:
            subprocess.run([*cmd,"pg_dump","-U","postgres","-Fc",info["dbname"]],stdin=subprocess.DEVNULL,
                           stdout=stream,env=env,check=True)
            os.fsync(stream.fileno())
            stream.seek(0)
            import hashlib
            sha=hashlib.file_digest(stream,"sha256").hexdigest()
            stream.seek(0)
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
            try:
                subprocess.run([*cmd,"pg_restore","-U","postgres","--exit-on-error","-d",target],
                               stdin=stream,env=env,check=True)
                with psycopg.connect(make_conninfo(dsn,dbname=target)) as restored:
                    if not rows or restored.execute(query).fetchall()!=rows:
                        raise ValueError("independent restore inventory differs")
                    if restored.execute("SELECT count(*) FROM sv_transition.first_records").fetchone()!=(0,):
                        raise ValueError("unexpected first record")
            finally:
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
    raw=(initial/"approval.json").read_bytes()
    operation=json.loads(raw)["operation"]
    body=json.dumps(dict(purpose="pc3-independent-restore/v1",operation=operation,
                         approvalSHA256=digest(raw),backupSHA256=sha,restoreResult="verified",
                         databaseOid=oid,systemIdentifier=system),sort_keys=True).encode()
    private_write(home/"backup.sha256",sha.encode())
    private_write(home/"verified.json",body)
    private_write(TRUST/"restore-verifications"/(operation+".sha256"),digest(body).encode())
