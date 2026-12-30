"""Commit one withdrawal under the existing containment and enrollment fences.

The integration caller passes the canonical original membership and digest from its
verified CP checkpoint, and the two CP probe records and independent onsite record.
The state projection is regenerated only after this transaction commits.
"""
from datetime import timedelta
import json
from uuid import UUID, uuid5

from psycopg.types.json import Jsonb
from node_departure_receipt import canonical, digest, read_chain, receipt_for, require, stamp, unique


def snapshot(conn, tenant, node):
    params = (tenant,node)
    leases = conn.execute("""
        SELECT l.lease_id,l.run_id,l.fencing_token FROM inv.resource_leases l JOIN inv.resources r
        USING(tenant_id,resource_id) WHERE l.tenant_id=%s AND r.node_id=%s AND l.released_at IS NULL
        ORDER BY l.lease_id FOR UPDATE OF l,r""",params).fetchall()
    deliveries = conn.execute("""
        SELECT command_id::text,run_id,phase,attempts FROM inv.execution_deliveries
        WHERE tenant_id=%s AND node_id=%s AND phase IN ('queued','uncertain')
        ORDER BY command_id FOR UPDATE""",params).fetchall()
    runs = conn.execute("""
        SELECT r.run_id,r.state,r.version FROM inv.runs r WHERE r.tenant_id=%s AND
        (r.run_id=ANY(%s::text[]) OR (r.state NOT IN ('cancelled','failed','succeeded') AND EXISTS
          (SELECT FROM inv.tool_claims c WHERE c.tenant_id=r.tenant_id AND c.run_id=r.run_id AND c.node_id=%s)))
        ORDER BY r.run_id FOR UPDATE""",(tenant,[row[1] for row in leases+deliveries],node)).fetchall()
    return {"leases":dict((k,list(v)) for k,*v in leases),
            "deliveries":dict((k,list(v)) for k,*v in deliveries),
            "runs":dict((k,list(v)) for k,*v in runs)}


def observations(doc, records, now):
    target = doc["receipt"]["removedNodeId"]
    observed = []
    for key in ("firstProbe","secondProbe","onsiteEvidence"):
        raw = records[key]
        require(digest(raw)==doc[key], "failure evidence differs")
        record = json.loads(raw,object_pairs_hook=unique)
        require(record["tenant"]==doc["tenant"] and record["epoch"]==doc["epoch"] and record["node"]==target
                and record["certificate"]==doc["certificate"] and record["channelVersion"]==doc["channelVersion"],
                "failure evidence scope differs")
        observed.append(stamp(record["utc"]))
        if key=="onsiteEvidence":
            require(record["physicalOrNetworkIsolationConfirmed"] is True and record["result"]=="hardware-failure"
                    and record["author"]!=doc["requester"], "independent onsite isolation evidence required")
        else:
            require(record["result"]=="no-authenticated-response", "device answered or probe indeterminate")
    require(stamp(doc["isolatedAt"]) <= observed[0] <= observed[1] <= now
            and observed[1]-observed[0] >= timedelta(hours=1)
            and now-observed[1] <= timedelta(minutes=15)
            and stamp(doc["isolatedAt"]) <= observed[2] <= now, "failure observation interval differs")


