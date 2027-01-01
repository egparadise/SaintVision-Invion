"""Read the fixed five-device recovery cohort and its currently authorized batch."""
from datetime import datetime, timedelta
import json

from node_membership_approval import SUCCESSION, verify
from node_transition_approval import TRUST, digest, read_approval, require, secure, unique
from node_transition_ledger import admission_contract


def admitted_tip(conn, root, scope):
    first = conn.execute("SELECT authority,batch,generation,archive,inventory,contract,expires "
                         "FROM sv_transition.first_records WHERE operation=%s AND scope=%s FOR SHARE",
                         (root, scope)).fetchone()
    require(first is not None, "original backup admission missing")
    original, batch, generation, archive, inventory, contract, expiry = first
    rows = conn.execute("SELECT predecessor::text,operation::text,authority,expires,signed_approval,signature,accepted_at "
                        "FROM sv_transition.admission_successions WHERE root=%s FOR SHARE", (root,)).fetchall()
    remaining = {row[0]: row[1:] for row in rows}
    require(bool(rows) and len(remaining) == len(rows), "ambiguous first-record succession")
    current, authority = root, original
    history = []
    while current in remaining:
        child, next_authority, next_expiry, raw, signature, accepted = remaining.pop(current)
        require(expiry <= accepted < next_expiry and digest(bytes(raw)) == next_authority,
                "first-record succession time or digest differs")
        approval = read_approval(bytes(raw), bytes(signature), trust=TRUST, now=accepted)
        bound = approval["succession"]
        checkpoint = bound["checkpoint"]
        require(approval["operation"] == child and approval["tenant"] + "/" + approval["epoch"] == scope
                and admission_contract(approval) == contract and approval["batch"] == batch
                and datetime.fromisoformat(approval["expires"]) == next_expiry
                and (bound["operation"],bound["approval"]) == (current,authority)
                and (checkpoint["phase"],checkpoint["root"],checkpoint["original"],checkpoint["batch"],
                     checkpoint["generation"],checkpoint["archive"],checkpoint["inventory"],checkpoint["contract"])
                == ("admitted",root,original,batch,generation,archive,inventory,contract),
                "first-record succession scope differs")
        current, authority, expiry = child, next_authority, next_expiry
        history.append(authority)
    require(not remaining and current != root, "disconnected first-record succession")
    return current, authority, batch, history


def membership_chain(conn, evidence, final_digest, candidate):
    doc=json.loads(bytes(evidence),object_pairs_hook=unique)
    raw=doc["authorization"].encode()
    # This is a historical signature on an already accepted receipt. The
    # current release and its signed backup/layout enforce their own expiry.
    end=datetime.fromisoformat(json.loads(raw)["expires"].replace("Z","+00:00"))
    approved=verify(raw,bytes.fromhex(doc["operatorSignature"]),TRUST,now=end-timedelta(microseconds=1))
    rows=conn.execute("SELECT predecessor,successor,signed_grant,signature,phase,recorded_at "
                      "FROM sv_transition.membership_succession WHERE grant_id=%s FOR SHARE",
                      (approved["id"],)).fetchall()
    current=final_digest
    visited=set()
    signed_evidence=digest(raw)
    anchors={current}
    fields=("id","tenant","epoch","generation","previousArchive","before","after","added","certificate")
    by_successor={row[1]:row for row in rows}
    while current in by_successor:
        require(current not in visited,"membership succession cycle")
        visited.add(current)
        prior,_,signed,signature,phase,at=by_successor[current]
        require(digest(bytes(signed))==current,"membership successor digest differs")
        grant=verify(bytes(signed),bytes(signature),TRUST,now=at)
        require(grant["purpose"]==SUCCESSION and grant["predecessor"]==prior and grant["phase"]==phase
                and all(grant[k]==approved[k] for k in fields),"membership successor scope differs")
        if grant["candidate"] is not None:
            require(grant["candidate"]==candidate and grant["receipt"]==digest(bytes(evidence)),
                    "membership successor receipt differs")
        current=prior
        anchors.add(current)
    require(len(visited)==len(rows) and signed_evidence in anchors and
            (signed_evidence!=current or approved["purpose"]!=SUCCESSION),
            "broken membership succession history")
    return approved


