"""Cancel an unstarted membership admission with two independently installed approver keys."""
from datetime import datetime, timezone
import json
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.types.json import Jsonb

from lan_pki import csr_public_key
from node_transition_approval import HEX, NODE, digest, require, secure, unique

PURPOSE = "saintvision/node-unstarted-membership-cancellation/v1"
FIELDS = {"purpose","authorization","requester","operation","slot","grant","grantDigest","tenant",
          "epoch","generation","attempt","archive","node","csr","csrSPKI","leaf","expires"}


def verify(raw, votes, trust):
    require(len(raw) <= 8192 and isinstance(votes,dict) and len(votes)==2,"two cancellation approvals required")
    doc=json.loads(raw,object_pairs_hook=unique)
    require(set(doc)==FIELDS and doc["purpose"]==PURPOSE,"wrong cancellation purpose or fields")
    for field in ("authorization","requester","operation","grant","tenant","epoch"):
        require(str(UUID(doc[field]))==doc[field],"invalid cancellation scope")
    require(UUID(doc["authorization"]).version==4 and doc["slot"] in ("node1","node5")
            and NODE.fullmatch(doc["node"]) and all(type(doc[k]) is int and doc[k]>0 for k in ("attempt","generation"))
            and all(HEX.fullmatch(doc[k]) for k in ("grantDigest","archive","csr","csrSPKI","leaf")),
            "invalid cancellation checkpoint")
    pins=set()
    for person, signature in votes.items():
        require(str(UUID(person))==person and person!=doc["requester"],"independent cancellation approvers required")
        path=trust/"membership-cancellation-approvers"/person
        key=serialization.load_pem_public_key(secure(path/"approver.pub").read_bytes())
        require(isinstance(key,Ed25519PublicKey),"unexpected cancellation approver key")
        pin=digest(key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
        require(pin not in pins and secure(path/"approver.spki-sha256").read_text("ascii").strip()==pin,
                "two distinct pinned cancellation approvers required")
        key.verify(signature,PURPOSE.encode()+b"\0"+raw)
        pins.add(pin)
    expires=datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
    require(expires.tzinfo==timezone.utc and datetime.now(timezone.utc)<expires,"cancellation approval expired")
    return doc


def cancel(conn, raw, votes, csr, trust):
    require(not conn.autocommit,"cancellation requires one transaction")
    doc=verify(raw,votes,trust)
    scope=doc["tenant"]+"/"+doc["epoch"]
    require(digest(csr)==doc["csr"],"reserved CSR differs")
    spki=csr_public_key(csr,doc["node"]).public_bytes(serialization.Encoding.DER,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo)
    require(digest(spki)==doc["csrSPKI"],"reserved CSR public key differs")
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(scope,)).fetchone()[0],
            "another membership writer is active")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(doc["tenant"],))
    from node_authority import require_two
    require_two(conn, doc["tenant"])
    tables=("nodes","node_channels","node_channel_audit","resources","tool_claims","execution_deliveries",
            "project_nodes","node_resource_snapshots")
    conn.execute("LOCK TABLE "+", ".join("inv."+name for name in tables)+
                 ", sv_transition.successor_batches IN SHARE ROW EXCLUSIVE MODE")
    row=conn.execute("SELECT a.tenant::text,a.epoch::text,a.generation,a.attempt,a.grant_digest,a.previous_archive,"
                     "a.added_node,a.leaf_digest,a.phase,r.slot,r.csr_digest FROM sv_transition.membership_additions a "
                     "JOIN sv_transition.reservations r ON r.scope=%s AND r.node_id=a.added_node "
                     "AND r.leaf_digest=a.leaf_digest JOIN sv_transition.operations o USING(operation,scope) "
                     "WHERE a.grant_id=%s AND r.operation=%s AND o.phase='switched' FOR UPDATE OF a,r,o",
                     (scope,doc["grant"],doc["operation"])).fetchone()
    expected=tuple(doc[k] for k in ("tenant","epoch","generation","attempt","grantDigest","archive","node","leaf"))
    require(row==expected+("claimed",doc["slot"],doc["csr"]),"only the exact unstarted claim may be cancelled")
    for table in tables:
        require(conn.execute(f"SELECT FROM inv.{table} WHERE tenant_id=%s AND node_id=%s LIMIT 1",
                                 (doc["tenant"],doc["node"])).fetchone() is None,"registration or work already exists")
    require(conn.execute("SELECT FROM sv_transition.successor_batches WHERE kind='membership' AND authority_id=%s",
                             (doc["grant"],)).fetchone() is None,"membership handover already started")
    require(conn.execute("SELECT FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o "
                             "USING(operation) WHERE o.scope=%s AND s.node_id=%s",(scope,doc["node"])).fetchone() is None,
            "device already has a signed closure")
    verify(raw,votes,trust)
    conn.execute("INSERT INTO sv_transition.membership_cancellations VALUES (%s,%s,%s,%s,%s,%s,%s)",
                 (doc["grant"],doc["authorization"],doc["operation"],doc["slot"],doc["csrSPKI"],raw,
                  Jsonb({person:sig.hex() for person,sig in votes.items()})))
    require(conn.execute("UPDATE sv_transition.membership_additions SET phase='cancelled' WHERE grant_id=%s "
                         "AND phase='claimed'",(doc["grant"],)).rowcount==1,"membership phase changed")


def main():
    import argparse
    from pathlib import Path
    import psycopg
    import lan_pilot
    from node_transition_approval import TRUST

    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("state","approval","votes","csr"):
        parser.add_argument("--"+name,required=True,type=Path)
    args=parser.parse_args()
    raw=secure(args.approval).read_bytes()
    votes={person:bytes.fromhex(value) for person,value in json.loads(
        secure(args.votes).read_bytes(),object_pairs_hook=unique).items()}
    csr=secure(args.csr).read_bytes()
    state_path=secure(args.state)
    with lan_pilot.exclusive_file(state_path/"leaf-rotation.lock"):
        state=lan_pilot.load(state_path)
        grant=verify(raw,votes,TRUST)
        require((state["tenantId"],state["epoch"])==(grant["tenant"],grant["epoch"]),"state scope differs")
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            cancel(conn,raw,votes,csr,TRUST)


if __name__=="__main__":
    main()
