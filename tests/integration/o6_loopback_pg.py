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

Every privileged administrator operation (the locality check, CREATE
DATABASE, the integrity audit and DROP DATABASE) uses one canonical
conninfo whose ``host`` and ``hostaddr`` are the same verified numeric
loopback address with an explicit port.  Selectors that could make libpq
reach a different endpoint are rejected before any connection: a
``hostaddr`` (or ``PGHOSTADDR``) that is not an address of the host, a
``PGHOSTADDR`` that differs from the DSN's ``hostaddr``, several hosts,
addresses or ports, a missing host, and service files.  The database URL
used by SQLAlchemy (owner engine, migration, partition DDL, application and
reader logins) names the verified address as its host and carries it as an
explicit ``hostaddr``, so every derived connection reaches the same endpoint.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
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
    if dict(url.query) == {"hostaddr": url.host}:
        # The fixture's own pin; the producer sets hostaddr to the host itself
        # and refuses any DSN query.
        url = url.set(query={})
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

    with psycopg.connect(**{"connect_timeout": 5, **conninfo}) as conn:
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


class EndpointConflict(ValueError):
    """The administrator DSN selects more than one effective endpoint."""


@dataclass(frozen=True)
class AdminEndpoint:
    """The canonical administrator conninfo and the numeric address it is pinned to."""

    conninfo: str
    address: str | None  # None: the host is not loopback-only, so it is never used
    port: str


def _addresses(host):
    """Every address a host names; a numeric host names itself."""
    try:
        return {ipaddress.ip_address(host)}
    except ValueError:
        return {
            ipaddress.ip_address(info[4][0])
            for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        }


def admin_endpoint(admin_dsn):
    """Resolve the one endpoint an administrator DSN selects, without connecting.

    Raises EndpointConflict when libpq could reach an endpoint other than the
    one returned.  ``address`` is None for a host that is not loopback-only:
    such a server is never used, and the disposable cluster takes its place.
    """
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    info = conninfo_to_dict(admin_dsn)
    if "service" in info or any(os.environ.get(k) for k in ("PGSERVICE", "PGSERVICEFILE")):
        raise EndpointConflict("a service file can select another endpoint")
    host = info.get("host")
    if not host:
        raise EndpointConflict("the administrator DSN names no host")
    port = info.get("port") or os.environ.get("PGPORT") or "5432"
    if any("," in value for value in (host, info.get("hostaddr", ""), port)):
        raise EndpointConflict("the administrator DSN selects several hosts, addresses or ports")
    environment = os.environ.get("PGHOSTADDR")
    if environment and info.get("hostaddr") and environment.strip() != info["hostaddr"].strip():
        # Two selectors disagree: any connection made without an explicit
        # hostaddr (the session conftest fixtures, a driver that drops the
        # parameter) would follow PGHOSTADDR while the DSN names another address.
        try:
            same = ipaddress.ip_address(environment) == ipaddress.ip_address(info["hostaddr"])
        except ValueError:
            same = False
        if not same:
            raise EndpointConflict("PGHOSTADDR differs from the administrator hostaddr")
    selector = info.get("hostaddr") or environment
    if host.startswith("/") or host.startswith("@"):
        if selector:
            raise EndpointConflict("the administrator DSN selects a socket and an address")
        return AdminEndpoint(admin_dsn, None, port)  # not TCP loopback: never used
    try:
        chosen = ipaddress.ip_address(selector) if selector else None
    except ValueError as exc:
        raise EndpointConflict("hostaddr is not a single numeric address") from exc
    try:
        named = _addresses(host)
    except OSError as exc:
        if chosen is not None:
            raise EndpointConflict("hostaddr cannot be checked against an unresolvable host") from exc
        return AdminEndpoint(admin_dsn, None, port)  # unresolvable: never used
    if chosen is not None and chosen not in named:
        raise EndpointConflict("hostaddr is not an address of the administrator host")
    if not named or not all(item.is_loopback for item in named):
        return AdminEndpoint(admin_dsn, None, port)
    address = str(chosen or min(named, key=lambda item: (item.version, item)))
    return AdminEndpoint(make_conninfo(admin_dsn, host=address, hostaddr=address, port=port), address, port)


def verified_local(endpoint):
    """None when the server observes the endpoint's session as local, else the reason."""
    from psycopg.conninfo import conninfo_to_dict

    if endpoint.address is None:
        return "the administrator host is not loopback-only"
    try:
        server, client = observed_addresses(**conninfo_to_dict(endpoint.conninfo))
    except Exception as exc:  # noqa: BLE001 -- the reason is reported, never hidden
        return f"{endpoint.address} did not accept a session ({type(exc).__name__})"
    if not is_local_session(endpoint.address, server, client):
        return f"a session to {endpoint.address} is observed as server {server}, client {client}"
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


def _require_endpoint(admin_dsn):
    try:
        return admin_endpoint(admin_dsn)
    except EndpointConflict as exc:
        pytest.fail(f"the O6 administrator DSN is ambiguous: {exc}")


@contextmanager
def loopback_admin(admin_dsn, make_workdir):
    """Yield the verified canonical administrator conninfo of a loopback-local server.

    Conflicts are rejected before any connection; ``make_workdir`` is called
    only when a disposable cluster is needed.
    """
    endpoint = _require_endpoint(admin_dsn)
    reason = verified_local(endpoint)
    if reason is None:
        yield endpoint.conninfo
        return
    with disposable_loopback_cluster(make_workdir(), reason) as cluster:
        endpoint = _require_endpoint(cluster)
        failure = verified_local(endpoint)
        if failure:
            pytest.fail(f"the disposable cluster is not loopback-local: {failure}")
        yield endpoint.conninfo


@pytest.fixture(scope="module")
def o6_admin_dsn(test_admin_dsn, tmp_path_factory):
    with loopback_admin(test_admin_dsn, lambda: tmp_path_factory.mktemp("o6-loopback-pg")) as admin:
        yield admin


@contextmanager
def disposable_database(admin):
    """An own inv_backend_test_ database, created, audited and dropped through ``admin``.

    ``admin`` must be a canonical conninfo from ``loopback_admin``: every
    privileged connection below uses it, and the database URL names its address.
    """
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from sqlalchemy.engine import URL

    from db_integrity import database_integrity_violations

    info = conninfo_to_dict(admin)
    assert info.get("host") == info.get("hostaddr") and info.get("port"), "unverified administrator"
    name = "inv_backend_test_" + uuid.uuid4().hex
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = URL.create(
        "postgresql+psycopg",
        username=info.get("user"),
        password=info.get("password"),
        host=info["hostaddr"],
        port=int(info["port"]),
        database=name,
        # Every SQLAlchemy engine derived from this URL (owner_engine, the
        # migration, partition DDL, the application and O6 logins) hands the
        # driver this explicit hostaddr, so no PGHOSTADDR can redirect it.
        query={"hostaddr": info["hostaddr"]},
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
def database_url(o6_admin_dsn):
    with disposable_database(o6_admin_dsn) as url:
        yield url


@pytest.fixture(scope="module")
def owner_engine(database_url):
    engine = create_engine(database_url, future=True)
    yield engine
    engine.dispose()


def migrate(owner_engine, database_url):
    """The conftest migration and partition span, through the given owner URL."""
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


@pytest.fixture(scope="module")
def migrated(owner_engine, database_url):
    migrate(owner_engine, database_url)
    return True


@pytest.fixture(scope="module")
def app_engine(migrated, database_url, owner_engine):
    with application_test_engine(database_url, owner_engine) as engine:
        yield engine
