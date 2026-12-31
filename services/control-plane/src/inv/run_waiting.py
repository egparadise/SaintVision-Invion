"""Why a queued start has not been sent yet, and how many execution slots a Node has left.

A READ MODEL of the decision :meth:`inv.dispatch.DeliveryQueue.acquire` takes, in the same
order and over the same rows. The queue never reads this. Only facts recorded in the database
are named: what a single delivery worker is able to renew is not recorded, so a start held only
by that is reported as ``no_recorded_blocker`` and never explained by a guess.

A Node is shared between projects. Its slots are therefore reported as two numbers; no Run,
command or project of the other executions leaves this module.
"""

from .contracts import validate_contract

#: Protocol 1, and every Node without operator limits, runs one execution at a time.
SINGLE_SLOT = 1

_SLOTS = """SELECT n.node_id,coalesce(l.protocol_max,1) AS protocol,
  coalesce(l.max_concurrent,%(single)s) AS slot_limit,
  (SELECT count(*) FROM inv.execution_deliveries d WHERE d.node_id=n.node_id AND d.phase='uncertain'
    AND (l.protocol_max>=2 OR (d.operation='execute' AND d.lease_until>clock_timestamp()))) AS used
  FROM inv.nodes n LEFT JOIN inv.node_execution_limits l USING(tenant_id,node_id)"""


def _slots(row):
    return {"nodeId": row["node_id"], "limit": row["slot_limit"], "used": row["used"]}


def serve_node_slots(control, principal, project):
    """HTTP handler body of ``GET /v1/projects/{project}/node-slots``."""
    with control.db.transaction(principal.tenant_id) as conn:
        control.grant(conn, principal, project)
        rows = conn.execute(
            _SLOTS
            + """ JOIN inv.project_nodes p USING(tenant_id,node_id)
            WHERE p.project_id=%(project)s AND p.enabled ORDER BY n.node_id""",
            {"single": SINGLE_SLOT, "project": project},
        ).fetchall()
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    result = {
        "projectId": project,
        "nodes": [_slots(row) for row in rows],
        "observedAt": now.isoformat(),
    }
    validate_contract("NodeSlotsView", result)
    return result


def _reason(conn, row, node, now):
    if conn.execute(
        """SELECT 1 FROM inv.node_renewal_fences WHERE node_id=%s
        AND phase IN ('waiting','restarting','isolated')""",
        (row["node_id"],),
    ).fetchone():
        return "node_renewal"
    if row["not_after"] <= now:
        return "start_deadline_passed"
    if row["renewable"]:
        if node["protocol"] < 2:
            return "node_long_run_unsupported"
        if conn.execute("SELECT long_run_closed FROM inv.tenant_controls").fetchone()[
            "long_run_closed"
        ]:
            return "long_runs_closed"
        return "node_slots_full" if node["used"] >= node["slot_limit"] else "no_recorded_blocker"
    # A short start waits only for another short start that a worker is carrying out now.
    if conn.execute(
        """SELECT 1 FROM inv.execution_deliveries d WHERE node_id=%s AND command_id<>%s
        AND phase='uncertain' AND operation='execute' AND lease_until>clock_timestamp()
        AND NOT EXISTS(SELECT 1 FROM inv.execution_sessions s
          WHERE (s.tenant_id,s.command_id)=(d.tenant_id,d.command_id)) LIMIT 1""",
        (row["node_id"], row["command_id"]),
    ).fetchone():
        return "node_short_run_active"
    return "no_recorded_blocker"


def waiting(conn, run):
    """``{"waiting": …}`` of a scheduled Run, for a caller already authorized for its project."""
    if run["state"] != "scheduled":
        return {}
    row = conn.execute(
        """SELECT d.command_id,d.node_id,d.phase,d.operation,c.not_after,
          EXISTS(SELECT 1 FROM inv.execution_sessions s
            WHERE (s.tenant_id,s.command_id)=(d.tenant_id,d.command_id)) AS renewable
        FROM inv.execution_deliveries d JOIN inv.tool_claims c USING(tenant_id,command_id)
        WHERE d.run_id=%s ORDER BY d.created_at DESC,d.command_id DESC LIMIT 1""",
        (run["run_id"],),
    ).fetchone()
    now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    value = {"nodeId": None, "slots": None, "startNotAfter": None, "observedAt": now.isoformat()}
    if not row:
        return {"waiting": {**value, "reason": "not_submitted"}}
    if row["phase"] != "queued" or row["operation"] == "cancel":
        return {}  # Sent, stopped or being cancelled: no longer a start that waits.
    node = conn.execute(
        _SLOTS + " WHERE n.node_id=%(node)s", {"single": SINGLE_SLOT, "node": row["node_id"]}
    ).fetchone()
    return {
        "waiting": {
            **value,
            "reason": _reason(conn, row, node, now),
            "nodeId": row["node_id"],
            "slots": _slots(node),
            "startNotAfter": row["not_after"].isoformat(),
        }
    }
