"""The liveness product path must hand node loss to replica repair."""

import datetime as dt
import uuid
from types import SimpleNamespace

from saintvision.services import nodes


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.flushed = False

    def scalars(self, _query):
        return _Rows(self.rows)

    def flush(self):
        self.flushed = True


def test_liveness_sweep_invokes_replica_repair_for_each_departed_node(monkeypatch):
    tenant = uuid.uuid4()
    node = SimpleNamespace(
        node_id="node-lost",
        status="active",
        enrolled_at=dt.datetime(2026, 9, 22, tzinfo=dt.timezone.utc)
        - dt.timedelta(minutes=2),
        last_heartbeat_at=None,
    )
    session = _Session([node])
    calls = []

    monkeypatch.setattr(
        "saintvision.services.replica_repair.mark_node_replicas_unavailable",
        lambda *args, **kwargs: calls.append(kwargs) or 1,
    )

    changed = nodes.mark_lost_nodes(
        session,
        tenant_id=tenant,
        now=dt.datetime(2026, 9, 22, 1, 0, tzinfo=dt.timezone.utc),
        timeout_seconds=60,
    )

    assert changed == 1
    assert node.status == "lost"
    assert calls == [
        {
            "tenant_id": tenant,
            "node_id": "node-lost",
            "now": dt.datetime(2026, 9, 22, 1, 0, tzinfo=dt.timezone.utc),
        }
    ]
    assert session.flushed


def test_ac07_default_heartbeat_and_refresh_budget(monkeypatch):
    from saintvision.config import Settings
    from inv.observation import HEARTBEAT_SILENCE_SECONDS

    assert Settings(database_url="unused").heartbeat_timeout_seconds == HEARTBEAT_SILENCE_SECONDS == 45
    assert Settings(database_url="unused", heartbeat_timeout_seconds=60).heartbeat_timeout_seconds == 45
    assert HEARTBEAT_SILENCE_SECONDS + 5 + 5 + 5 <= 60
    now = dt.datetime.now(dt.timezone.utc)
    active = [SimpleNamespace(node_id=str(age), status="active", last_heartbeat_at=now - dt.timedelta(seconds=age))
              for age in (5, 10, 30, 40, 45, 46)]
    monkeypatch.setattr("saintvision.services.replica_repair.mark_node_replicas_unavailable",
                        lambda *args, **kwargs: 0)
    assert nodes.mark_lost_nodes(_Session(active), tenant_id=uuid.uuid4(), now=now) == 1
    assert [node.status for node in active] == ["active"] * 5 + ["lost"]
