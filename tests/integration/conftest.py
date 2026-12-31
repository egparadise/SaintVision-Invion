"""Real PostgreSQL, unique disposable database; never reset an existing schema."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest
from inv.db import Database
from inv.ids import new_id
from inv.runs import RunStore
from inv.leases import LeaseStore

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from db_provision import provision_disposable_database  # noqa: E402
from db_integrity import database_integrity_violations  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Attach synthetic Node diagnostics (codes and counts, no text) to a failed phase only."""
    outcome = yield
    report = outcome.get_result()
    import node_diagnostics

    try:
        if report.failed and node_diagnostics.ACTIVE:
            report.sections.append(("synthetic Node diagnostics (codes and counts only)", node_diagnostics.report()))
    except Exception as exc:  # noqa: BLE001 - the test's own failure must stay the reported one
        report.sections.append(("synthetic Node diagnostics unavailable", type(exc).__name__))
    finally:
        if call.when == "teardown":
            node_diagnostics.ACTIVE.clear()


@pytest.fixture(scope="session")
def postgres_admin_dsn():
    return os.getenv("INV_TEST_ADMIN_DSN")


@pytest.fixture(scope="session")
def postgres(request, postgres_admin_dsn):
    admin = postgres_admin_dsn
    if not admin:
        if os.getenv("CI"):
            pytest.fail("CI requires INV_TEST_ADMIN_DSN; DB tests must not be skipped")
        pytest.skip("Set INV_TEST_ADMIN_DSN to a disposable PostgreSQL 16+ test server")
    name = "inv_test_" + uuid4().hex
    role = "inv_app_" + uuid4().hex[:20]
    password = uuid4().hex
    owner = make_conninfo(admin, dbname=name)
    runtime = make_conninfo(owner, user=role, password=password)
    lock_wait_diagnostic = os.getenv("INV_S05_LOCK_WAIT_DIAGNOSTIC") == "1"
    fk_dropped_control = os.getenv("INV_S05_LOCK_WAIT_PHASE") == "fk-dropped"

    def create_database():
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            if lock_wait_diagnostic:
                conn.execute(
                    sql.SQL("ALTER DATABASE {} SET log_lock_waits = on").format(
                        sql.Identifier(name)
                    )
                )
                conn.execute(
                    sql.SQL("ALTER DATABASE {} SET deadlock_timeout = '10ms'").format(
                        sql.Identifier(name)
                    )
                )

    def create_role():
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )

    def prepare():
        # Test the real Alembic entry point as well as all SQL functions/constraints.
        from sqlalchemy.engine import URL

        info = psycopg.conninfo.conninfo_to_dict(owner)
        url = URL.create(
            "postgresql+psycopg",
            username=info.get("user"),
            password=info.get("password"),
            host=info.get("host"),
            port=int(info.get("port", 5432)),
            database=name,
        )
        env = {
            **os.environ,
            "INV_MIGRATION_DSN": url.render_as_string(hide_password=False),
            "INV_DATABASE_URL": url.render_as_string(hide_password=False),
        }
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", getattr(request, "param", "head")],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )
        # Migration errors can contain credentials: never include subprocess output.
        assert result.returncode == 0, "Alembic migration failed (credential-bearing diagnostics suppressed)"
        with psycopg.connect(owner) as conn:
            # Use the production migration's least-privilege group, not a test-only
            # permission recipe which could hide a missing deployment grant.
            conn.execute(sql.SQL("GRANT inv_kernel TO {}").format(sql.Identifier(role)))
            if lock_wait_diagnostic:
                conn.execute("CREATE EXTENSION IF NOT EXISTS pgrowlocks")
                conn.execute("REVOKE EXECUTE ON FUNCTION pgrowlocks(text) FROM PUBLIC")
                if fk_dropped_control:
                    constraints = conn.execute(
                        """SELECT c.conname FROM pg_constraint c
                        WHERE c.contype='f'
                          AND c.conrelid='inv.idempotency'::regclass
                          AND c.confrelid='inv.projects'::regclass"""
                    ).fetchall()
                    assert len(constraints) == 1, (
                        "diagnostic control requires exactly one idempotency->projects FK"
                    )
                    conn.execute(
                        sql.SQL("ALTER TABLE inv.idempotency DROP CONSTRAINT {}").format(
                            sql.Identifier(constraints[0][0])
                        )
                    )
        return SimpleNamespace(
            owner=owner,
            runtime=runtime,
            database_name=name,
            runtime_role=role,
            lock_wait_diagnostic=lock_wait_diagnostic,
            fk_dropped_control=fk_dropped_control,
        )

    def drop_database():
        assert name.startswith("inv_test_") and len(name) == 41  # only this run's unique name
        # Session-end audit: a test that left the shared database physically
        # inconsistent (FK orphan, CHECK violation, disabled trigger) fails the
        # session here, after every test ran and before the evidence is dropped.
        # The drop itself is never skipped because of a finding.
        try:
            findings = database_integrity_violations(owner)
        except Exception as audit_error:  # noqa: BLE001 -- audited below, never hides the drop
            findings = [{"kind": "audit-error", "error": type(audit_error).__name__}]
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        assert not findings, f"disposable database was left physically inconsistent by a test: {findings}"

    def drop_role():
        assert role.startswith("inv_app_")
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))

    # Cleanup structure is entered before the first allocation; only resources that were
    # actually created are dropped, each independently (VB-FIX-01).
    yield from provision_disposable_database(
        create_database=create_database, create_role=create_role,
        prepare=prepare, drop_database=drop_database, drop_role=drop_role,
    )


@pytest.fixture
def env(postgres, request):
    empty = getattr(request, "param", None) == "empty_resources"
    epoch = str(uuid4())
    tenant = str(uuid4())
    other = str(uuid4())
    project = new_id("prj")
    node = new_id("nod")
    resource = new_id("res")
    with psycopg.connect(postgres.owner) as conn:
        conn.execute(
            "INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
            (epoch,),
        )
        conn.execute(
            "INSERT INTO inv.tenants VALUES (%s,'synthetic'),(%s,'other')",
            (tenant, other),
        )
        conn.execute("INSERT INTO inv.projects VALUES (%s,%s)", (tenant, project))
        conn.execute(
            "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES (%s,%s,'online',%s,0)",
            (tenant, node, epoch),
        )
        if not empty:
            conn.execute(
                "INSERT INTO inv.resources VALUES (%s,%s,%s,'cpu',10,10)",
                (tenant, resource, node),
            )
    db = Database(postgres.runtime, recovery_epoch=epoch)
    return SimpleNamespace(
        **vars(postgres),
        empty_resources=empty,
        db=db,
        epoch=epoch,
        tenant=tenant,
        other=other,
        project=project,
        node=node,
        resource=resource,
        runs=RunStore(db),
        leases=LeaseStore(db),
    )
