"""Node-local admission ordering shared by regular renewal and execution.

Readers enter only on an admission path. Receipt ingestion and cancellation never
wait on a renewal decision. PostgreSQL releases the advisory lock on transaction end.
"""

from .errors import DomainError


def lock_node(conn, tenant, node):
    # A separate READ COMMITTED statement sees a fence committed while waiting.
    # Renewal takes this same lock and never locks a Run.
    if conn.execute(
        "SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE",
        (tenant, node),
    ).fetchone() is None:
        raise DomainError("RES-0004", "Node not found", 404)


def admission_closed(conn, tenant, node):
    lock_node(conn, tenant, node)
    return conn.execute(
        "SELECT 1 FROM inv.node_renewal_fences WHERE tenant_id=%s AND node_id=%s "
        "AND phase IN ('waiting','restarting')", (tenant, node),
    ).fetchone() is not None


def require_open(conn, tenant, node):
    if admission_closed(conn, tenant, node):
        raise DomainError("RES-0006", "Regular renewal has paused admission on this Node", 409, retryable=True)
