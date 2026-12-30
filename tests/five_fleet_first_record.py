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


def wait_for_fixture_quiet(admin):
    """Wait before taking the baseline. Never retry a refused admission."""
    deadline = time.monotonic() + 120
    quiet_since = time.monotonic()
    query = "SELECT pg_current_wal_insert_lsn()"
    previous = admin.execute(query).fetchone()
    changes = 0
    while time.monotonic() < deadline:
        time.sleep(1)
        current = admin.execute(query).fetchone()
        now = time.monotonic()
        if current != previous:
            previous = current
            quiet_since = now
            changes += 1
        elif now - quiet_since >= 35:
            print(f"Fixture WAL preflight ready, quiet for 35 seconds, changed samples={changes}", flush=True)
            return
    raise ValueError(f"Fixture WAL preflight timed out before admission, changed samples={changes}")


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
    cli = [sys.executable, str(ROOT/"tools/node_first_record_command.py")]
    def execute(action, *args):
        result = subprocess.run([*cli, action, *common, *map(str, args)], env=env, capture_output=True)
        if result.returncode:
            safe = result.stdout.strip().decode("ascii", "replace")
            import re
            if not re.fullmatch(r"First-record admission refused \([A-Za-z_]+\)\.", safe):
                safe = "first-record command failed"
            raise ValueError(safe)
    try:
        with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
            admin.execute("VACUUM (FREEZE)")
            admin.execute("CHECKPOINT")
            if details["dbname"].startswith("fixture_"):
                wait_for_fixture_quiet(admin)
        print("First-record admission starting, one attempt", flush=True)
        execute("baseline", "--output", state/"before")
        recovery_set(request, create=True, inspection=(login, reader, password))
        execute("seal", "--before", state/"before", "--output", state/"sealed", "--recovery", home/"recovery")
        execute("insert", "--approval", initial/"approval.json", "--signature", initial/"approval.sig",
                "--attempts", state/"attempts", "--recovery", home/"recovery", "--sealed", state/"sealed",
                "--confirm", CONFIRM)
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
