"""Real disposable PostgreSQL receipt, publication and failure controls."""

from copy import deepcopy
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import socket
import uuid

import pytest
from sqlalchemy import text

from test_o6_failure_journal import access, _ten_episode_fixture, clock
from tools import collect_o6_window as producer

pytestmark = pytest.mark.postgres


def loopback_dsn(engine):
    """Producer DSN for a disposable test login, pinned to a numeric loopback host.

    The producer accepts only an explicit numeric loopback host; that rule is not
    relaxed.  The test server may be configured by name (hosted CI uses
    ``localhost``), so the fixture resolves the name itself.  A name that resolves
    to any nonlocal address is left as it is, and the producer refuses it.
    """
    url = engine.url.set(drivername="postgresql")
    try:
        ipaddress.ip_address(url.host)
    except ValueError:
        found = {
            ipaddress.ip_address(info[4][0])
            for info in socket.getaddrinfo(url.host, url.port, type=socket.SOCK_STREAM)
        }
        if found and all(address.is_loopback for address in found):
            url = url.set(host=str(min(found, key=lambda address: (address.version, address))))
    return url.render_as_string(hide_password=False)


def require_loopback_session(dsn):
    """Fail, never skip, when the server cannot observe a local reader session."""
    import psycopg

    opts = producer.connection_options(dsn, psycopg.conninfo.conninfo_to_dict(dsn)["dbname"])
    with psycopg.connect(**opts) as conn:
        server, client = conn.execute(
            "SELECT host(inet_server_addr()), host(inet_client_addr())"
        ).fetchone()
    local = [ipaddress.ip_address(a) if a else None for a in (server, client)]
    if not (
        local[0] == ipaddress.ip_address(opts["hostaddr"]) and local[1] and local[1].is_loopback
    ):
        pytest.fail(
            f"the O6 reader at {opts['hostaddr']} reached a server that observes server address "
            f"{server} and client address {client}; the producer requires a loopback-local "
            "PostgreSQL, which a port-mapped container does not provide"
        )


@pytest.fixture
def bound_reader(access, owner_engine, monkeypatch):
    command, reader = access
    login = reader.url.username
    dsn = loopback_dsn(reader)
    monkeypatch.setenv("INV_O6_READER_DSN", dsn)
    with owner_engine.begin() as c:
        c.exec_driver_sql(f"GRANT SELECT ON public.alembic_version TO {login}")
        c.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {login}")
    try:
        require_loopback_session(dsn)
        yield command, reader
    finally:
        with owner_engine.begin() as c:
            c.exec_driver_sql(f"REVOKE SELECT ON public.alembic_version FROM {login}")
            c.exec_driver_sql(
                f"REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM {login}"
            )


def test_ten_episode_receipt(
    bound_reader, app_sessionmaker, owner_engine, two_tenants, tmp_path, capsys
):
    command, reader = bound_reader
    tenant, other = two_tenants
    lo, hi, _, _ = _ten_episode_fixture(command, tenant, app_sessionmaker, owner_engine)
    argv = [
        "capture",
        "--authorize-disposable-db",
        reader.url.database,
        "--tenant",
        str(tenant),
        "--start",
        producer.utc(lo),
        "--end",
        producer.utc(hi),
        "--left",
        "included",
        "--out-dir",
        str(tmp_path),
        "--label",
        "ten",
    ]
    assert producer.main(argv) == 3
    path = tmp_path / "ten.json"
    assert producer.main(["verify", str(path)]) == 3
    receipt = json.loads(path.read_text(encoding="utf-8"))
    s = receipt["summary"]
    assert (s["episodes"], s["credited"], s["unresolved"], s["raw_exits"]) == (10, 5, 3, 2)
    assert s["coverage_complete"] and s["carryover_closed"] == s["opening_backlog"] == 1
    assert s["raw_exits_by_exit_time"] == dict(updates=1, deletions=1, after_discard=0, carryover=0)
    assert receipt["tenantSha256"] == producer.sha256_text(str(tenant))
    assert str(tenant) not in path.read_text() and reader.url.username not in path.read_text()
    if os.environ.get("PG_CHECK_RECEIPTS"):
        producer.publish(receipt, Path(os.environ["PG_CHECK_RECEIPTS"]), "ten-episode")
    refused = tmp_path / "refused"
    for field, value, rebind in [
        ("credited", 9, True),
        ("unresolved", True, True),
        ("raw_exits", -1, True),
        ("missing_audits", 1, True),
        ("later_decisions", 1, False),
        ("unregistered_detail", "private-fixture", True),
    ]:
        bad = deepcopy(receipt)
        bad["summary"][field] = value
        if rebind:
            bad.pop("bindingSha256")
            bad["bindingSha256"] = producer.input_binding_sha256(bad)
        with pytest.raises(ValueError):
            producer.publish(bad, refused, "bad")
        assert not refused.exists()
    argv[argv.index(str(tenant))] = str(other)
    argv[-1] = "other"
    assert producer.main(argv) == 2
    assert not (tmp_path / "other.json").exists()
    err = capsys.readouterr().err
    assert str(other) not in err and reader.url.password not in err


