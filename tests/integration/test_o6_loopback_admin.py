"""The O6 reader modules' administrator endpoint: one verified numeric loopback.

The no-network controls replace name resolution, the locality probe, every
psycopg connection and the cluster launcher with observers, so a conflict is
shown to be refused before anything is dialled and an accepted endpoint is
shown to be the only one used.  The lifecycle control runs a real disposable
loopback cluster.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import socket

import psycopg
from psycopg.conninfo import conninfo_to_dict
import pytest

import db_integrity
import o6_loopback_pg as fx

pytestmark = pytest.mark.postgres

RESOLVED = {
    "localhost": ["::1", "127.0.0.1"],
    "db.example": ["192.0.2.7"],
    "mixed": ["127.0.0.1", "192.0.2.7"],
}
CLUSTER = "postgresql://cluster_owner:cluster-secret@127.0.0.1:61234/postgres"


def _target(args, kwargs):
    info = conninfo_to_dict(args[0]) if args else dict(kwargs)
    return info.get("host"), info.get("hostaddr"), str(info.get("port"))


class _Connection:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, *args):
        self.log.append(statement)


@pytest.fixture
def observer(monkeypatch):
    """Observe every resolution, probe, connection and cluster launch; dial nothing."""
    calls = {"resolve": [], "probe": [], "connect": [], "cluster": [], "workdir": [], "sql": [], "audit": []}
    for name in ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGHOST", "PGPORT"):
        monkeypatch.delenv(name, raising=False)

    def resolve(host, *args, **kwargs):
        calls["resolve"].append(host)
        if host not in RESOLVED:
            raise socket.gaierror("unknown host")
        return [(None, None, None, "", (address, 0)) for address in RESOLVED[host]]

    peers = {}

    def probe(**conninfo):
        calls["probe"].append((conninfo["host"], conninfo["hostaddr"], conninfo["port"]))
        return peers.get(conninfo["port"], (conninfo["hostaddr"], "127.0.0.1"))

    def connect(*args, **kwargs):
        calls["connect"].append(_target(args, kwargs))
        return _Connection(calls["sql"])

    @contextmanager
    def cluster(workdir, reason):
        calls["cluster"].append(reason)
        yield CLUSTER

    def audit(dsn):
        calls["audit"].append(_target((dsn,), {}))
        return []

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(fx, "observed_addresses", probe)
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(fx, "disposable_loopback_cluster", cluster)
    monkeypatch.setattr(db_integrity, "database_integrity_violations", audit)
    calls["peers"] = peers
    return calls


def _workdir(calls):
    return lambda: calls["workdir"].append(1) or Path("unused")


CONFLICTS = [
    # The review's control: verified 127.0.0.1, returned hostaddr 192.0.2.7.
    ("host=127.0.0.1 hostaddr=192.0.2.7 port=5432 dbname=postgres", {}),
    ("postgresql://owner:conflict-secret@localhost:5432/postgres?hostaddr=192.0.2.7", {}),
    ("host=127.0.0.1 hostaddr=127.0.0.2 port=5432", {}),
    ("host=localhost hostaddr=127.0.0.2 port=5432", {}),
    ("host=127.0.0.1,127.0.0.2 port=5432", {}),
    ("postgresql://owner@127.0.0.1:5432,127.0.0.1:5433/postgres", {}),
    ("host=127.0.0.1 hostaddr=127.0.0.1,192.0.2.7 port=5432", {}),
    ("host=127.0.0.1 hostaddr=localhost port=5432", {}),
    ("host=127.0.0.1 port=5432 service=other", {}),
    ("host=127.0.0.1 port=5432", {"PGSERVICE": "other"}),
    ("host=127.0.0.1 port=5432", {"PGSERVICEFILE": "elsewhere.conf"}),
    ("host=127.0.0.1 port=5432", {"PGHOSTADDR": "192.0.2.7"}),
    ("dbname=postgres port=5432", {"PGHOST": "127.0.0.1"}),
    ("hostaddr=127.0.0.1 port=5432", {}),
    ("host=/var/run/postgresql hostaddr=127.0.0.1 port=5432", {}),
    ("host=unresolvable.invalid hostaddr=127.0.0.1 port=5432", {}),
]


@pytest.mark.parametrize("dsn,env", CONFLICTS)
def test_conflicting_selectors_are_refused_before_any_connection(dsn, env, observer, monkeypatch):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(fx.EndpointConflict):
        fx.admin_endpoint(dsn)
    with pytest.raises(pytest.fail.Exception, match="ambiguous") as refused:
        with fx.loopback_admin(dsn, _workdir(observer)):
            pass
    assert "secret" not in str(refused.value)
    assert observer["probe"] == observer["connect"] == observer["cluster"] == observer["workdir"] == []


@pytest.mark.parametrize(
    "dsn,env,address,port",
    [
        ("postgresql://owner:pw@localhost:5432/invdev", {}, "127.0.0.1", "5432"),  # hosted shape
        ("host=localhost hostaddr=::1 port=5432 user=owner", {}, "::1", "5432"),
        ("host=localhost hostaddr=127.0.0.1 port=5432 user=owner", {}, "127.0.0.1", "5432"),
        ("host=127.0.0.1 user=owner", {"PGPORT": "55491"}, "127.0.0.1", "55491"),
        ("host=localhost port=5432 user=owner", {"PGHOSTADDR": "::1"}, "::1", "5432"),
    ],
)
def test_every_privileged_operation_uses_the_verified_endpoint(dsn, env, address, port, observer, monkeypatch):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with fx.loopback_admin(dsn, _workdir(observer)) as admin:
        info = conninfo_to_dict(admin)
        assert (info["host"], info["hostaddr"], info["port"]) == (address, address, port)
        with fx.disposable_database(admin) as url:
            assert f"@{address if ':' not in address else '[' + address + ']'}:{port}/" in url
    endpoint = (address, address, port)
    assert observer["probe"] == [endpoint]
    assert observer["connect"] == [endpoint, endpoint]  # CREATE DATABASE, DROP DATABASE
    assert observer["audit"] == [endpoint]
    assert [s.as_string(None).split()[0:2] for s in observer["sql"]] == [["CREATE", "DATABASE"], ["DROP", "DATABASE"]]
    assert observer["cluster"] == observer["workdir"] == []


def test_hosted_port_mapping_routes_every_operation_to_the_disposable_cluster(observer):
    # The configured server observes bridge addresses, as hosted CI's published port does.
    observer["peers"]["5432"] = ("172.18.0.2", "172.18.0.1")
    dsn = "postgresql://invowner:ci-secret@localhost:5432/invdev"
    with fx.loopback_admin(dsn, _workdir(observer)) as admin:
        with fx.disposable_database(admin):
            pass
    cluster = ("127.0.0.1", "127.0.0.1", "61234")
    assert observer["probe"] == [("127.0.0.1", "127.0.0.1", "5432"), cluster]
    assert len(observer["cluster"]) == 1 and "172.18.0.1" in observer["cluster"][0]
    assert observer["connect"] == [cluster, cluster] and observer["audit"] == [cluster]


@pytest.mark.parametrize("dsn", ["host=db.example port=5432", "host=mixed port=5432", "host=/tmp port=5432",
                                 "host=unresolvable.invalid port=5432"])
def test_a_host_that_is_not_loopback_only_is_never_dialled(dsn, observer):
    with fx.loopback_admin(dsn, _workdir(observer)) as admin:
        with fx.disposable_database(admin):
            pass
    cluster = ("127.0.0.1", "127.0.0.1", "61234")
    assert observer["probe"] == [cluster] and observer["connect"] == [cluster, cluster]
    assert observer["audit"] == [cluster] and observer["workdir"] == [1]


def test_disposable_loopback_cluster_lifecycle(tmp_path, monkeypatch):
    if fx._postgres_bindir() is None:
        if os.environ.get("CI"):
            pytest.fail("CI requires PostgreSQL binaries for the O6 loopback cluster")
        pytest.skip("no PostgreSQL binaries for a disposable loopback cluster")
    real_connect = psycopg.connect
    dialled = []

    def connect(*args, **kwargs):
        dialled.append(_target(args, kwargs))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(psycopg, "connect", connect)
    workdir = tmp_path / "cluster"
    workdir.mkdir()
    # A configured server that is not loopback-only is never dialled; the cluster replaces it.
    with fx.loopback_admin("host=192.0.2.7 port=5432 user=nobody dbname=postgres", lambda: workdir) as admin:
        info = conninfo_to_dict(admin)
        endpoint = (info["host"], info["hostaddr"], info["port"])
        assert endpoint[:2] == ("127.0.0.1", "127.0.0.1")
        with fx.disposable_database(admin) as url:
            name = url.rsplit("/", 1)[1]
            with real_connect(admin) as conn:
                assert conn.execute(
                    "SELECT count(*) FROM pg_database WHERE datname = %s", (name,)
                ).fetchone() == (1,)
        with real_connect(admin) as conn:
            assert conn.execute(
                "SELECT count(*) FROM pg_database WHERE datname = %s", (name,)
            ).fetchone() == (0,)
            peers = conn.execute("SELECT host(inet_server_addr()), host(inet_client_addr())").fetchone()
        assert peers == ("127.0.0.1", "127.0.0.1")
    # Probe, CREATE, audit (three reads) and DROP all used the one verified endpoint.
    assert dialled and set(dialled) == {endpoint}
    assert not (workdir / "data").exists() and not (workdir / "pw").exists()
    with pytest.raises(psycopg.OperationalError):
        real_connect(admin, connect_timeout=3)
