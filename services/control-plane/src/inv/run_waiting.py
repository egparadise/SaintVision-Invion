"""Why a queued start has not been sent yet, and the slots this project uses on its Nodes.

A READ MODEL of the decision :meth:`inv.dispatch.DeliveryQueue.acquire` takes, in the same
order and over the same rows. The queue never reads this. Only facts recorded in the database
are named: what a single delivery worker is able to renew is not recorded, so a start held only
by that is reported as ``no_recorded_blocker`` and never explained by a guess.

A Node is shared between projects. What other projects use is never returned, neither as a
number nor as a kind of work. A Run held by anything but its own project's use learns one fact,
``node_busy``, in one form for every kind and number of other executions. That fact does tell
that other work exists on the Node; it is accepted, because it is why this Run waits.

Each answer is one plain SELECT, so it is one snapshot and takes no Run, delivery or grant lock.
It runs in its own transaction, before the short one that locks the grant: a permission
withdrawn in between still refuses the answer.
"""

from .contracts import validate_contract
from .errors import DomainError

#: Protocol 1, and every Node without operator limits, runs one execution at a time.
SINGLE_SLOT = 1

#: A short start waits only for another short start that a worker is carrying out now.
_SHORT_ACTIVE = """(d.operation='execute' AND d.lease_until>clock_timestamp()
  AND NOT EXISTS(SELECT 1 FROM inv.execution_sessions x
    WHERE (x.tenant_id,x.command_id)=(d.tenant_id,d.command_id)))"""


def _sent(node, protocol):
    """Starts that hold a place on a Node: sent, and their physical stop is not confirmed."""
    return f"""SELECT count(*) FROM inv.execution_deliveries d
      WHERE d.node_id={node} AND d.phase='uncertain' AND ({protocol}>=2 OR {_SHORT_ACTIVE})"""


_NODE_SLOTS = f"""SELECT p.node_id,coalesce(l.max_concurrent,{SINGLE_SLOT}) AS slot_limit,
  ({_sent("p.node_id", "coalesce(l.protocol_max,1)")} AND d.project_id=p.project_id) AS own
FROM inv.project_nodes p LEFT JOIN inv.node_execution_limits l USING(tenant_id,node_id)
WHERE p.project_id=%s AND p.enabled ORDER BY p.node_id"""

_WAITING = f"""SELECT r.version,q.node_id,q.phase,q.operation,q.not_after,q.renewable,
  clock_timestamp() AS now,q.not_after<=clock_timestamp() AS late,
  coalesce(l.protocol_max,1) AS protocol,coalesce(l.max_concurrent,{SINGLE_SLOT}) AS slot_limit,
  (SELECT long_run_closed FROM inv.tenant_controls) AS closed,
  EXISTS(SELECT 1 FROM inv.project_nodes p WHERE (p.project_id,p.node_id)=(r.project_id,q.node_id)
    AND p.enabled) AS assigned,
  EXISTS(SELECT 1 FROM inv.node_renewal_fences f WHERE f.node_id=q.node_id
    AND f.phase IN ('waiting','restarting','isolated')) AS renewal,
  ({_sent("q.node_id", "coalesce(l.protocol_max,1)")}) AS used,
  ({_sent("q.node_id", "coalesce(l.protocol_max,1)")} AND d.project_id=r.project_id) AS own,
  EXISTS(SELECT 1 FROM inv.execution_deliveries d WHERE d.node_id=q.node_id
    AND d.phase='uncertain' AND {_SHORT_ACTIVE}) AS short,
  EXISTS(SELECT 1 FROM inv.execution_deliveries d WHERE d.node_id=q.node_id
    AND d.project_id=r.project_id AND d.phase='uncertain' AND {_SHORT_ACTIVE}) AS own_short
FROM inv.runs r LEFT JOIN LATERAL (
  SELECT e.node_id,e.phase,e.operation,c.not_after,EXISTS(SELECT 1 FROM inv.execution_sessions s
      WHERE (s.tenant_id,s.command_id)=(e.tenant_id,e.command_id)) AS renewable
  FROM inv.execution_deliveries e JOIN inv.tool_claims c USING(tenant_id,command_id)
  WHERE (e.tenant_id,e.run_id)=(r.tenant_id,r.run_id)
  ORDER BY e.created_at DESC,e.command_id DESC LIMIT 1) q ON true
LEFT JOIN inv.node_execution_limits l ON (l.tenant_id,l.node_id)=(r.tenant_id,q.node_id)
WHERE r.run_id=%s AND r.state='scheduled'"""


def _slots(row):
    return {"nodeId": row["node_id"], "limit": row["slot_limit"], "usedByProject": row["own"]}


def serve_node_slots(control, principal, project):
    """HTTP handler body of ``GET /v1/projects/{project}/node-slots``."""
    validate_contract("ProjectId", project)
    with control.db.transaction(principal.tenant_id) as conn:
        rows = conn.execute(_NODE_SLOTS, (project,)).fetchall()
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    with control.db.transaction(principal.tenant_id) as conn:
        control.grant(conn, principal, project)
    result = {
        "projectId": project,
        "nodes": [_slots(row) for row in rows],
        "observedAt": now.isoformat(),
    }
    validate_contract("NodeSlotsView", result)
    return result


def _reason(row):
    if not row["assigned"]:
        return "node_not_assigned"  # Nothing about a Node the project may no longer look at.
    if row["renewal"]:
        return "node_renewal"
    if row["late"]:
        return "start_deadline_passed"
    if row["renewable"]:
        if row["protocol"] < 2:
            return "node_long_run_unsupported"
        if row["closed"]:
            return "long_runs_closed"
        if row["own"] >= row["slot_limit"]:
            return "node_slots_full"
        return "node_busy" if row["used"] >= row["slot_limit"] else "no_recorded_blocker"
    if row["own_short"]:
        return "node_short_run_active"
    return "node_busy" if row["short"] else "no_recorded_blocker"


def read(db, tenant, run_id):
    """``(version, waiting)`` of a scheduled Run whose start has not been sent, else ``None``.

    Not authorized here: the caller shows it only after its own check of the same Run version.
    """
    try:
        validate_contract("RunId", run_id)
    except DomainError:
        return None  # The caller's own check refuses this Run.
    with db.transaction(tenant) as conn:
        row = conn.execute(_WAITING, (run_id,)).fetchone()
    if not row:
        return None
    if row["phase"] is None:
        reason, node, slots, deadline = "not_submitted", None, None, None
    elif row["phase"] != "queued" or row["operation"] == "cancel":
        return None  # Sent, stopped or being cancelled: no longer a start that waits.
    else:
        reason, node, slots = _reason(row), row["node_id"], None
        # Beside node_busy the numbers would tell how much the others use.
        slots = None if reason in {"node_not_assigned", "node_busy"} else _slots(row)
        deadline = row["not_after"].isoformat()
    return row["version"], {
        "reason": reason,
        "nodeId": node,
        "slots": slots,
        "startNotAfter": deadline,
        "observedAt": row["now"].isoformat(),
    }