def close_work(conn, doc, work):
    tenant, node, grant = doc["tenant"], doc["receipt"]["removedNodeId"], doc["authorization"]
    for run,(state,version) in work["runs"].items():
        if state in ("succeeded","cancelled","failed"):
            continue
        # Deterministic event identity. The outcome of the lost execution remains unknown.
        eid="evd_"+uuid5(UUID(grant),run).hex[:26].upper()
        envelope=dict(tenantId=tenant,runId=run,evidenceId=eid,result="failed",reason="device_withdrawn_outcome_unknown",
                      authorization=grant,nodeId=node,lastAuthenticatedHeartbeat=doc["lastHeartbeat"])
        conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope) VALUES(%s,%s,%s,%s)",
                     (tenant,run,eid,Jsonb(envelope)))
        changed=conn.execute("""UPDATE inv.runs SET state='failed',version=version+1,updated_at=clock_timestamp()
            WHERE tenant_id=%s AND run_id=%s AND version=%s AND state=%s""",(tenant,run,version,state))
        require(changed.rowcount==1, "run changed")
    conn.execute("""UPDATE inv.execution_deliveries SET phase='withdrawn',withdrawal_authorization=%s,
        operation=NULL,worker_token=NULL,lease_until=NULL,updated_at=clock_timestamp()
        WHERE tenant_id=%s AND node_id=%s AND command_id=ANY(%s::uuid[])""",(grant,tenant,node,list(work["deliveries"])))
    conn.execute("""UPDATE inv.resource_leases SET released_at=clock_timestamp(),withdrawal_authorization=%s
        WHERE tenant_id=%s AND lease_id=ANY(%s::text[])""",(grant,tenant,list(work["leases"])))
    conn.execute("UPDATE inv.resources SET offered=0 WHERE tenant_id=%s AND node_id=%s",(tenant,node))


def apply(conn,raw,signatures,*,tenant,epoch,original_commit_sha256,original_members,records):
    """The caller owns the transaction. Never perform filesystem writes inside it."""
    require(not conn.autocommit, "transaction required")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(tenant),))
    chain=read_chain(conn,tenant=tenant,epoch=epoch,original_commit_sha256=original_commit_sha256)
    for old in chain:
        if old["approvalSha256"]==digest(raw):
            return old
    # A short administrative transaction. Serialize admission, channel changes and late results.
    conn.execute("""LOCK TABLE inv.tenant_controls,inv.node_channels,inv.nodes,inv.resources,inv.resource_leases,
        inv.tool_claims,inv.runs,inv.execution_deliveries IN SHARE ROW EXCLUSIVE MODE NOWAIT""")
    now=conn.execute("SELECT clock_timestamp()").fetchone()[0]
    doc,row=receipt_for(raw,signatures,now)
    require(row["originalCommitSha256"]==original_commit_sha256 and doc["original"]==original_members
            and row["tenant"]==str(tenant) and row["epoch"]==str(epoch), "trusted CP checkpoint differs")
    require(row["previousReceiptSha256"]==(chain[-1]["receiptSha256"] if chain else None)
            and row["generation"]==len(chain)+1 and doc["previouslyRemoved"]==
            {r["removedSlot"]:r["removedNodeId"] for r in chain}, "different withdrawal predecessor")
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchone()==(str(epoch),)
            and conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE",(tenant,)).fetchone()==(True,),
            "current epoch and closed assignment required")
    node=row["removedNodeId"]
    facts=conn.execute("""SELECT n.status,n.heartbeat_at,c.enabled,c.version,c.certificate_sha256,c.recovery_epoch::text
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s AND n.node_id=%s FOR UPDATE""",(tenant,node)).fetchone()
    require(facts==("quarantined",stamp(doc["lastHeartbeat"]),False,doc["channelVersion"],doc["certificate"],str(epoch)),
            "isolated device changed")
    observations(doc,records,now)
    for member in row["remaining"]:
        require(conn.execute("""SELECT version,enabled FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s
            AND recovery_epoch=%s FOR SHARE""",(tenant,member["nodeId"],epoch)).fetchone()==(member["channelVersion"],True),
            "survivor channel differs")
    work=snapshot(conn,tenant,node)
    require(digest(canonical(work))==doc["workDigest"], "approved work changed")
    conn.execute("""INSERT INTO sv_transition.membership_withdrawals
        (authorization,tenant,epoch,original_commit,generation,removed_node,removed_slot,approval,signatures,
         confirmed_at,receipt,work_snapshot,evidence_records) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (doc["authorization"],tenant,epoch,original_commit_sha256,row["generation"],node,row["removedSlot"],raw,
         Jsonb(signatures),now,Jsonb(row),Jsonb(work),Jsonb({k:v.hex() for k,v in records.items()})))
    close_work(conn,doc,work)
    conn.execute("""UPDATE inv.node_channels SET enabled=false,version=version+1
        WHERE tenant_id=%s AND node_id=%s""",(tenant,node))
    return row
