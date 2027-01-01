"""Close only signed, unresolved work on a revoked, quarantined node.

The caller authenticates the two signatures, serializes membership changes and
owns the transaction. No stop proof is inferred: reservations stay fenced.
"""

from hashlib import sha256
import json
from uuid import UUID

from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb

from inv.contracts import validate_contract
from inv.outcomes import NO_TRACE, derived_id, failure_id
from inv.runs import event, public

ACTION = "node-revoked.outcome-unknown.may-have-completed"
TERMINAL = ("failed", "cancelled", "succeeded")


def _require(ok):
    if not ok:
        raise ValueError("revoked node work or approval differs")


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _scope(cur, tenant, node, lock):
    # The parent locks fence new claims and resources. Resources in turn
    # fence new leases. Never hold the locks while waiting for signatures.
    row = cur.execute(
        """
        SELECT c.version,c.recovery_epoch::text,c.certificate_sha256
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        JOIN inv.node_channel_audit a USING(tenant_id,node_id,version,certificate_sha256)
        WHERE n.tenant_id=%s AND n.node_id=%s AND n.status='quarantined'
        AND NOT c.enabled AND a.action='revoke' AND n.recovery_epoch=c.recovery_epoch
        AND c.recovery_epoch=(SELECT epoch FROM inv.control_epoch WHERE singleton)
        """ + (" FOR UPDATE OF n,c NOWAIT" if lock else ""),
        (tenant, node),
    ).fetchone()
    _require(row)
    if lock:
        cur.execute(
            """SELECT resource_id FROM inv.resources WHERE tenant_id=%s AND node_id=%s
                       ORDER BY resource_id FOR UPDATE NOWAIT""",
            (tenant, node),
        ).fetchall()
    return [tenant, node, *row]


def _pending(cur, tenant, node):
    return {
        r[0]
        for r in cur.execute(
            """
        SELECT l.run_id FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
        WHERE l.tenant_id=%(t)s AND r.node_id=%(n)s AND l.released_at IS NULL
        UNION
        SELECT c.run_id FROM inv.tool_claims c JOIN inv.runs r USING(tenant_id,project_id,run_id)
        LEFT JOIN inv.execution_sessions s USING(tenant_id,command_id)
        LEFT JOIN inv.execution_deliveries d USING(tenant_id,command_id)
        WHERE c.tenant_id=%(t)s AND c.node_id=%(n)s AND (
            r.state NOT IN ('succeeded','failed','cancelled') OR s.node_state<>'stopped'
            OR d.phase<>'stopped'
            OR NOT EXISTS (SELECT FROM inv.node_stop_receipts p
                WHERE (p.tenant_id,p.command_id,p.claim_id)=(c.tenant_id,c.command_id,c.claim_id)))
        """,
            {"t": tenant, "n": node},
        ).fetchall()
    }


# Approval covers the full snapshot. Subsequent stages instead verify these
# stable identities and closure invariants, independent of unrelated DDL.
# Only the receipt store can settle a session or release a claimed lease.
_CLOSED = {
    "runs": "v.project_id,v.state,v.version,v.attempt",
    "tool_claims": "v.node_id,v.command_id,v.claim_id,v.plan_digest,v.recovery_epoch",
    "resource_leases": """r.node_id,v.resource_id,v.lease_id,v.amount,v.recovery_epoch,v.fencing_token,
        CASE WHEN v.released_at IS NOT NULL AND NOT EXISTS (
            SELECT FROM inv.node_stop_receipts p
            JOIN inv.tool_claims t USING(tenant_id,command_id,claim_id)
            WHERE (p.tenant_id,p.receipt_id,t.run_id,t.node_id) =
                  (v.tenant_id,v.stop_receipt,v.run_id,r.node_id)
            AND p.envelope->'allocations' @> jsonb_build_array(jsonb_build_object(
                'nodeId',r.node_id,'lease',jsonb_build_object(
                    'leaseId',v.lease_id,'resourceId',v.resource_id,'runId',v.run_id,
                    'tenantId',v.tenant_id,'amount',v.amount,
                    'fencingToken',v.recovery_epoch::text || ':' || v.fencing_token::text)))
        ) THEN v.stop_receipt END""",
    "execution_deliveries": """v.node_id,v.command_id,v.operation,v.worker_token,v.lease_until,
        CASE WHEN v.phase='stopped' OR
            (v.phase='uncertain' AND v.next_attempt_at='9999-01-01 00:00:00+00')
            THEN 'closed' ELSE 'open' END""",
    "execution_sessions": """v.node_id,v.command_id,v.instance_id,v.last_sequence,v.acked_sequence,
        v.ended_reason,v.stop_cause,v.node_state IN ('unconfirmed','stopped')""",
    "terminal_connections": "v.command_id,v.connection_id",
    "execution_attempts": "v.node_id,v.command_id,v.attempt",
    "result_commitments": "v.command_id,v.attempt,v.object_id,v.evidence_id,v.content_hash",
    "result_completions": "v.command_id,v.attempt,v.evidence_id",
}

