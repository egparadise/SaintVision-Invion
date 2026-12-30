"""Project the current kernel decision without mutating an ORM inventory row."""
from datetime import datetime
from types import SimpleNamespace
from sqlalchemy import text

from ..errors import InvError, RES_NODE_NOT_FOUND


def state(session, tenant, node, *, project=None, lock=False):
    result = session.scalar(text(
        "SELECT public.business_node_state(:tenant,:node,:project,:lock)"
    ), dict(tenant=tenant, node=node, project=project, lock=lock))
    if not result["linked"] and result["reason"] == "ready":
        result["reason"] = "operator-confirmation"
    return result


def projected(row, result):
    reason = result["reason"]
    status = {"ready": "active", "withdrawn": "retired", "draining": "draining"}.get(reason, "lost")
    measured = result.get("measurement") or {}
    stamp = result.get("heartbeat")
    return SimpleNamespace(
        node_id=row.node_id, tenant_id=row.tenant_id, hostname=row.hostname,
        os_type=measured.get("os", "unknown"), os_version="unknown",
        agent_version=measured.get("agent", "unknown"), enrolled_at=row.enrolled_at,
        status=status, last_heartbeat_at=datetime.fromisoformat(stamp) if stamp else None,
        heartbeat_sequence=0, labels={"kernelStatus":result.get("status","unknown"),
                                     "availabilityReason":reason},
    )


def active(session, tenant, node):
    from ..db.models import Node
    result = state(session, tenant, node, lock=True)
    if result["reason"] != "ready":
        raise InvError(RES_NODE_NOT_FOUND, "active node not found")
    return projected(session.get(Node, node), result)


def capacity(session, tenant, node_ids, project):
    from .pools import NodeSpare
    from ..units import KINDS
    output, excluded = [], {}
    for node in sorted(node_ids):
        result = state(session, tenant, node, project=project)
        if result["reason"] != "ready":
            excluded[node] = result["reason"]
            continue
        measurement = result.get("measurement")
        if measurement and (measurement["busy"] > measurement["cpu"] or
                            measurement["free"] > measurement["ram"]):
            excluded[node] = "invalid-measurement"
            continue
        entry = NodeSpare(node, node, measured=bool(measurement))
        for amounts in (entry.used, entry.offered, entry.spare):
            amounts.update(dict.fromkeys(KINDS, 0))
        output.append(entry)
        if not measurement:
            continue
        for kind, key, used in (("cpu","cpu",measurement["busy"]),
                                ("memory","ram",measurement["ram"]-measurement["free"])):
            rows = [r for r in result.get("offers") or [] if r["kind"] == kind]
            offered = min(measurement[key], sum(r["offered"] for r in rows))
            reserved = sum(r["reserved"] for r in rows)
            entry.offered[key] = offered
            entry.used[key] = used + reserved
            available = measurement[key] - used
            spare = sum(max(0, min(r["offered"], available) - r["reserved"]) for r in rows)
            entry.spare[key] = max(0, min(spare, available - reserved, offered - reserved))
    return output, excluded


def observed_capabilities(session, tenant, node, result):
    from sqlalchemy import select
    from ..db.models import NodeCapability
    from ..units import CANONICAL_UNIT

    measurement = result.get("measurement")
    if not measurement or result["reason"] != "ready":
        return []
    rows = session.scalars(select(NodeCapability).where(
        NodeCapability.tenant_id == tenant, NodeCapability.node_id == node,
        NodeCapability.kind.in_(("cpu", "ram")), NodeCapability.device_index.is_(None),
    ).order_by(NodeCapability.kind))
    return [SimpleNamespace(capability_id=row.capability_id, kind=row.kind, device_index=None,
                            vendor=None, model=None, unit=CANONICAL_UNIT[row.kind],
                            total_quantity=measurement[row.kind], divisible=True) for row in rows]
