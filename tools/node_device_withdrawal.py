"""Commit one withdrawal under the existing containment and enrollment fences.

The integration caller passes the canonical original membership and digest from its
verified CP checkpoint, and the two CP probe records and independent onsite record.
The state projection is regenerated only after this transaction commits.
"""
from datetime import timedelta
import json
from pathlib import Path
import time
from uuid import UUID, uuid5

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from inv.runs import event, public
from node_withdrawal_lineage import verify_origin
from node_withdrawal_membership import verify_recovery_binding
from node_departure_receipt import (PURPOSE, canonical, digest, read_withdrawals, receipt_for, referenced_departures,
                                    require, single_document, stamp, unique, unsigned_receipt)

NOT_CLOSED = "DEPARTURE_NOT_CLOSED: record and close the regular departure of this device first"


def clock_anchor(conn):
    """Capture before collecting the three signatures on this CP host."""
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
    boot_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    wall = conn.execute("SELECT sv_transition.withdrawal_now()").fetchone()[0]
    return dict(bootId=boot_id, bootNs=boot_ns, utc=wall.isoformat())


def check_clock(conn, doc):
    current = clock_anchor(conn)
    original = doc["clockAnchor"]
    require(current["bootId"] == original["bootId"] and current["bootNs"] >= original["bootNs"],
            "withdrawal requires a fresh request after CP reboot")
    elapsed_us = (current["bootNs"] - original["bootNs"]) // 1000
    lower = stamp(original["utc"]) + timedelta(microseconds=elapsed_us)
    wall = stamp(current["utc"])
    require(wall >= stamp(original["utc"]) and max(wall, lower) < stamp(doc["expires"]),
            "withdrawal expired on database or elapsed clock")
    return wall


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
    linked_evidence = conn.execute("""SELECT EXISTS(SELECT FROM pg_catalog.pg_attribute
        WHERE attrelid='inv.evidence'::regclass AND attname='command_id' AND attnum>0 AND NOT attisdropped)""").fetchone()[0]
    # Legacy successes link through result_completions. Newer schemas can also
    # link failure/denial evidence directly to the admitted command.
    link = ("LEFT JOIN inv.evidence e ON e.tenant_id=c.tenant_id AND e.command_id=c.command_id"
            if linked_evidence else "")
    prior = "e.evidence_id" if linked_evidence else "NULL::text"
    claims = conn.execute(f"""SELECT c.command_id::text,c.run_id,{prior} FROM inv.tool_claims c
        {link} WHERE c.tenant_id=%s AND c.node_id=%s
        AND NOT EXISTS(SELECT FROM inv.node_stop_receipts s WHERE (s.tenant_id,s.command_id)=(c.tenant_id,c.command_id))
        AND NOT EXISTS(SELECT FROM inv.result_completions s WHERE (s.tenant_id,s.command_id)=(c.tenant_id,c.command_id))
        ORDER BY c.command_id""",params).fetchall()
    runs = conn.execute("""
        SELECT r.run_id,r.state,r.version FROM inv.runs r WHERE r.tenant_id=%s AND
        (r.run_id=ANY(%s::text[]) OR (r.state NOT IN ('cancelled','failed','succeeded') AND EXISTS
          (SELECT FROM inv.tool_claims c WHERE c.tenant_id=r.tenant_id AND c.run_id=r.run_id AND c.node_id=%s)))
        ORDER BY r.run_id FOR UPDATE""",(tenant,[row[1] for row in leases+deliveries+claims],node)).fetchall()
    return {"linkedEvidence":linked_evidence,"claims":{cmd:[run,prior] for cmd,run,prior in claims},
            "leases":dict((k,list(v)) for k,*v in leases),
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
            expected = "hardware-failure"
            if "overlapTermination" in doc:
                expected = "isolated-interrupted-publication"
                require(record.get("overlapTermination") == doc["overlapTermination"],
                        "onsite interruption evidence differs")
            require(record["physicalOrNetworkIsolationConfirmed"] is True and record["result"]==expected
                    and record["author"]!=doc["requester"], "independent onsite isolation evidence required")
        else:
            require(record["result"]=="no-authenticated-response", "device answered or probe indeterminate")
    require(stamp(doc["isolatedAt"]) <= observed[0] <= observed[1] <= now
            and observed[1]-observed[0] >= timedelta(hours=1)
            and now-observed[1] <= timedelta(minutes=15)
            and stamp(doc["isolatedAt"]) <= observed[2] <= now, "failure observation interval differs")


def close_work(conn, doc, work):
    tenant, node, grant = doc["tenant"], doc["receipt"]["removedNodeId"], doc["authorization"]
    by_run={}
    for command,(run,prior) in work["claims"].items():
        by_run.setdefault(run,[]).append((command, prior))
    for run,(state,version) in work["runs"].items():
        targets=by_run.get(run,[])
        if not targets and state not in ("succeeded","cancelled","failed"):
            targets=[(None,None)]
        for command,prior in targets:
            if prior is not None:
                continue
            eid="evd_"+uuid5(UUID(grant),command or run).hex[:26].upper()
            envelope=dict(tenantId=tenant,runId=run,evidenceId=eid,result="failed",reason="device_withdrawn_outcome_unknown",
                          authorization=grant,nodeId=node,lastAuthenticatedHeartbeat=doc["lastHeartbeat"])
            if command:
                envelope["commandId"]=command
            if work["linkedEvidence"]:
                conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope,command_id) VALUES(%s,%s,%s,%s,%s)",
                             (tenant,run,eid,Jsonb(envelope),command))
            else:
                conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope) VALUES(%s,%s,%s,%s)",
                             (tenant,run,eid,Jsonb(envelope)))
        if state in ("succeeded","cancelled","failed"):
            continue
        with conn.cursor(row_factory=dict_row) as cursor:
            updated = cursor.execute(
                """UPDATE inv.runs SET state='failed',version=version+1,updated_at=clock_timestamp()
                   WHERE tenant_id=%s AND run_id=%s AND version=%s AND state=%s RETURNING *""",
                (tenant, run, version, state),
            ).fetchone()
        require(updated is not None, "run changed")
        event(conn, tenant, run, "inv.run.state_changed", public(updated))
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
    with conn.transaction():
        return _apply(conn, raw, signatures, tenant, epoch, original_commit_sha256, original_members, records)


