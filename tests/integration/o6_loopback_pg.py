"""A loopback-local disposable PostgreSQL for the O6 reader tests.

The O6 producer accepts only an explicit numeric loopback host and requires the
server to observe the session on that address with a loopback client.  Neither
rule is relaxed for tests.  Hosted CI names its PostgreSQL service ``localhost``
and reaches it through a published container port, where the server observes
bridge addresses.  So the reader modules resolve the configured name to its
numeric loopback address and, when the configured server still cannot observe
a local session, provision their own disposable cluster on 127.0.0.1 from the
PostgreSQL binaries on the machine.  Nothing is skipped: without binaries the
fixture fails and says why.

The module-scoped ``database_url``/``owner_engine``/``migrated``/``app_engine``
below shadow the session fixtures of ``tests/conftest.py`` only in the modules
that import them.  They follow the same lifecycle: an own
``inv_backend_test_`` database, the full migration, the same partition span,
a real non-owner application login and the closing integrity audit.
"""

from __future__ import annotations

from contextlib import contextmanager
import glob
import ipaddress
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import uuid

import pytest
from sqlalchemy import create_engine

from db_login import application_test_engine
from frozen_clock import FROZEN_NOW, frozen_clock_span_months

OWNER = "o6_loopback_owner"


def _pinned_host(host):
    """The numeric loopback address a host names, or None when it is not loopback-only."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        found = {
            ipaddress.ip_address(info[4][0])
            for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }
        if not found or not all(item.is_loopback for item in found):
            return None
        address = min(found, key=lambda item: (item.version, item))
    return str(address) if address.is_loopback else None


def loopback_dsn(engine):
    """Producer DSN for a disposable test login, pinned to a numeric loopback host.

    A name that resolves to any nonlocal address is left as it is, and the
    producer refuses it.
    """
    url = engine.url.set(drivername="postgresql")
    try:
        ipaddress.ip_address(url.host)
    except ValueError:
        pinned = _pinned_host(url.host)
        if pinned:
            url = url.set(host=pinned)
    return url.render_as_string(hide_password=False)


def observed_addresses(**conninfo):
    """(expected server, observed server, observed client) for one real session."""
    import psycopg

    with psycopg.connect(**conninfo, connect_timeout=5) as conn:
        server, client = conn.execute(
            "SELECT host(inet_server_addr()), host(inet_client_addr())"
        ).fetchone()
    return server, client


def is_local_session(hostaddr, server, client):
    if not (server and client):
        return False
    return (
        ipaddress.ip_address(server) == ipaddress.ip_address(hostaddr)
        and ipaddress.ip_address(client).is_loopback
    )


def require_loopback_session(dsn):
    """Fail, never skip, when the server cannot observe a local reader session."""
    from psycopg.conninfo import conninfo_to_dict
    from tools import collect_o6_window as producer

    opts = producer.connection_options(dsn, conninfo_to_dict(dsn)["dbname"])
    opts.pop("connect_timeout")
    server, client = observed_addresses(**opts)
    if not is_local_session(opts["hostaddr"], server, client):
        pytest.fail(
            f"the O6 reader at {opts['hostaddr']} reached a server that observes server address "
            f"{server} and client address {client}; the producer requires a loopback-local "
            "PostgreSQL"
        )


def _local_server_reason(admin_dsn):
    """None when the configured server observes a numeric-loopback session as local."""
    from psycopg.conninfo import conninfo_to_dict

    info = conninfo_to_dict(admin_dsn)
    host = info.get("host") or "localhost"
    try:
        pinned = _pinned_host(host)
    except OSError as exc:
        return f"host {host!r} does not resolve ({type(exc).__name__})"
    if not pinned:
        return f"host {host!r} is not loopback-only"
    try:
        server, client = observed_addresses(**dict(info, host=pinned, hostaddr=pinned))
    except Exception as exc:  # noqa: BLE001 -- the reason is reported, never hidden
        return f"{pinned} did not accept a session ({type(exc).__name__})"
    if not is_local_session(pinned, server, client):
        return f"a session to {pinned} is observed as server {server}, client {client}"
    return None


def _postgres_bindir():
    exe = ".exe" if os.name == "nt" else ""
    configured = os.environ.get("INV_TEST_O6_PG_BINDIR")
    if configured:
        candidates = [configured]
    else:
        found = shutil.which("pg_ctl")
        candidates = [os.path.dirname(found)] if found else []

        def major(path):
            name = Path(path).parent.name
            return int(name) if name.isdigit() else -1

        candidates += sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=major, reverse=True)
    for candidate in candidates:
        if all((Path(candidate) / f"{tool}{exe}").is_file() for tool in ("initdb", "pg_ctl")):
            return Path(candidate)
    return None


@contextmanager
def disposable_loopback_cluster(workdir, reason):
    bindir = _postgres_bindir()
    if bindir is None:
        pytest.fail(
            f"the configured PostgreSQL cannot host the O6 reader ({reason}) and no PostgreSQL "
            "binaries were found for a loopback-local disposable cluster; set "
            "INV_TEST_O6_PG_BINDIR or put pg_ctl on PATH"
        )
    data, pwfile, log = workdir / "data", workdir / "pw", workdir / "postgres.log"
    password = secrets.token_hex(24)
    pwfile.write_text(password + "\n", encoding="utf-8")
    try:
        subprocess.run(
            [bindir / "initdb", "-D", data, "-U", OWNER, "--pwfile", pwfile,
             "-A", "scram-sha-256", "--locale=C", "--encoding=UTF8"],
            check=True, capture_output=True, timeout=120,
        )
    finally:
        pwfile.unlink()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    # No pipes: the postmaster would inherit them and keep run() waiting for EOF.
    # Its output goes to the log, which a failure reports.
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started = subprocess.run(
        [bindir / "pg_ctl", "-D", data, "-l", log, "-w", "-t", "60", "-o",
         f"-h 127.0.0.1 -p {port} -c unix_socket_directories= -c max_connections=100", "start"],
        timeout=120, **quiet,
    )
    if started.returncode:
        tail = log.read_text(encoding="utf-8", errors="replace")[-2000:] if log.exists() else ""
        pytest.fail(f"the loopback-local disposable PostgreSQL did not start:\n{tail}")
    try:
        yield f"postgresql://{OWNER}:{password}@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run(
            [bindir / "pg_ctl", "-D", data, "-m", "fast", "-w", "-t", "60", "stop"],
            check=True, timeout=120, **quiet,
        )
        shutil.rmtree(data, ignore_errors=True)


@pytest.fixture(scope="module")
def o6_admin_dsn(test_admin_dsn, tmp_path_factory):
    reason = _local_server_reason(test_admin_dsn)
    if reason is None:
        yield test_admin_dsn
        return
    with disposable_loopback_cluster(tmp_path_factory.mktemp("o6-loopback-pg"), reason) as dsn:
        yield dsn


@pytest.fixture(scope="module")
def database_url(o6_admin_dsn):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from sqlalchemy.engine import URL

    from db_integrity import database_integrity_violations

    admin = o6_admin_dsn
    name = "inv_backend_test_" + uuid.uuid4().hex
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    info = conninfo_to_dict(admin)
    host = info.get("host")
    url = URL.create(
        "postgresql+psycopg",
        username=info.get("user"),
        password=info.get("password"),
        host=_pinned_host(host) or host,
        port=int(info.get("port", 5432)),
        database=name,
    )
    findings = None
    try:
        yield url.render_as_string(hide_password=False)
        try:
            findings = database_integrity_violations(make_conninfo(admin, dbname=name))
        except Exception as audit_error:  # noqa: BLE001 -- reported below, never hides the drop
            findings = [{"kind": "audit-error", "error": type(audit_error).__name__}]
    finally:
        assert name.startswith("inv_backend_test_") and len(name) == 49
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
    assert not findings, f"disposable database was left physically inconsistent by a test: {findings}"


@pytest.fixture(scope="module")
def owner_engine(database_url):
    engine = create_engine(database_url, future=True)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def migrated(owner_engine, database_url):
    from alembic import command
    from alembic.config import Config

    from saintvision.db.partitions import ensure_partitions

    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("INV_DATABASE_URL", database_url)
        patch.setenv("INV_MIGRATION_DSN", database_url)
        command.upgrade(config, "head")
    with owner_engine.begin() as connection:
        ensure_partitions(connection, now=FROZEN_NOW, lead_months=frozen_clock_span_months())
    return True


@pytest.fixture(scope="module")
def app_engine(migrated, database_url, owner_engine):
    with application_test_engine(database_url, owner_engine) as engine:
        yield engine