def test_real_partition_gap_and_pre_observation(bound_reader, owner_engine, two_tenants, tmp_path):
    _, reader = bound_reader
    tenant = two_tenants[0]
    lo = dt.datetime(2002, 1, 1, tzinfo=dt.timezone.utc)
    hi = lo + dt.timedelta(days=1)

    def collect():
        return producer.capture(
            database=reader.url.database,
            tenant=tenant,
            start=producer.utc(lo),
            end=producer.utc(hi),
            include_start=False,
        )

    before = collect()
    assert not before["summary"]["coverage_complete"]
    assert producer.timestamp(before["summary"]["coverage_start"]) > hi
    with owner_engine.begin() as c:
        watermark = c.exec_driver_sql("SELECT started_at FROM o6.coverage").scalar_one()
        c.execute(text("UPDATE o6.coverage SET started_at=:lo"), {"lo": lo})
    try:
        gap = collect()
        assert not gap["summary"]["coverage_complete"] and gap["summary"]["episodes"] == 0
        assert producer.timestamp(gap["summary"]["coverage_start"]) == lo
        path, _ = producer.publish(gap, tmp_path, "gap")
        assert producer.main(["verify", str(path)]) == 3
        if os.environ.get("PG_CHECK_RECEIPTS"):
            producer.publish(gap, Path(os.environ["PG_CHECK_RECEIPTS"]), "real-gap")
    finally:
        with owner_engine.begin() as c:
            c.execute(text("UPDATE o6.coverage SET started_at=:w"), {"w": watermark})


def test_only_authorized_loopback_before_connect(monkeypatch, tmp_path, capsys):
    import psycopg

    attempted = []
    monkeypatch.setattr(psycopg, "connect", lambda **kw: attempted.append(kw))
    authorized = "o6_fixture_sample"
    args = [
        "capture",
        "--authorize-disposable-db",
        authorized,
        "--tenant",
        str(uuid.uuid4()),
        "--start",
        "2000-01-01T00:00:00.000000Z",
        "--end",
        "2000-01-01T00:00:01.000000Z",
        "--left",
        "included",
        "--label",
        "case",
        "--out-dir",
        str(tmp_path),
    ]
    for raw in [
        "postgresql://reader:private-marker@192.0.2.1:5432/" + authorized,
        "postgresql://reader:private-marker@127.0.0.1:5432/other",
        "postgresql://reader:private-marker@127.0.0.1:5432/" + authorized + "?dbname=other",
    ]:
        monkeypatch.setenv("INV_O6_READER_DSN", raw)
        assert producer.main(args) == 2
    assert (
        not attempted
        and not list(tmp_path.iterdir())
        and "private-marker" not in capsys.readouterr().err
    )


def test_fixture_pins_only_names_that_resolve_to_loopback(monkeypatch, tmp_path, capsys):
    import psycopg
    from sqlalchemy.engine import make_url

    attempted = []
    monkeypatch.setattr(psycopg, "connect", lambda **kw: attempted.append(kw))
    database = "inv_backend_test_" + "0" * 32
    resolved = {
        "localhost": ["::1", "127.0.0.1"],
        "loopback6": ["::1"],
        "nonlocal": ["192.0.2.7"],
        "mixed": ["127.0.0.1", "192.0.2.7"],
    }
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **k: [(None, None, None, "", (a, 5432)) for a in resolved[host]],
    )

    class Engine:
        def __init__(self, host):
            self.url = make_url(f"postgresql+psycopg://reader:private-marker@{host}:5432/{database}")

    def pinned(host):
        dsn = loopback_dsn(Engine(host))
        assert "+psycopg" not in dsn
        return dsn

    assert pinned("localhost") == f"postgresql://reader:private-marker@127.0.0.1:5432/{database}"
    assert pinned("loopback6") == f"postgresql://reader:private-marker@[::1]:5432/{database}"
    assert producer.connection_options(pinned("loopback6"), database)["hostaddr"] == "::1"
    assert pinned("[::1]") == f"postgresql://reader:private-marker@[::1]:5432/{database}"
    assert pinned("127.0.0.2").endswith(f"@127.0.0.2:5432/{database}")
    # A nonlocal or partly nonlocal name, or a nonlocal address, is passed through
    # untouched and the producer refuses it before any connection is attempted.
    args = [
        "capture", "--authorize-disposable-db", database, "--tenant", str(uuid.uuid4()),
        "--start", "2000-01-01T00:00:00.000000Z", "--end", "2000-01-01T00:00:01.000000Z",
        "--left", "included", "--label", "case", "--out-dir", str(tmp_path),
    ]
    for host in ("nonlocal", "mixed", "192.0.2.7"):
        dsn = pinned(host)
        assert f"@{host}:5432/" in dsn
        monkeypatch.setenv("INV_O6_READER_DSN", dsn)
        assert producer.main(args) == 2
    assert (
        not attempted
        and not list(tmp_path.iterdir())
        and "private-marker" not in capsys.readouterr().err
    )


def test_refuses_summary_drift_and_unauthorized_login(
    bound_reader, two_tenants, owner_engine, tmp_path, monkeypatch
):
    command, reader = bound_reader
    instant = producer.utc(clock(owner_engine))
    argv = [
        "capture",
        "--authorize-disposable-db",
        reader.url.database,
        "--tenant",
        str(two_tenants[0]),
        "--start",
        instant,
        "--end",
        instant,
        "--left",
        "included",
        "--out-dir",
        str(tmp_path),
        "--label",
        "hold",
    ]
    signature = "o6.window_summary(uuid,timestamptz,timestamptz,boolean)"
    with owner_engine.begin() as c:
        c.exec_driver_sql(f"ALTER FUNCTION {signature} SET statement_timeout='21s'")
    try:
        assert producer.main(argv) == 2
    finally:
        with owner_engine.begin() as c:
            c.exec_driver_sql(f"ALTER FUNCTION {signature} RESET statement_timeout")
    # Same numeric loopback as the reader, so the refusal is the login check.
    monkeypatch.setenv("INV_O6_READER_DSN", loopback_dsn(command))
    assert producer.main(argv) == 2
    assert not list(tmp_path.iterdir())
