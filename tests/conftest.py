"""Test fixtures.

Tests that need PostgreSQL are marked ``postgres`` and skip with a stated reason
when ``INV_TEST_ADMIN_DSN`` is absent. A skipped test is reported as
``not_run``, never as a pass — the DB behaviour under test (RLS, NULLS NOT
DISTINCT, partition routing) has no meaningful substitute.
"""

from __future__ import annotations

import datetime as dt
import os
import uuid
import secrets
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from db_login import application_test_engine
from frozen_clock import FROZEN_NOW, frozen_clock_span_months

TEST_DB_ENV = "INV_TEST_DATABASE_URL"
#: Migration-owned permission group; tests never change its login or password.
APP_ROLE = "inv_app"


@pytest.fixture
def mock_playwright_api(monkeypatch):
    """Expose a scoped patch target for mocked browser and preflight tests."""
    package = types.ModuleType("playwright")
    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = None
    package.sync_api = api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)


def pytest_configure(config):
    config.addinivalue_line("markers", "postgres: requires a live PostgreSQL instance")


_NO_SKIP_TEST_MODULES = {
    (Path(__file__).resolve().parent / name).resolve()
    for name in (
        "test_recovery_drill_prerequisites.py",
        "test_db_login_teardown.py",
        "test_vf_docker.py",
        "test_credential_conformance.py",
    )
}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Pure model/monkeypatch guard files have no valid skip condition."""
    outcome = yield
    report = outcome.get_result()
    if report.skipped and Path(str(item.path)).resolve() in _NO_SKIP_TEST_MODULES:
        report.outcome = "failed"
        report.longrepr = (
            f"Unexpected skip in {Path(str(item.path)).name}; "
            "this module is isolated and must fail visibly instead. "
            f"Original skip: {report.longrepr}"
        )


@pytest.fixture(scope="session")
def test_admin_dsn() -> str:
    """Shared prerequisite; local absence skips, CI absence fails."""
    admin = os.environ.get("INV_TEST_ADMIN_DSN")
    if not admin:
        if os.environ.get("CI"):
            pytest.fail("CI requires INV_TEST_ADMIN_DSN for the combined backend suite")
        pytest.skip("INV_TEST_ADMIN_DSN is absent; PostgreSQL tests not run")
    return admin


@pytest.fixture(scope="session")
def database_url(test_admin_dsn) -> str:
    # Always allocate our own database. Never DROP SCHEMA in an operator's DB.
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from sqlalchemy.engine import URL

    admin = test_admin_dsn
    name = "inv_backend_test_" + uuid.uuid4().hex
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    info = conninfo_to_dict(admin)
    url = URL.create(
        "postgresql+psycopg",
        username=info.get("user"),
        password=info.get("password"),
        host=info.get("host"),
        port=int(info.get("port", 5432)),
        database=name,
    )
    findings = None
    try:
        yield url.render_as_string(hide_password=False)
        # Session-end audit (same rule as tests/integration): no FK orphan, no CHECK
        # violation, no disabled trigger may survive a test in the shared database.
        from db_integrity import database_integrity_violations

        try:
            findings = database_integrity_violations(make_conninfo(admin, dbname=name))
        except Exception as audit_error:  # noqa: BLE001 -- reported below, never hides the drop
            findings = [{"kind": "audit-error", "error": type(audit_error).__name__}]
    finally:
        assert name.startswith("inv_backend_test_") and len(name) == 49
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
    assert not findings, f"disposable database was left physically inconsistent by a test: {findings}"


@pytest.fixture(scope="session")
def owner_engine(database_url):
    """Engine connected as the schema owner. Used only to run migrations."""
    engine = create_engine(database_url, future=True)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def migrated(owner_engine, database_url):
    """Run the Alembic migration once for the session."""
    from alembic import command
    from alembic.config import Config

    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("INV_DATABASE_URL", database_url)
        patch.setenv("INV_MIGRATION_DSN", database_url)
        command.upgrade(config, "head")

    # The product migration intentionally provisions partitions from the wall-clock
    # month forward. This disposable test database also uses fixed historical
    # clocks so assertions stay deterministic: FROZEN_NOW, and per-module NOW values
    # pinned to later months (2026-10 today). Provisioning only FROZEN_NOW's month
    # left every month between it and the wall clock unroutable once the calendar
    # passed them -- on 2026-11-01 every 2026-10 fixture write failed with "no
    # partition of relation ... found for row". So provision the whole span from
    # FROZEN_NOW's month through the current month. This is test-database setup
    # only: product migrations, the CR-06 no-DEFAULT rule, and retention are unchanged.
    from saintvision.db.partitions import ensure_partitions

    with owner_engine.begin() as connection:
        ensure_partitions(
            connection, now=FROZEN_NOW, lead_months=frozen_clock_span_months()
        )
    return True




@pytest.fixture(scope="session")
def app_engine(migrated, database_url, owner_engine):
    """Real non-owner login; actual inherited migration grants and RLS apply."""
    with application_test_engine(database_url, owner_engine) as engine:
        yield engine


@pytest.fixture
def clean_tables(app_engine, owner_engine):
    """Empty every table between tests, as the owner (RLS would block the app).

    The list is derived from the model metadata rather than typed out. A
    hardcoded one went stale the moment S03 and S09 added tables, and the
    symptom was a later test seeing an earlier test's rows — which read as a
    product bug rather than a fixture bug.
    """
    from saintvision.db.base import Base
    from saintvision.db import models  # noqa: F401  (registers the tables)

    tables = [t.name for t in Base.metadata.sorted_tables]
    with owner_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))
    yield


@pytest.fixture
def app_sessionmaker(app_engine):
    return sessionmaker(bind=app_engine, expire_on_commit=False, future=True)


@pytest.fixture
def two_tenants(owner_engine, clean_tables):
    """Two tenants with one user each, inserted as the owner.

    Seeded outside RLS on purpose: the point of the isolation tests is what the
    *application* role can see, and seeding through it would beg the question.
    """
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    now = dt.datetime.now(dt.timezone.utc)
    with owner_engine.begin() as connection:
        for tenant, slug in ((tenant_a, "alpha"), (tenant_b, "beta")):
            connection.execute(
                text(
                    "INSERT INTO tenants (tenant_id, slug, display_name, created_at) "
                    "VALUES (:t, :s, :d, :n)"
                ),
                {"t": tenant, "s": slug, "d": slug.title(), "n": now},
            )
    return tenant_a, tenant_b


@pytest.fixture
def frozen_now() -> dt.datetime:
    """A fixed instant, so ordering assertions do not depend on wall clock."""
    return FROZEN_NOW