# A Run may have moved. Ignore historical work on another Node only after
# it settled. The claim and its dependent rows are checked independently.
_SETTLED = {
    "resource_leases": "v.released_at IS NOT NULL",
    "tool_claims": """EXISTS (SELECT FROM inv.node_stop_receipts p
        WHERE (p.tenant_id,p.command_id,p.claim_id)=(v.tenant_id,v.command_id,v.claim_id))""",
    "execution_deliveries": "v.phase='stopped'",
    "execution_sessions": "v.node_state='stopped'",
    "terminal_connections": "v.connection_id IS NULL OR v.expires_at<=clock_timestamp()",
    "node_stop_receipts": "true",
    "execution_attempts": "true",  # FK to a claim checked above
}


def _rows(cur, tenant, node, runs, lock, *, closed=False):
    """Hash approved or settled rows inside PostgreSQL. No permits, payloads or paths leave it."""
    parts = {key: [] for key in runs}
    if not runs:
        return {}
    params = (tenant, sorted(runs))
    # A retired command on an unrelated, settled run is historical evidence.
    # Never mix an older recovery generation into the runs being closed here.
    _require(cur.execute("""
        SELECT 1 FROM inv.tool_claims WHERE tenant_id=%s AND run_id=ANY(%s::text[])
          AND recovery_epoch IS DISTINCT FROM (SELECT epoch FROM inv.control_epoch WHERE singleton)
        UNION ALL SELECT 1 FROM inv.resource_leases WHERE tenant_id=%s AND run_id=ANY(%s::text[])
          AND recovery_epoch IS DISTINCT FROM (SELECT epoch FROM inv.control_epoch WHERE singleton)
        LIMIT 1""", params + params).fetchone() is None)
    # A run shared with a different node cannot be closed by this approval.
    for table, source, owner in (
        ("runs", "inv.runs v", "NULL::text"),
        ("tool_claims", "inv.tool_claims v", "v.node_id"),
        (
            "resource_leases",
            "inv.resource_leases v JOIN inv.resources r USING(tenant_id,resource_id)",
            "r.node_id",
        ),
        ("execution_deliveries", "inv.execution_deliveries v", "v.node_id"),
        ("execution_sessions", "inv.execution_sessions v", "v.node_id"),
        (
            "terminal_connections",
            "inv.terminal_connections v JOIN inv.tool_claims c USING(tenant_id,command_id)",
            "c.node_id",
        ),
        (
            "node_stop_receipts",
            "inv.node_stop_receipts v JOIN inv.tool_claims c USING(tenant_id,command_id)",
            "c.node_id",
        ),
        ("execution_attempts", "inv.execution_attempts v", "v.node_id"),
        ("result_commitments", "inv.result_commitments v", "NULL::text"),
        ("result_completions", "inv.result_completions v", "NULL::text"),
    ):
        key = "c.run_id" if owner == "c.node_id" else "v.run_id"
        if closed and table == "node_stop_receipts":
            # Late receipts do not alter the approved identities. Their lease
            # bindings are verified in the resource_leases projection.
            continue
        value = f"ROW({_CLOSED[table]})" if closed else "v"
        settled = _SETTLED.get(table, "false")
        query = f"""SELECT {key},{owner},encode(sha256(record_send({value})),'hex'),({settled})
                    FROM {source} WHERE v.tenant_id=%s AND {key}=ANY(%s::text[]) ORDER BY 1,3"""
        for run, bound, digest, settled_elsewhere in cur.execute(
            query + (" FOR UPDATE OF v NOWAIT" if lock else ""), params
        ).fetchall():
            if bound is not None and bound != node:
                _require(settled_elsewhere)
                continue
            parts[run].append([table, digest])
    return {key: _digest(value) for key, value in parts.items()}


def _begin(conn, tenant):
    _require(conn.info.transaction_status == TransactionStatus.INTRANS)
    tenant = str(UUID(str(tenant)))
    _require(conn.execute("SELECT current_setting('inv.tenant_id',true)").fetchone() == (tenant,))
    return tenant


def snapshot(conn, tenant, node_id):
    """Unsigned inspection. Apply re-reads the same set under locks."""
    tenant = _begin(conn, tenant)
    with conn.cursor(row_factory=tuple_row) as cur:
        scope = _scope(cur, tenant, node_id, False)
        return _digest([scope, _rows(cur, tenant, node_id, _pending(cur, tenant, node_id), False)])


