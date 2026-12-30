"""Verify and journal the one authorized bridge to the next ordinary batch."""
from pathlib import Path
from datetime import datetime, timezone
import json
from cryptography import x509
from node_transition_approval import TRUST, digest, read_approval, require, secure, unique
from node_membership_approval import verify, advance
from node_transition_closure import DOMAIN
from node_membership_claim import claim_finalized_addition


def authority(args, state):
    raw = secure(args.authorization).read_bytes()
    sig = secure(args.authorization_signature).read_bytes()
    for name in ("operator.pub", "operator.spki-sha256"):
        secure(TRUST / name)
    if args.bridge_kind == "closure":
        grant = read_approval(raw,sig,trust=TRUST)
        ident = grant["operation"]
    else:
        require(args.bridge_kind == "membership", "unexpected batch bridge purpose")
        grant = verify(raw,sig,TRUST)
        ident = grant["id"]
    require((grant["tenant"],grant["epoch"]) == (state["tenantId"],state["epoch"]), "bridge scope differs")
    return grant, ident, raw, sig


def bind_current(pilot, conn, args, state, journal):
    grant, ident, raw, sig = authority(args,state)
    path = args.state
    scope = grant["tenant"] + "/" + grant["epoch"]
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(scope,)).fetchone()[0],
            "another operation owns the batch bridge")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(grant["tenant"],))
    if args.bridge_kind == "membership":
        phase = claim_finalized_addition(pilot,conn,path,raw,sig,TRUST,resume=True)
        require(phase == "enrolled", "initial enrollment must finish before handover")
        members = grant["after"]
    else:
        closed = conn.execute(
            "SELECT c.archive,c.digest FROM sv_transition.transition_closures c JOIN sv_transition.operations o "
            "USING(operation) WHERE c.operation=%s AND o.scope=%s AND o.phase='switched' AND o.digest=%s "
            "AND c.archive IS NOT NULL FOR SHARE",(ident,scope,digest(raw))).fetchone()
        require(closed and digest(bytes(closed[0])) == closed[1], "signed transition closure missing")
        body = json.loads(bytes(closed[0]),object_pairs_hook=unique)
        signature = bytes.fromhex(body.pop("controlSignature"))
        x509.load_pem_x509_certificate(pilot.worker_rotation._regular(path/"control-cert.pem")).public_key().verify(
            signature, DOMAIN+pilot._canonical_json(body))
        require(body["operation"]==ident and body["approval"]==digest(raw)
                and body["journalRaw"].encode()==pilot.worker_rotation._regular(pilot._batch_journal_path(path))
                and journal["phase"]=="switched", "signed closure does not own the current journal")
        batch_raw,batch,bundles = pilot._batch_material(Path(journal["bundlePath"]))
        require(body["batchManifest"].encode()==batch_raw and digest(batch_raw)==grant["batch"],
                "closed transition batch differs")
        pilot._current_finalized_batch(path,state,batch,bundles,conn)
        members = sorted(row["id"] for row in grant["nodes"].values())
    require(sorted(n["nodeId"] for n in pilot.active_configured_nodes(state)) == members,
            "the complete published cohort is required for handover")
    return grant,ident,raw


def predecessor(pilot, args, path, state, journal, candidate=None):
    require(journal, "authorized bridge requires its prior journal")
    with pilot.psycopg.connect(state["adminDSN"]) as conn:
        grant,ident,raw = bind_current(pilot,conn,args,state,journal)
        if candidate is not None:
            _,old,old_bundles = pilot._batch_material(Path(journal["bundlePath"]))
            pilot._validate_bridge_candidate(path,state,old,old_bundles,candidate,grant,args.bridge_kind,conn)
            return digest(candidate[0])


def prepare_receipt(pilot, args, path, state, journal, output):
    material = pilot._batch_material(output)
    with pilot.psycopg.connect(state["adminDSN"]) as conn:
        grant,ident,raw = bind_current(pilot,conn,args,state,journal)
        _,old,old_bundles = pilot._batch_material(Path(journal["bundlePath"]))
        pilot._validate_bridge_candidate(path,state,old,old_bundles,material,grant,args.bridge_kind,conn)
        prior = digest(pilot.worker_rotation._regular(pilot._batch_journal_path(path)))
        checksum = digest(material[0])
        row = conn.execute("SELECT grant_digest,prior_digest,candidate_digest,phase FROM sv_transition.successor_batches "
                           "WHERE kind=%s AND authority_id=%s FOR UPDATE",(args.bridge_kind,ident)).fetchone()
        if row:
            require(args.resume and row==(digest(raw),prior,checksum,"prepared"),"batch bridge already claimed")
        else:
            node_evidence = None
            if args.bridge_kind == "membership":
                node = pilot.node_by_id(state,grant["added"])
                channel = pilot._channel_row(conn,state,node,lock=True)
                proof = pilot.peer_phase.strict(pilot.worker_rotation._regular(
                    args.peer_floor_observations/(grant["added"]+".json")))
                pilot._plain_cp_floor(path,state,node,channel,proof,args.peer_floor_nonce,datetime.now(timezone.utc))
                node_evidence = pilot._canonical_json({"authorization":raw.decode(),
                    "operatorSignature":secure(args.authorization_signature).read_bytes().hex(),"floor":proof})
            conn.execute("INSERT INTO sv_transition.successor_batches VALUES(%s,%s,%s,%s,%s,'prepared',%s)",
                         (args.bridge_kind,ident,digest(raw),prior,checksum,node_evidence))


def finish(pilot,args,path,state,output):
    grant,ident,raw,_ = authority(args,state)
    batch_raw,batch,_ = pilot._batch_material(output)
    journal = pilot._load_batch_journal(path)
    pilot._assert_batch_journal(journal,manifest_raw=batch_raw,manifest=batch,bundle=output)
    require(journal["phase"]=="prepared", "successor journal must be durably prepared")
    with pilot.psycopg.connect(state["adminDSN"]) as conn:
        row=conn.execute("SELECT grant_digest,candidate_digest,phase,node_evidence FROM sv_transition.successor_batches "
                         "WHERE kind=%s AND authority_id=%s FOR UPDATE",(args.bridge_kind,ident)).fetchone()
        require(row and row[:2]==(digest(raw),digest(batch_raw)), "no matching verified batch claim")
        if row[2]=="accepted":
            require(args.resume,"batch bridge already consumed")
            return
        require(row[2]=="prepared","invalid bridge phase")
        if args.bridge_kind=="membership":
            active = conn.execute("SELECT o.operation FROM sv_transition.operations o JOIN sv_transition.reservations r "
                                  "USING(operation,scope) WHERE o.scope=%s AND o.phase='switched' AND r.node_id=%s "
                                  "AND r.leaf_digest=%s FOR UPDATE OF o,r",
                                  (grant["tenant"]+"/"+grant["epoch"],grant["added"],grant["certificate"])).fetchone()
            require(active and row[3], "signed enrollment closure evidence missing")
            conn.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,1,%s)",
                         (active[0],grant["added"],grant["certificate"],digest(bytes(row[3]))))
            advance(conn,grant,"enrolled","handed-over")
        conn.execute("UPDATE sv_transition.successor_batches SET phase='accepted' WHERE kind=%s AND authority_id=%s",
                     (args.bridge_kind,ident))