def rehearse(conn, raw, *, tenant, epoch, original_commit_sha256, original_members, records):
    """Rehearse admission. A single-operator draft has no decision to consume yet.

    The document is not signed yet, so nothing from here can be kept.
    """
    require(not conn.autocommit, "transaction required")
    with conn.transaction(force_rollback=True):
        _apply(conn, raw, None, tenant, epoch, original_commit_sha256, original_members, records, rehearsal=True)


def require_departure(conn, doc):
    """An ordinary withdrawal follows the closed regular departure once that ledger is installed."""
    from node_withdrawal_lineage import closed, regular_departures
    found = regular_departures(conn, dict(tenantId=doc["tenant"], epoch=doc["epoch"]))
    if found is None:
        require("departure" not in doc, "regular departure ledger is not installed")
        return
    row = found.get(doc["receipt"]["removedNodeId"])
    if doc["purpose"] == PURPOSE:
        require(row is not None and row["archiveSha256"] is not None and "departure" in doc, NOT_CLOSED)
        closed(found, doc["departure"])
    else:
        require(row is None, "a departed device requires an ordinary withdrawal")


def _apply(conn, raw, signatures, tenant, epoch, original_commit_sha256, original_members, records, *, rehearsal=False):
    facts=[]
    chain=read_withdrawals(conn,tenant=tenant,epoch=epoch,facts=facts)
    for old in chain:
        if old["approvalSha256"]==digest(raw) and old["originalCommitSha256"]==original_commit_sha256:
            stored=conn.execute("""SELECT signatures,evidence_records FROM sv_transition.membership_withdrawals
                WHERE tenant=%s AND epoch=%s AND original_commit=%s AND generation=%s""",
                (tenant,epoch,original_commit_sha256,old["generation"])).fetchone()
            require(stored==(signatures,{k:v.hex() for k,v in records.items()}), "retry requires the original signed approval")
            return old
    # Ordinary admissions lock the tenant barrier before their Run and resource rows.
    # Holding it exclusively serializes this tenant without blocking unrelated fleets.
    control=conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE NOWAIT",
                         (tenant,)).fetchone()
    require(control==(True,), "closed assignment required")
    now=conn.execute("SELECT sv_transition.withdrawal_now()").fetchone()[0]
    from node_departure_receipt import draft_mode
    single = single_document(raw)
    if single:
        require(rehearsal or signatures == {}, "single withdrawal cannot have detached signatures")
        doc, row = unsigned_receipt(raw, now, single=True)
        fields = draft_mode(conn, tenant)
        require(fields and fields.items() <= doc.items(), "withdrawal mode changed")
    else:
        from node_authority import require_two
        require_two(conn, tenant)
        doc, row = unsigned_receipt(raw, now) if rehearsal else receipt_for(raw, signatures, now)
    check_clock(conn, doc)
    require(row["originalCommitSha256"]==original_commit_sha256 and doc["original"]==original_members
            and row["tenant"]==str(tenant) and row["epoch"]==str(epoch), "trusted CP checkpoint differs")
    # Withdrawals of this batch share its roster. An earlier batch is connected by its lineage.
    segment=[r for r in chain if r["originalCommitSha256"]==original_commit_sha256]
    require(row["previousReceiptSha256"]==(chain[-1]["receiptSha256"] if chain else None)
            and row["generation"]==len(chain)+1 and chain[len(chain)-len(segment):]==segment
            and doc["previouslyRemoved"]==
            {r["removedSlot"]:r["removedNodeId"] for r in segment}, "different withdrawal predecessor")
    require_departure(conn,doc)
    verify_origin(conn,doc,row,records,chain,{old["receiptSha256"]:item["authorization"]
                  for old,item in zip(chain,facts,strict=True)},
                  referenced_departures(conn,tenant,epoch,[(doc,records)]))
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchone()==(str(epoch),),
            "current epoch required")
    node=row["removedNodeId"]
    channel=conn.execute("""SELECT n.status,n.heartbeat_at,c.enabled,c.version,c.certificate_sha256,c.recovery_epoch::text
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s AND n.node_id=%s FOR UPDATE""",(tenant,node)).fetchone()
    require(channel==("quarantined",stamp(doc["lastHeartbeat"]),False,doc["channelVersion"],doc["certificate"],str(epoch)),
            "isolated device changed")
    observations(doc,records,now)
    # Only new withdrawals require this observation. Stored approvals remain
    # verifiable using the evidence contract in force when they were admitted.
    onsite = json.loads(records["onsiteEvidence"],object_pairs_hook=unique)
    require(onsite.get("hostBoot") in ("inactive-disabled","powered-off-physically-isolated"),
            "independent host supervision stop evidence required")
    live_versions={}
    for member in row["remaining"]:
        current=conn.execute("""SELECT version,enabled FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s
            AND recovery_epoch=%s FOR SHARE""",(tenant,member["nodeId"],epoch)).fetchone()
        require(current is not None and current[1] is True, "survivor channel inactive")
        live_versions[member["nodeId"]]=current[0]
    verify_recovery_binding([row],{slot:member for slot,member in original_members.items()
                            if slot not in doc["previouslyRemoved"]},live_versions,previous=chain[-1] if chain else None)
    work=snapshot(conn,tenant,node)
    require(digest(canonical(work))==doc["workDigest"], "approved work changed")
    if single:
        if rehearsal:
            return row
        from node_authority import authorize_operation
        from node_transition_approval import TRUST
        authorize_operation(conn, doc, raw, None, TRUST, "node-withdrawal", None)
    conn.execute("""INSERT INTO sv_transition.membership_withdrawals
        (authorization_id,tenant,epoch,original_commit,generation,removed_node,removed_slot,approval,signatures,
         confirmed_at,receipt,work_snapshot,evidence_records) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (doc["authorization"],tenant,epoch,original_commit_sha256,row["generation"],node,row["removedSlot"],raw,
         Jsonb(signatures if signatures is not None else {}),now,Jsonb(row),Jsonb(work),Jsonb({k:v.hex() for k,v in records.items()})))
    if "overlapTermination" in doc:
        stop = doc["overlapTermination"]
        closed = conn.execute("""SELECT attempt_id::text,grant_sha FROM sv_transition.overlap_withdrawal_closures
            WHERE withdrawal_id=%s""",(doc["authorization"],)).fetchone()
        require(closed == (stop["attemptId"],stop["grantSha256"]), "withdrawal did not close the signed attempt")
    close_work(conn,doc,work)
    conn.execute("""UPDATE inv.node_channels SET enabled=false,version=version+1
        WHERE tenant_id=%s AND node_id=%s""",(tenant,node))
    conn.execute("""UPDATE inv.tenant_controls SET version=version+1,updated_at=clock_timestamp()
        WHERE tenant_id=%s AND kill_switch""",(tenant,))
    check_clock(conn, doc)
    return row
