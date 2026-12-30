"""Two-person authorization for one preserved, independently identified unlinked registration."""
from datetime import datetime, timezone
import json
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, TRUST, digest, secure, require, unique

PURPOSE = "saintvision/node-preserved-registration/v1"
FIELDS = {"purpose", "authorization", "tenant", "epoch", "node", "status", "channelAbsent", "rowDigest",
          "reason", "identityEvidence", "requester", "expires"}


def verify(raw, signatures, trust, tenant, epoch, *, now=None):
    require(len(raw) <= 8192 and len(signatures) == 2, "exactly two detached approvals required")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict and set(doc) == FIELDS and doc["purpose"] == PURPOSE, "exclusion purpose differs")
    require((doc["tenant"],doc["epoch"]) == (tenant, epoch) and NODE.fullmatch(doc["node"]),
            "exact preserved device scope required")
    for field in ("authorization","tenant","epoch","requester"):
        require(str(UUID(doc[field])) == doc[field], "invalid exclusion identifier")
    require(UUID(doc["authorization"]).version == 4 and doc["status"] == "offline"
            and doc["channelAbsent"] is True, "only a named offline unlinked registration is eligible")
    require(all(HEX.fullmatch(doc[k]) for k in ("rowDigest","identityEvidence"))
            and isinstance(doc["reason"],str) and 1 <= len(doc["reason"].strip()) <= 500,
            "identity evidence and exclusion reason required")
    deadline = datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
    require(deadline.tzinfo == timezone.utc and deadline > (now or datetime.now(timezone.utc)), "exclusion expired")
    # The protected directory binds each independently verified person's identity to a pinned SPKI.
    seen = set()
    for person, signature in signatures.items():
        require(str(UUID(person)) == person and person != doc["requester"], "independent approver required")
        folder = trust / "preserved-registration-approvers" / person
        key = serialization.load_pem_public_key(secure(folder/"approver.pub").read_bytes())
        require(isinstance(key,Ed25519PublicKey), "unexpected exclusion key")
        pin = digest(key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
        require(pin not in seen and secure(folder/"approver.spki-sha256").read_text("ascii").strip() == pin,
                "distinct pinned approver keys required")
        key.verify(signature, PURPOSE.encode() + b"\0" + raw)
        seen.add(pin)
    return doc


def effective_members(registered, exclusions):
    """Remove only exact verified, preserved records. Callers still compare the full remaining list."""
    require(len(registered) == len(set(registered)) and len(exclusions) == len(set(exclusions))
            and set(exclusions).issubset(registered), "preserved registration inventory differs")
    return sorted(set(registered).difference(exclusions))


def measure(conn, tenant, epoch, node, *, lock=True):
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    row = conn.execute(
        "SELECT to_jsonb(n)::text,n.status,n.recovery_epoch::text,"
        " n.heartbeat_at < clock_timestamp()-interval '60 seconds' "
        "FROM inv.nodes n WHERE tenant_id=%s AND node_id=%s" + (" FOR UPDATE" if lock else ""), (tenant,node)).fetchone()
    require(row and row[1:] == ("offline",epoch,True), "registration scope, status or heartbeat changed")
    # Holding the node row prevents new child foreign-key references. Locks on the
    # unkeyed and historical inventories also serialize independent reservation writers.
    for table in ("node_channels","node_channel_audit","resources","tool_claims","execution_deliveries",
                  "project_nodes","node_resource_snapshots"):
        require(not conn.execute(f"SELECT 1 FROM inv.{table} WHERE tenant_id=%s AND node_id=%s LIMIT 1",
                                 (tenant,node)).fetchone(), "preserved registration acquired an association")
    require(not conn.execute("SELECT 1 FROM sv_transition.reservations WHERE scope=%s AND node_id=%s LIMIT 1",
                             (tenant+"/"+epoch,node)).fetchone(), "preserved registration has a reservation")
    return digest(row[0].encode())


def check_inventory(conn, tenant, epoch, *, lock=True, trust=TRUST):
    rows = conn.execute(
        "SELECT node_id,row_digest,authorization_id::text,grant_digest,approval,signatures,recorded_at "
        "FROM sv_transition.preserved_registrations WHERE tenant=%s AND epoch=%s ORDER BY node_id",
        (tenant, epoch)).fetchall()
    verified = []
    for node, row_digest, grant_id, grant_digest, raw, signatures, admitted_at in rows:
        require(digest(raw) == grant_digest, "preservation ledger grant digest differs")
        votes = {person: bytes.fromhex(signature) for person, signature in signatures.items()}
        grant = verify(raw, votes, trust, tenant, epoch, now=admitted_at)
        require((grant["node"], grant["rowDigest"], grant["authorization"]) == (node, row_digest, grant_id),
                "preservation ledger scope differs from signed approval")
        require(measure(conn, tenant, epoch, node, lock=lock) == row_digest, "preserved registration changed")
        verified.append(node)
    return verified


def preserve(conn, raw, signatures, trust, tenant, epoch, identity_evidence):
    require(not conn.autocommit, "preservation requires an explicit transaction")
    doc = verify(raw,signatures,trust,tenant,epoch)
    require(0 < len(identity_evidence) <= 65536 and digest(identity_evidence) == doc["identityEvidence"],
            "verified source evidence is missing or different")
    origin = json.loads(identity_evidence, object_pairs_hook=unique)
    require(origin.get("node") == doc["node"] and origin.get("tenant") == tenant and origin.get("epoch") == epoch
            and origin.get("resolution") == "confirmed" and isinstance(origin.get("sourceDigest"),str)
            and HEX.fullmatch(origin["sourceDigest"]), "origin of the preserved registration is unconfirmed")
    # Take relation locks in the same order before both measurements, including
    # tables whose writers do not acquire a foreign-key lock on inv.nodes.
    conn.execute("LOCK TABLE inv.nodes, inv.node_channels, inv.node_channel_audit, inv.resources, "
                 "inv.tool_claims, inv.execution_deliveries, inv.project_nodes, inv.node_resource_snapshots, "
                 "sv_transition.reservations, sv_transition.preserved_registrations IN SHARE ROW EXCLUSIVE MODE")
    protected = conn.execute(
        "SELECT n.nspname||'.'||c.relname FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
        "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE t.tgname='preserve_unlinked_row' "
        "AND t.tgfoid='sv_transition.preserve_unlinked()'::regprocedure AND t.tgenabled IN ('O','A')").fetchall()
    required = {"inv."+t for t in ("nodes","node_channels","node_channel_audit","resources","tool_claims",
                "execution_deliveries","project_nodes","node_resource_snapshots")} | {"sv_transition.reservations"}
    require(required == {r[0] for r in protected}, "persistent exclusion guards not installed")
    args = tenant,epoch,doc["node"]
    require(measure(conn,*args) == doc["rowDigest"], "signed registration row differs")
    conn.execute("INSERT INTO sv_transition.preserved_registrations "
                 "(authorization_id,tenant,epoch,node_id,row_digest,grant_digest,approval,signatures) "
                 "VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                 (doc["authorization"],*args,doc["rowDigest"],digest(raw),raw,
                  json.dumps({person:sig.hex() for person,sig in signatures.items()})))
    require(measure(conn,*args) == doc["rowDigest"], "registration changed before confirmation")
    verify(raw,signatures,trust,tenant,epoch)


def main():
    import argparse
    from pathlib import Path
    import psycopg
    from node_transition_approval import TRUST
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--signatures", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--identity-evidence", required=True, type=Path)
    args = parser.parse_args()
    state = json.loads(secure(args.state/"private-state.json").read_bytes(), object_pairs_hook=unique)
    raw = secure(args.approval).read_bytes()
    signatures = json.loads(secure(args.signatures).read_bytes(), object_pairs_hook=unique)
    with psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        preserve(conn,raw,{k:bytes.fromhex(v) for k,v in signatures.items()},TRUST,state["tenantId"],state["epoch"],
                 secure(args.identity_evidence).read_bytes())
    print("Named registration preserved.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Registration preservation failed ({type(error).__name__}).") from None
