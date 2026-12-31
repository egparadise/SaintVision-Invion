"""The recovery rehearsal as an operator runs it: command line, installed ledger, recorded result."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from inv.dispatch import DeliveryQueue
from inv.ids import new_id
from test_approvals import approval  # noqa: F401
from test_dispatch_queue import queued
from test_tool_admission import gateway  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
OPERATOR = "sv_transition_op"
pytestmark = [pytest.mark.postgres, pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")]


def query(dsn, text, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(text, params)
        return cursor.fetchall() if cursor.description else None


def command(dsn, *args, **env):
    detail = conninfo_to_dict(dsn)
    full = {**os.environ, "PGHOST": detail["host"], "PGPORT": str(detail["port"]), "PGUSER": detail["user"],
            "PGPASSWORD": detail["password"], "PGDATABASE": detail["dbname"], **env}
    return subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, env=full, capture_output=True, text=True)


def installed(a):
    """The database after the ledger installation, with one approved and delivered execution in it."""
    queued(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant, command_id=a.command["commandId"]).operation == "execute"
    if not query(a.e.owner, "SELECT 1 FROM pg_roles WHERE rolname=%s", (OPERATOR,)):
        query(a.e.owner, f"CREATE ROLE {OPERATOR} LOGIN NOINHERIT")
    name = conninfo_to_dict(a.e.owner)["dbname"]
    query(a.e.owner, f'GRANT CREATE ON DATABASE "{name}" TO {OPERATOR}')
    for action in ("install", "sync-reader"):
        done = command(a.e.owner, "tools/install_transition_guards.py", action, "--ledger-owner", OPERATOR)
        assert done.returncode == 0, (action, done.stderr[-1500:])
    ready = query(a.e.owner, "SELECT to_regprocedure('sv_transition.renewal_departure_read(uuid,uuid,text)') IS NOT NULL")
    print("revision", query(a.e.owner, "SELECT version_num FROM public.alembic_version"), "extension", ready)
    assert ready == [(True,)]


def separate():
    """An empty server of its own; only the role list is copied, without passwords."""
    name = "rehearsal-" + uuid4().hex[:8]
    subprocess.run(["docker", "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=isolated", "-p", "127.0.0.1:5544:5432",
                    "postgres:16"], check=True, capture_output=True)
    dsn = "postgresql://postgres:isolated@127.0.0.1:5544/postgres"
    for _ in range(60):
        try:
            query(dsn, "SELECT 1"); break
        except psycopg.OperationalError:
            time.sleep(1)
    source = os.environ["INV_TEST_ADMIN_DSN"]
    roles = subprocess.run(["pg_dumpall", "--roles-only", "--no-role-passwords", "-d", source], check=True, capture_output=True, text=True).stdout
    roles = "\n".join(line for line in roles.splitlines() if line != "CREATE ROLE postgres;")
    subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", dsn], input=roles, check=True, text=True, stdout=subprocess.DEVNULL)
    return name, dsn


SHOWN = ("restoreExitCode", "restoreError", "transitionRebound", "transitionRebindError", "integrityVerified", "fencingVerified",
         "privilegesRestored", "authorisationChanged", "definerFunctionsSafe", "serviceResumed", "tablesWithDifferentCounts",
         "tablesWithDifferentContent", "tablesUnreadable", "measuredRpoSeconds", "measuredRtoSeconds", "backupBytes",
         "rehearsalCleanupProblems", "leftoverRoles", "abandonedRehearsals", "drillId", "acceptance", "status", "error")


def drill(source, admin, *extra, profile="transition"):
    done = command(source, "tools/recovery_drill.py", "--json", "--definer-profile", profile, "--transition-operator", OPERATOR, *extra,
                   INV_RECOVERY_SOURCE_DSN=source, INV_RECOVERY_ADMIN_DSN=admin)
    report = json.loads(done.stdout)
    print(done.returncode, json.dumps({k: report[k] for k in SHOWN if k in report}, ensure_ascii=False), flush=True)
    print("   definer", report.get("definerFunctions"), done.stderr[-300:])
    return done.returncode, report


def traces(admin):
    return (query(admin, "SELECT datname FROM pg_database WHERE datname LIKE 'inv_drill%'"),
            query(admin, "SELECT rolname FROM pg_roles ORDER BY 1"))


def readiness(a):
    done = command(a.e.owner, "tools/operational_readiness.py", "--dsn-env", "INV_READINESS_DSN", "--tenant", a.e.tenant,
                   "--acceptance-evidence", "--json", INV_READINESS_DSN=a.e.owner)
    return json.loads(done.stdout)["acceptanceEvidence"]["blockers"]


def test_rehearsal_and_record(gateway):  # noqa: F811
    a = gateway
    installed(a)
    source, admin = a.e.owner, os.environ["INV_TEST_ADMIN_DSN"]
    before = traces(admin)
    print("== the server of the source")
    code, report = drill(source, admin)
    same = code == 0 and report["acceptance"]["passed"]
    assert traces(admin) == before
    print("== another server with the same roles")
    name, other = separate()
    try:
        start = traces(other)
        code, report = drill(source, other)
        apart = code == 0 and report["acceptance"]["passed"]
        assert traces(other) == start and traces(admin) == before
        assert "recovery drill" in " ".join(readiness(a))
        print("== recorded while a Node keeps updating its row")
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                query(source, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()"); time.sleep(.05)
        thread = threading.Thread(target=beat); thread.start()
        user = new_id("usr")
        try:
            code, report = drill(source, other, "--tenant", a.e.tenant, "--user", user)
        finally:
            stop.set(); thread.join()
        rows = query(source, "SELECT drill_id,outcome,met_targets,measured_rpo_seconds,measured_rto_seconds,integrity_verified,fencing_verified,"
                             "performed_by_user_id,backup_id,evidence_id,notes FROM public.recovery_drills")
        print("recorded", code, rows)
        blockers = readiness(a)
        print("remaining blockers", blockers)
        recorded = code == 0 and len(rows) == 1 and rows[0][1:3] == ("passed", True) and rows[0][0] == report["drillId"] \
            and not [b for b in blockers if "recovery drill" in b]
        print("== wrong profile, no record")
        code, report = drill(source, other, profile="base")
        wrong = code == 1 and not report["acceptance"]["passed"]
        print("== a table that gains rows during the rehearsal")
        stop.clear()

        def grow():
            while not stop.is_set():
                query(source, "INSERT INTO inv.tenants VALUES (%s,'growing')", (str(uuid4()),)); time.sleep(.02)
        thread = threading.Thread(target=grow); thread.start()
        try:
            code, report = drill(source, other)
        finally:
            stop.set(); thread.join()
        growing = code == 1 and "inv.tenants" in report["tablesWithDifferentCounts"]
        assert len(query(source, "SELECT 1 FROM public.recovery_drills")) == 1
        print(dict(same=same, apart=apart, recorded=recorded, wrong=wrong, growing=growing))
        assert same and apart and recorded and wrong and growing
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
