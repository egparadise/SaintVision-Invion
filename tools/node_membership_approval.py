"""Read an independently signed, single-device membership addition."""
from datetime import datetime, timezone
import json
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, digest, require, unique


PURPOSE = "saintvision/node-membership-addition/v1"
DOMAIN = PURPOSE.encode("ascii") + b"\0"
SUCCESSION = "saintvision/node-membership-addition-succession/v1"
FIELDS = {"purpose", "id", "tenant", "epoch", "expires", "generation",
          "previousArchive", "before", "after", "added", "certificate"}


def verify(raw, signature, trust, *, now=None):
    """The caller supplies the installed trust directory, never a manifest path."""
    require(len(raw) <= 8192, "membership approval is oversized")
    key = serialization.load_pem_public_key((trust/"operator.pub").read_bytes())
    require(isinstance(key, Ed25519PublicKey), "unexpected offline approval key")
    pin = (trust/"operator.spki-sha256").read_text("ascii").strip()
    der = key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    require(HEX.fullmatch(pin) and digest(der) == pin, "installed approval key mismatch")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(doc, dict) and doc.get("purpose") in (PURPOSE, SUCCESSION),
            "membership approval purpose or fields differ")
    successor = doc["purpose"] == SUCCESSION
    try:
        key.verify(signature, doc["purpose"].encode("ascii") + b"\0" + raw)
    except InvalidSignature as exc:
        raise ValueError("membership approval signature differs") from exc
    require(set(doc) == (FIELDS | {"predecessor", "phase", "candidate", "receipt"} if successor else FIELDS),
            "membership approval purpose or fields differ")
    if successor:
        require(HEX.fullmatch(doc["predecessor"]) and doc["phase"] in ("claimed", "enrolled")
                and (doc["candidate"] is None or HEX.fullmatch(doc["candidate"]))
                and (doc["receipt"] is None or HEX.fullmatch(doc["receipt"]))
                and (doc["candidate"] is None) == (doc["receipt"] is None),
                "membership succession checkpoint differs")
    for field in ("id","tenant","epoch"):
        require(str(UUID(doc[field])) == doc[field], "invalid membership approval identifier")
    require(UUID(doc["id"]).version == 4, "membership receipt requires a fresh identifier")
    end = datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
    require(end.tzinfo == timezone.utc and (now or datetime.now(timezone.utc)) < end, "membership approval expired")
    require(type(doc["generation"]) is int and doc["generation"] > 0, "invalid membership generation")
    require(all(HEX.fullmatch(doc[k]) for k in ("previousArchive","certificate")), "invalid membership pin")
    for k in ("before","after"):
        members=doc[k]
        require(isinstance(members,list) and members==sorted(set(members))
                and all(NODE.fullmatch(n) for n in members), "invalid membership set")
    require(len(doc["before"]) in (3,4) and NODE.fullmatch(doc["added"])
            and doc["added"] not in doc["before"]
            and doc["after"]==sorted([*doc["before"],doc["added"]]), "only one additive enrollment is authorized")
    return doc


def bind(doc, *, tenant, epoch, archive, registered, reserved, leaf, generation):
    """Bind a verified grant to independently read state under the writer lock."""
    require((tenant,epoch)==(doc["tenant"],doc["epoch"]), "membership scope differs")
    require(digest(archive)==doc["previousArchive"], "previous finalized archive differs")
    require(sorted(registered)==doc["before"], "registered membership differs")
    require((reserved,leaf)==(doc["added"],doc["certificate"]), "reserved enrollment differs")
    require(generation==doc["generation"], "membership generation differs")

def claim(conn, doc, raw, *, resume):
    """Call within the same transaction as the independently measured preflight."""
    scope=doc["tenant"]+"/"+doc["epoch"]
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(scope,)).fetchone()[0],
            "another membership writer is active")
    args=(doc["tenant"],doc["epoch"])
    row=conn.execute("SELECT grant_digest,phase FROM sv_transition.membership_additions "
                     "WHERE grant_id=%s FOR UPDATE",(doc["id"],)).fetchone()
    if resume:
        require(row and row[0]==digest(raw) and row[1] in ("claimed","enrolled"),"no matching incomplete membership handover")
        return row[1]
    require(doc["purpose"] == PURPOSE, "successor requires an incomplete predecessor")
    require(not row,"membership authorization already consumed")
    prior = conn.execute("SELECT generation,phase,attempt,previous_archive FROM sv_transition.membership_additions "
                         "WHERE tenant=%s AND epoch=%s ORDER BY generation DESC,attempt DESC LIMIT 1 FOR UPDATE",
                         args).fetchone()
    retry = prior is not None and prior[1] == "cancelled"
    required_generation = (prior[0] if retry else prior[0]+1) if prior else 1
    require((prior is None or prior[1] in ("cancelled","handed-over")) and doc["generation"]==required_generation,
            "membership generation is not the next settled generation")
    if retry:
        require(doc["previousArchive"] != prior[3], "renew the remaining cohort before retrying membership")
    attempt = prior[2]+1 if retry else 1
    conn.execute("INSERT INTO sv_transition.membership_additions "
                 "(grant_id,tenant,epoch,generation,grant_digest,previous_archive,before_nodes,after_nodes,"
                 "added_node,leaf_digest,phase,attempt) VALUES "
                 "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'claimed',%s)",
                 (doc["id"],*args,doc["generation"],digest(raw),doc["previousArchive"],
                  doc["before"],doc["after"],doc["added"],doc["certificate"],attempt))
    return "claimed"


def advance(conn, doc, prior, next_phase):
    require((prior,next_phase) in (("claimed","enrolled"),("enrolled","handed-over")),
            "invalid membership transition")
    from node_preserved_registration import check_inventory

    preserved = check_inventory(conn, doc["tenant"], doc["epoch"])
    require(set(preserved).isdisjoint(doc["after"]), "preserved identity cannot enter the fleet")
    count=conn.execute("UPDATE sv_transition.membership_additions SET phase=%s "
                       "WHERE grant_id=%s AND phase=%s",(next_phase,doc["id"],prior)).rowcount
    require(count==1,"membership phase differs")
