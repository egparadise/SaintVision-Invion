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


def admit(request, initial):
    home = Path(request["workspace"]) / "operator"
    state = home / "first-record"
    state.mkdir(mode=0o700)
    (state / "attempts").mkdir(mode=0o700)
    details = conninfo_to_dict(request["database"]["dsn"])
    if os.getenv("GITHUB_ACTIONS") != "true" or details["host"] != "127.0.0.1" or details["dbname"] != "postgres":
        raise ValueError("dedicated hosted database required")
    # Keep diagnostics out of the guard database and its relation inventory.
    with psycopg.connect(request["database"]["dsn"], dbname="template1", autocommit=True) as inspect_db:
        inspect_db.execute("CREATE EXTENSION pg_walinspect")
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
            admin.execute("REVOKE CONNECT ON DATABASE postgres FROM PUBLIC")
            admin.execute("ALTER DATABASE postgres CONNECTION LIMIT 1")
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE postgres TO {}").format(ident))
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} VALID UNTIL {}").format(
                ident, sql.Literal(verifier), sql.Literal(expiry.isoformat())))
        if os.environ.get("BOUNDARY") == "issuer-two-hosts":
            admin.execute("VACUUM (FREEZE)")
        admin.execute("CHECKPOINT")
        # Measure quiescence before choosing the baseline. Later refusal is final.
        deadline = time.monotonic()+80
        stable_since = time.monotonic()
        observed = admin.execute("SELECT pg_current_wal_insert_lsn()").fetchone()
        while time.monotonic()-stable_since < 22:
            if time.monotonic() >= deadline:
                raise ValueError("fixture WAL did not settle before baseline")
            time.sleep(1)
            current = admin.execute("SELECT pg_current_wal_insert_lsn()").fetchone()
            if current != observed:
                observed,stable_since = current,time.monotonic()
    env = dict(os.environ, PGHOST=details["host"], PGPORT=details["port"], PGUSER=login,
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
            positions = Path("/var/lib/transition-interruption/fence-positions").read_text().splitlines()
            if len(positions) >= 2 and positions[-2] != positions[-1]:
                with psycopg.connect(request["database"]["dsn"], dbname="template1", autocommit=True) as diagnostic:
                    summary = diagnostic.execute("""
                        SELECT resource_manager, record_type, count(*) FROM
                        pg_get_wal_records_info(%s::pg_lsn, %s::pg_lsn) GROUP BY 1,2 ORDER BY 1,2
                    """, (positions[-2],positions[-1])).fetchall()
                    with Path("/var/lib/transition-interruption/diagnostic.log").open("a") as output:
                        for manager, kind, count in summary:
                            if re.fullmatch(r"[A-Za-z0-9_+ -]+", manager+kind):
                                print("scan WAL",manager,kind,int(count),file=output)
            raise ValueError(safe)
    try:
        rejected = False
        for scan, name in enumerate(("before", "comparison-only"), start=1):
            try:
                execute("baseline", "--output", state/name)
                verdict = "accepted"
            except ValueError as exc:
                if str(exc) != "First-record admission refused (DURING_SCAN_CHANGE).":
                    raise
                rejected = True
                verdict = "DURING_SCAN_CHANGE"
            with Path("/var/lib/transition-interruption/diagnostic.log").open("a") as output:
                print("synthetic baseline",scan,verdict,file=output)
        if rejected:
            raise ValueError("original strict baseline refused")

        recovery_set(request, create=True, inspection=(login, reader, password))
        execute("seal", "--before", state/"before", "--output", state/"sealed", "--recovery", home/"recovery")
        execute("insert", "--approval", initial/"approval.json", "--signature", initial/"approval.sig",
                "--attempts", state/"attempts", "--recovery", home/"recovery", "--sealed", state/"sealed",
                "--confirm", CONFIRM)
    finally:
        with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
            admin.execute("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE usename=%s", (login,))
            if admin.execute("SELECT EXISTS(SELECT FROM pg_stat_activity WHERE usename=%s)", (login,)).fetchone() != (False,):
                raise ValueError("inspection session remains")
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE postgres FROM {}").format(ident))
            admin.execute("ALTER DATABASE postgres CONNECTION LIMIT -1")
            admin.execute("GRANT CONNECT ON DATABASE postgres TO PUBLIC")
    raw = (initial/"approval.json").read_bytes()
    with psycopg.connect(request["database"]["dsn"], autocommit=True) as admin:
        if reconcile(admin, json.loads(raw)["operation"], digest(raw)) != "RECORDED_FULL_RESTORE_CLOSED":
            raise ValueError("first record was not committed")
