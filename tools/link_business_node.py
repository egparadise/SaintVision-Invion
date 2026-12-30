"""Review existing business inventory and explicitly bind one exact tenant/node pair."""
import argparse
import hashlib
import json
import os
import sys
from uuid import UUID

import psycopg
from psycopg.rows import dict_row


def review(conn, tenant, node, confirmation=None):
    conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (str(tenant),))
    # Use the same order as NodeObservation, before any business row lock.
    state = conn.execute("SELECT public.business_node_state(%s,%s,NULL,true) AS s",
                         (tenant,node)).fetchone()["s"]
    row = conn.execute("""
        SELECT b.node_id,b.hostname,b.os_type,b.os_version,b.agent_version,b.certificate_fingerprint,
               b.status,b.version,k.status AS kernel_status,k.recovery_epoch,
               c.version AS channel_version,c.certificate_sha256,c.enabled,
               b.last_heartbeat_at,k.heartbeat_at
        FROM public.nodes b
        LEFT JOIN inv.nodes k USING(tenant_id,node_id)
        LEFT JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE b.tenant_id=%s AND b.node_id=%s FOR UPDATE OF b
    """, (tenant,node)).fetchone()
    if not row or state["linked"]:
        raise ValueError("unlinked inventory row required")
    measured = state.get("measurement") or {}
    observed = {"businessHeartbeat":row.pop("last_heartbeat_at"), "kernelHeartbeat":row.pop("heartbeat_at")}
    evidence = dict(row, tenant=str(tenant), reason=state["reason"],
                    reportedOS=measured.get("os"), reportedAgent=measured.get("agent"))
    digest = hashlib.sha256(json.dumps(evidence,default=str,sort_keys=True,
                                       separators=(",",":")).encode()).hexdigest()
    if confirmation is not None:
        if confirmation != digest or state["reason"] != "ready" or row["os_type"] != measured.get("os"):
            raise ValueError("review changed or current authenticated OS and channel required")
        conn.execute("INSERT INTO inv.business_node_links(tenant_id,node_id,confirmation) VALUES(%s,%s,%s)",
                     (tenant,node,digest))
    return dict(evidence, **observed, confirmation=digest, linked=confirmation is not None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", type=UUID, required=True)
    parser.add_argument("--node")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    if args.confirm is not None and not args.node:
        parser.error("confirm one reviewed node at a time")
    with psycopg.connect(os.environ["INV_NODE_OPERATOR_DSN"], row_factory=dict_row) as c:
        c.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(args.tenant),))
        if args.node:
            result = review(c,args.tenant,args.node,args.confirm)
        else:
            result = c.execute("""SELECT b.node_id,b.hostname,b.status FROM public.nodes b
                 LEFT JOIN inv.business_node_links l USING(tenant_id,node_id)
                 WHERE b.tenant_id=%s AND l.node_id IS NULL ORDER BY b.node_id""",(args.tenant,)).fetchall()
    print(json.dumps(result,default=str,sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, psycopg.Error, KeyError) as exc:
        print("Inventory review refused:",type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
