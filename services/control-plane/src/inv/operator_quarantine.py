"""Operator quarantine evidence read under the node and tenant gate locks."""
from datetime import timezone
from .containment import operator
from .contracts import validate_contract
from .errors import DomainError
from .quarantine_order import ChannelEvent, verify_channel_history


def refused():
    return DomainError("AUTH-0063", "Quarantine evidence differs from the current channel", 409)


def _current(conn, tenant, node, expected_epoch):
    """The channel's last audit record, once the whole history agrees with the channel."""
    channel = conn.execute(
        """SELECT recovery_epoch, version, enabled, certificate_sha256
           FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s""", (tenant, node)
    ).fetchone()
    if not channel or str(channel["recovery_epoch"]) != str(expected_epoch):
        raise refused()
    rows = conn.execute(
        """SELECT tenant_id, node_id, version, action, certificate_sha256, recorded_at
           FROM inv.node_channel_audit WHERE tenant_id=%s AND node_id=%s ORDER BY version""",
        (tenant, node),
    ).fetchall()
    if not rows:
        raise refused()
    events = [ChannelEvent(row["tenant_id"], node, channel["recovery_epoch"], row["version"],
                           row["certificate_sha256"], row["action"], row["recorded_at"].astimezone(timezone.utc))
              for row in rows]
    current = ChannelEvent(events[-1].tenant, node, channel["recovery_epoch"], channel["version"],
                           channel["certificate_sha256"], "provision" if channel["enabled"] else "revoke",
                           events[-1].at)
    try:
        last = verify_channel_history(current, events)
    except ValueError:
        raise refused() from None
    facts = {"mode": "quarantine-before-revoke" if channel["enabled"] else "already-revoked",
             "certificate": last.fingerprint, "channelVersion": last.version}
    if not channel["enabled"]:
        facts["revokedAt"] = last.at.isoformat()
    return last, facts


def evidence(conn, tenant, node, supplied, expected_epoch):
    last, facts = _current(conn, tenant, node, expected_epoch)
    if {**facts, "stoppedInterval": supplied["stoppedInterval"]} != supplied:
        raise refused()
    return last


def source(db, principal, node):
    """The values a quarantine request must carry, for the operators who may request one.

    Reading them grants nothing: ``evidence`` compares them again under the node lock.
    """
    validate_contract("NodeId", node)
    with db.transaction(principal.tenant_id) as conn:
        operator(conn, principal, "can_contain")
        if not conn.execute("SELECT 1 FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                            (principal.tenant_id, node)).fetchone():
            raise DomainError("RES-0004", "Node channel unavailable", 404)
        _, facts = _current(conn, principal.tenant_id, node, db.recovery_epoch)
    result = {"nodeId": node, **facts}
    validate_contract("OperatorQuarantineSource", result)
    return result


def receipt(conn, node, approval, data, request, previous):
    last = evidence(conn, str(approval["tenant_id"]), node, data["quarantine"], approval["recovery_epoch"])
    stamp = conn.execute("SELECT inv.operator_quarantine_now() AS t").fetchone()["t"]
    if stamp <= last.at or previous == "quarantined":
        raise refused()
    return {"receiptId": str(request), "recordedAt": stamp.astimezone(timezone.utc).isoformat(),
            "approvalDigest": approval["content_digest"], "previousStatus": previous,
            "nodeId": node, "reasonCode": data["reasonCode"], "evidence": data["quarantine"]}