def _close(conn, tenant, node, ids):
    # Always match both parts of the tenant-local run identity.
    with conn.cursor(row_factory=dict_row) as cur:
        runs = cur.execute(
            """SELECT * FROM inv.runs WHERE tenant_id=%s AND run_id=ANY(%s::text[])
                               ORDER BY run_id FOR UPDATE""",
            (tenant, ids),
        ).fetchall()
        _require(len(runs) == len(ids))
        for run in runs:
            _require(run["state"] != "succeeded")
            if run["state"] not in TERMINAL:
                updated = cur.execute(
                    """UPDATE inv.runs SET state='failed',version=version+1,
                    updated_at=clock_timestamp() WHERE tenant_id=%s AND run_id=%s AND version=%s RETURNING *""",
                    (tenant, run["run_id"], run["version"]),
                ).fetchone()
                _require(updated)
                event(conn, tenant, run["run_id"], "inv.run.state_changed", public(updated))
        args = (tenant, node, ids)
        # stopped requires a physical receipt, withdrawn a permanent withdrawal.
        # Uncertain cannot return to queued. Use a finite far-future value:
        # late workers read the full row and psycopg cannot decode infinity.
        cur.execute(
            """UPDATE inv.execution_deliveries SET phase='uncertain',operation=NULL,
            worker_token=NULL,lease_until=NULL,next_attempt_at='9999-01-01 00:00:00+00',updated_at=clock_timestamp()
            WHERE tenant_id=%s AND node_id=%s AND run_id=ANY(%s::text[]) AND phase IN ('queued','uncertain')""",
            args,
        )
        cur.execute(
            """UPDATE inv.execution_sessions SET node_state='unconfirmed',
            ended_reason=coalesce(ended_reason,'authority_lost'),stop_cause=coalesce(stop_cause,'unknown')
            WHERE tenant_id=%s AND node_id=%s AND run_id=ANY(%s::text[]) AND node_state<>'stopped'""",
            args,
        )
        cur.execute(
            """UPDATE inv.terminal_connections x SET connection_id=NULL,expires_at=clock_timestamp()
            FROM inv.tool_claims c WHERE c.tenant_id=%s AND c.node_id=%s AND c.run_id=ANY(%s::text[])
            AND (x.tenant_id,x.command_id)=(c.tenant_id,c.command_id) AND x.connection_id IS NOT NULL""",
            args,
        )
        return runs


def close_work(conn, tenant, node_id, expected_sha256):
    """Consume exactly the caller-approved list. The savepoint never commits its parent."""
    tenant = _begin(conn, tenant)
    with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        scope = _scope(cur, tenant, node_id, True)
        ids = sorted(_pending(cur, tenant, node_id))
        before = _rows(cur, tenant, node_id, ids, True)
        _require(_digest([scope, before]) == expected_sha256)
        if not ids:
            return
        _require(
            not cur.execute(
                """SELECT 1 FROM inv.evidence WHERE tenant_id=%s
            AND run_id=ANY(%s::text[]) AND envelope->>'action'=%s LIMIT 1""",
                (tenant, ids, ACTION),
            ).fetchone()
        )
        runs = _close(conn, tenant, node_id, ids)
        after = _rows(cur, tenant, node_id, ids, False, closed=True)
        now = cur.execute("SELECT clock_timestamp()").fetchone()[0]
        for run in runs:
            key = run["run_id"]
            eid = (
                failure_id(key)
                if run["state"] not in TERMINAL
                else derived_id("renewal-unknown:" + expected_sha256 + ":" + key)
            )
            envelope = dict(
                evidenceId=eid,
                tenantId=tenant,
                runId=key,
                traceId=run["trace_id"] or NO_TRACE,
                timestamp=now.isoformat(),
                actorId=node_id,
                action=ACTION,
                policyDecisionId=expected_sha256,
                inputSha256=before[key],
                outputSha256=after[key],
                result="failed",
            )
            validate_contract("EvidenceEnvelope", envelope)
            cur.execute(
                """INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope)
                           VALUES(%s,%s,%s,%s)""",
                (tenant, key, eid, Jsonb(envelope)),
            )
        require_closed(conn, tenant, node_id, expected_sha256)


def require_closed(conn, tenant, node_id, expected_sha256):
    """Reconstruct the approved digest from immutable evidence, checking current work too."""
    tenant = _begin(conn, tenant)
    with conn.cursor(row_factory=tuple_row) as cur:
        scope = _scope(cur, tenant, node_id, True)
        proofs = cur.execute(
            """SELECT run_id,envelope FROM inv.evidence WHERE tenant_id=%s
            AND envelope->>'actorId'=%s AND envelope->>'action'=%s
            AND envelope->>'policyDecisionId'=%s""",
            (tenant, node_id, ACTION, expected_sha256),
        ).fetchall()
        before = {key: e["inputSha256"] for key, e in proofs}
        _require(len(before) == len(proofs) and _digest([scope, before]) == expected_sha256)
        _require(_pending(cur, tenant, node_id) <= before.keys())
        _require(
            _rows(cur, tenant, node_id, before, True, closed=True)
            == {key: e["outputSha256"] for key, e in proofs}
        )
