"""Node-local admission ordering shared by regular renewal and execution.

Readers enter only on an admission path. Receipt ingestion and cancellation never
wait on a renewal decision. PostgreSQL releases the locks on transaction end.
"""

from .errors import DomainError


def admission_closed(conn, tenant, node):
    # The trigger adding a fence takes the exclusive side before it can commit.
    conn.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended(%s,0))",
        (f"inv.node-renewal:{tenant}:{node}",),
    )
    return conn.execute(
        "SELECT 1 FROM inv.node_renewal_fences WHERE tenant_id=%s AND node_id=%s "
        "AND phase IN ('waiting','restarting')", (tenant, node),
    ).fetchone() is not None


def require_open(conn, tenant, node):
    if admission_closed(conn, tenant, node):
        raise DomainError("RES-0006", "Regular renewal has paused admission on this Node", 409, retryable=True)
