"""heartbeatAuthenticated and observedAt on the project node list, against real PostgreSQL.

Rows are prepared with the owner connection the way the production paths leave them:
registration inserts a Node with the default heartbeat_at and no probe; provisioning writes the
channel and its 'provision' audit row; observation.accept writes probe_started_at and
heartbeat_at together. The list itself runs on the runtime role, as the API does.
"""

from datetime import datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from inv.control import Control
from inv.ids import new_id

pytestmark = pytest.mark.postgres

LIVE = "clock_timestamp()+interval '1 day'"


def _channel(conn, env, node, *, version=1, epoch=None, not_after=LIVE, fingerprint="a"):
    conn.execute(
        "INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,"
        f"certificate_sha256,certificate_not_after,enabled) VALUES (%s,%s,%s,%s,%s,%s,{not_after},true)",
        (env.tenant, node, epoch or env.epoch, version, "https://192.0.2.21:18443", fingerprint * 64),
    )
    conn.execute(
        "INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256) "
        "VALUES (%s,%s,%s,'provision',%s)",
        (env.tenant, node, version, fingerprint * 64),
    )


def _register(env, *, epoch=None, channel=True, not_after=LIVE, listed=True):
    """A freshly registered Node: default heartbeat_at, probe_started_at NULL."""
    node = new_id("nod")
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) "
            "VALUES (%s,%s,'online',%s,0)",
            (env.tenant, node, epoch or env.epoch),
        )
        conn.execute(
            "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,%s)",
            (env.tenant, env.project, node, listed),
        )
        if channel:
            _channel(conn, env, node, epoch=epoch, not_after=not_after)
    return node


def _accept(env, node, *, seconds_after_probe=1.0):
    """What observation.accept writes, in one UPDATE: heartbeat_at is the database clock at
    acceptance and probe_started_at the earlier issue time of the answered nonce."""
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET heartbeat_at=clock_timestamp(), "
            "probe_started_at=clock_timestamp()-make_interval(secs=>%s) "
            "WHERE tenant_id=%s AND node_id=%s",
            (seconds_after_probe, env.tenant, node),
        )


def _listing(env):
    control = Control(env.db)
    with env.db.transaction(env.tenant) as conn:
        result = control._node_list(conn, env.project)
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    return result, now


def _authenticated(env):
    result, _ = _listing(env)
    return {item["nodeId"]: item["heartbeatAuthenticated"] for item in result["items"]}


def test_empty_project_still_answers_the_database_clock(env):
    result, now = _listing(env)
    assert result["items"] == []
    assert timedelta(0) <= now - datetime.fromisoformat(result["observedAt"]) < timedelta(seconds=5)


def test_registration_default_heartbeat_is_never_authenticated(env):
    node = _register(env)
    result, _ = _listing(env)
    (item,) = result["items"]
    assert item["nodeId"] == node and item["status"] == "online"
    assert item["heartbeatAuthenticated"] is False
    assert item["lastHeartbeatAt"]  # the registration default is still shown, unproven


def test_paired_heartbeat_after_provisioning_is_authenticated(env):
    node = _register(env)
    _accept(env, node)
    assert _authenticated(env) == {node: True}


@pytest.mark.parametrize("gap", [-1.0, 10.5, 60.0])
def test_heartbeat_not_paired_with_its_probe_is_not_authenticated(env, gap):
    node = _register(env)
    _accept(env, node, seconds_after_probe=gap)
    assert _authenticated(env) == {node: False}


def test_heartbeat_rewritten_without_a_probe_loses_authentication(env):
    node = _register(env)
    _accept(env, node)
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()+interval '30 seconds' "
            "WHERE tenant_id=%s AND node_id=%s",
            (env.tenant, node),
        )
    assert _authenticated(env) == {node: False}


def test_reprovisioned_certificate_needs_a_new_heartbeat(env):
    node = _register(env)
    _accept(env, node)
    assert _authenticated(env) == {node: True}
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "UPDATE inv.node_channels SET version=2,certificate_sha256=%s "
            "WHERE tenant_id=%s AND node_id=%s",
            ("c" * 64, env.tenant, node),
        )
        conn.execute(
            "INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256) "
            "VALUES (%s,%s,2,'provision',%s)",
            (env.tenant, node, "c" * 64),
        )
    assert _authenticated(env) == {node: False}  # the old heartbeat predates the new certificate
    _accept(env, node)
    assert _authenticated(env) == {node: True}


def test_revoked_channel_is_not_authenticated(env):
    node = _register(env)
    _accept(env, node)
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "UPDATE inv.node_channels SET enabled=false,version=2 WHERE tenant_id=%s AND node_id=%s",
            (env.tenant, node),
        )
        conn.execute(
            "INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256) "
            "VALUES (%s,%s,2,'revoke',%s)",
            (env.tenant, node, "a" * 64),
        )
    _accept(env, node)  # even a later paired write cannot authenticate a revoked channel
    assert _authenticated(env) == {node: False}


def test_expired_certificate_is_not_authenticated(env):
    node = _register(env, not_after="clock_timestamp()-interval '1 second'")
    _accept(env, node)
    assert _authenticated(env) == {node: False}


def test_node_from_another_recovery_epoch_is_not_authenticated(env):
    node = _register(env, epoch=str(uuid4()))
    _accept(env, node)
    assert _authenticated(env) == {node: False}


def test_node_without_a_channel_is_not_authenticated(env):
    node = _register(env, channel=False)
    _accept(env, node)
    assert _authenticated(env) == {node: False}


def test_disabled_project_membership_is_not_listed(env):
    hidden = _register(env, listed=False)
    shown = _register(env)
    _accept(env, hidden)
    _accept(env, shown)
    assert _authenticated(env) == {shown: True}


def test_one_statement_answers_heartbeat_and_clock_for_every_node(env):
    nodes = sorted(_register(env) for _ in range(3))
    for node in nodes[:2]:
        _accept(env, node)
    result, now = _listing(env)
    assert [item["nodeId"] for item in result["items"]] == nodes
    assert [item["heartbeatAuthenticated"] for item in result["items"]] == [True, True, False]
    observed = datetime.fromisoformat(result["observedAt"])
    assert observed <= now
    for item in result["items"][:2]:
        # Both values come from the same database clock: the heartbeat written one second after
        # its probe is at most a few seconds away from the statement's clock_timestamp().
        heartbeat = datetime.fromisoformat(item["lastHeartbeatAt"])
        assert abs(heartbeat - observed) < timedelta(seconds=5)
