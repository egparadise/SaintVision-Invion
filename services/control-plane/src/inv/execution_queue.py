"""What an operator can tell from the delivery table about waiting work."""

from .containment import operator


def observe(conn, principal):
    """Count work not handed to a Node yet, and when a worker last changed a delivery.

    Nothing records that a worker is alive, so this never says that it is. An empty
    queue is no basis for a judgement. A long wait is a reason to look at the worker,
    not proof that it stopped: work also waits for a closed or busy Node.
    """
    operator(conn, principal)
    # attempts counts worker reservations, so an unclaimed insert is not processing.
    # A withdrawal is written by the device tool, not by a worker.
    row = conn.execute(
        """SELECT t.observed_at, q.waiting, q.last_processed,
            floor(extract(epoch FROM greatest(t.observed_at-q.oldest,interval '0')))::bigint AS oldest_seconds
        FROM (SELECT clock_timestamp() AS observed_at) t CROSS JOIN (
            SELECT count(*) FILTER (WHERE phase='queued') AS waiting,
                min(created_at) FILTER (WHERE phase='queued') AS oldest,
                max(updated_at) FILTER (WHERE attempts>0 AND phase<>'withdrawn') AS last_processed
            FROM inv.execution_deliveries) q"""
    ).fetchone()
    last = row["last_processed"]
    return {
        "observedAt": row["observed_at"].isoformat(),
        "assessment": "work_waiting" if row["waiting"] else "no_basis",
        "waitingCount": row["waiting"],
        "oldestWaitingSeconds": row["oldest_seconds"] if row["waiting"] else None,
        "lastProcessedAt": last.isoformat() if last else None,
    }