def lineage(conn, scope, members, verify_closure, bundles=None):
    # Legacy deployments predate the immutable founding tables. Never infer
    # legacy status from a failed query or a broken founding document.
    if bundles is not None and conn.execute(
            "SELECT to_regclass('sv_transition.fleet_foundings') IS NOT NULL").fetchone()[0] and conn.execute(
            "SELECT 1 FROM sv_transition.fleet_foundings WHERE operation=%s OR scope=%s",
            (scope["operation"], scope["tenant"] + "/" + scope["epoch"])).fetchone():
        from node_first_release_founding import founding
        return founding(conn, scope, members, bundles, TRUST)
    key = scope["tenant"] + "/" + scope["epoch"]
    operation = scope["operation"]
    seen = set()
    previous = None
    admissions = []
    while True:
        require(operation not in seen, "invalid transition lineage cycle")
        seen.add(operation)
        row = conn.execute("SELECT scope,batch,phase,predecessor::text,plan_digest FROM sv_transition.operations "
                           "WHERE operation=%s FOR SHARE",(operation,)).fetchone()
        if row is None and operation == scope["operation"]:
            operation, authority, batch, admissions = admitted_tip(conn, operation, key)
            tip = conn.execute("SELECT digest,batch FROM sv_transition.operations WHERE operation=%s AND scope=%s "
                               "AND predecessor IS NULL FOR SHARE", (operation,key)).fetchone()
            require(tip == (authority,batch), "first-record succession has no matching operation")
            continue
        require(row and row[0] == key, "transition scope differs")
        if previous is None:
            require(row[3] is None, "original backup operation required")
            previous, plan = row[1],row[4]
        require((row[1],row[4]) == (previous,plan), "successor changed immutable transition plan")
        if row[2] == "switched" or (row[2] == "complete" and len(members)==5):
            break
        require(row[2] == "superseded", "transition has not switched")
        child = conn.execute("SELECT operation::text FROM sv_transition.operations WHERE predecessor=%s FOR SHARE",
                             (operation,)).fetchall()
        require(len(child) == 1, "missing transition successor")
        operation = child[0][0]
    closure = conn.execute("SELECT c.archive,c.digest,b.candidate_digest,c.operation::text FROM sv_transition.transition_closures c "
                           "JOIN sv_transition.successor_batches b ON b.authority_id=c.operation "
                           "WHERE c.operation=ANY(%s::uuid[]) AND b.kind='closure' AND b.phase='accepted' FOR SHARE OF c,b",
                           (sorted(seen),)).fetchall()
    require(len(closure)==1,"unique accepted closure within verified ancestry required")
    closure=closure[0]
    require(closure and closure[0] and digest(bytes(closure[0])) == closure[1], "accepted closure missing")
    import json
    from node_transition_approval import unique
    archived = json.loads(bytes(closure[0]),object_pairs_hook=unique)
    require(archived["operation"] == closure[3] and closure[3] in seen and digest(archived["batchManifest"].encode()) == previous,
            "transition closure does not own original batch")
    verify_closure(archived)
    active = sorted(n["nodeId"] for n in json.loads(archived["batchManifest"],object_pairs_hook=unique)["nodes"])
    slots = dict(conn.execute("SELECT slot,node_id FROM sv_transition.reservations WHERE operation=%s "
                              "AND scope=%s ORDER BY slot FOR SHARE",(operation,key)).fetchall())
    require(len(set(active)) == len(active) == 3 and set(slots) == {"node1","node5"},
            "incomplete original five-device plan")
    full = sorted(active + list(slots.values()))
    require(len(set(full)) == 5, "overlapping transition slots")
    history = [*admissions,operation,closure[1],closure[2]]
    candidate = closure[2]
    target = scope["node"] in active
    for generation in range(1,len(members)-2):
        slot = ("node1","node5")[generation-1]
        added = slots[slot]
        rows = conn.execute(
            "SELECT m.before_nodes,m.after_nodes,m.added_node,m.grant_digest,b.grant_digest,b.candidate_digest,"
            "b.node_evidence,m.previous_archive,m.leaf_digest,r.leaf_digest "
            "FROM sv_transition.membership_additions m JOIN sv_transition.successor_batches b "
            "ON b.authority_id=m.grant_id JOIN sv_transition.reservations r ON r.operation=%s AND r.slot=%s "
            "WHERE m.tenant=%s AND m.epoch=%s AND m.generation=%s AND m.phase='handed-over' "
            "AND b.kind='membership' AND b.phase='accepted' FOR SHARE OF m,b,r",
            (operation,slot,scope["tenant"],scope["epoch"],generation)).fetchall()
        require(len(rows)==1, "unique approved membership handover missing")
        before,after,node,grant,bound,candidate,evidence,archive,leaf,reserved = rows[0]
        require(before==active and after==sorted(active+[added]) and node==added and grant==bound
                and leaf==reserved and evidence, "membership or reserved certificate differs")
        approved=membership_chain(conn,evidence,grant,candidate)
        require((approved["before"],approved["after"],approved["added"],approved["previousArchive"],
                 approved["tenant"],approved["epoch"],approved["certificate"]) ==
                (before,after,node,archive,scope["tenant"],scope["epoch"],leaf), "handover evidence differs")
        active=after
        target=scope["node"]==added
        history.extend([grant,archive,candidate])
    require(active==members and candidate==scope["batch"] and target,
            "current committed batch does not own this device's first finalization")
    return previous,full,history
