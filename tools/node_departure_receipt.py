"""Read committed device-withdrawal approvals inside the caller's PostgreSQL transaction."""
import json
from datetime import datetime, timezone
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique
from node_withdrawal_membership import members
from node_requester_identity import verify_request

PURPOSE = "saintvision/device-permanent-failure/v2"
INTERRUPTED_PURPOSE = "saintvision/device-permanent-failure/v3"
STOPPED_INTERVALS = {"after-policy-replacement-without-floor", "after-container-stop-without-floor"}
FIELDS = {"purpose", "authorization", "tenant", "epoch", "requester", "clockAnchor", "expires", "receipt",
          "certificate", "channelVersion", "workDigest", "onsiteEvidence", "firstProbe",
          "secondProbe", "lastHeartbeat", "isolatedAt", "original", "previouslyRemoved"}
RECEIPT_FIELDS = {"tenant", "epoch", "generation", "originalCommitSha256", "previousReceiptSha256",
                  "removedNodeId", "removedSlot", "remaining"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def stamp(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(instant.tzinfo == timezone.utc, "UTC timestamp required")
    return instant


def verify_custodians(root, purpose, raw, requester, signatures):
    """Check the registered requester and both named independent offline approvers."""
    require(isinstance(signatures, dict) and set(signatures) == {"requester", "approvals"}
            and isinstance(signatures["approvals"], dict) and len(signatures["approvals"]) == 2,
            "requester and two independent approvals required")
    requester_pin = verify_request(root, purpose, raw, requester, signatures["requester"])
    seen = {requester_pin}
    for person, encoded in signatures["approvals"].items():
        require(str(UUID(person)) == person and person != requester, "independent approver required")
        folder = root / "withdrawal-approvers" / person
        key = serialization.load_pem_public_key(secure(folder/"approver.pub").read_bytes())
        require(isinstance(key, Ed25519PublicKey), "unexpected approval key")
        pin = digest(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))
        require(pin not in seen and secure(folder/"approver.spki-sha256").read_text("ascii").strip() == pin,
                "distinct pinned approvers required")
        # An independently installed custody statement binds this key to an offline holder.
        require(secure(folder/"custody").read_text("ascii").strip() == "offline-independent",
                "offline approval key custody required")
        key.verify(bytes.fromhex(encoded), purpose.encode() + b"\0" + raw)
        seen.add(pin)


MODE_FIELDS = {"approvalMode", "approvalModeVersion"}


def single_document(raw):
    require(0 < len(raw) <= 32768, "invalid approval size")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(doc, dict), "approval object required")
    if MODE_FIELDS.isdisjoint(doc):
        return False
    require(doc.get("approvalMode") == "single-operator"
            and type(doc.get("approvalModeVersion")) is int and doc["approvalModeVersion"] > 0,
            "invalid single approval mode or version")
    return True


def draft_mode(conn, tenant):
    from node_authority import lock_mode
    mode, version = lock_mode(conn, tenant)
    if mode == "independent-two":
        return {}
    return dict(approvalMode=mode, approvalModeVersion=version)


def recorded_use(conn, doc, raw, signatures, purpose):
    from node_authority import verify_document_use
    require(conn is not None and signatures == {}, "single approval requires its ledger and no signatures")
    verify_document_use(conn, doc, raw, purpose)


def recorded_receipt(conn, raw, signatures, confirmed):
    if not single_document(raw):
        return receipt_for(raw, signatures, confirmed)
    doc, value = unsigned_receipt(raw, confirmed, single=True)
    recorded_use(conn, doc, raw, signatures, "node-withdrawal")
    return doc, value


def receipt_for(raw, signatures, confirmed, *, trust=None):
    require(len(raw) <= 32768 and isinstance(signatures, dict)
            and set(signatures) == {"requester", "approvals"} and isinstance(signatures["approvals"], dict)
            and len(signatures["approvals"]) == 2,
            "withdrawal requires two detached approvals")
    doc, value = unsigned_receipt(raw, confirmed)
    verify_custodians(TRUST if trust is None else trust, doc["purpose"], raw, doc["requester"], signatures)
    return doc, value


def unsigned_receipt(raw, confirmed, *, single=False):
    """Check every property of the document except its signatures. This alone authorizes nothing."""
    require(len(raw) <= 32768, "oversized withdrawal document")
    doc = json.loads(raw, object_pairs_hook=unique)
    purpose = doc["purpose"]
    # A withdrawal from a later batch also signs its connection to the previous withdrawal.
    # A device which left through a regular departure also signs the reference to its closed record.
    fields = FIELDS | {"lineage", "departure"} & set(doc)
    if single:
        require(single_document(raw), "single withdrawal required")
        fields |= MODE_FIELDS
    require("lineage" not in doc or isinstance(doc["lineage"], str) and HEX.fullmatch(doc["lineage"]),
            "invalid withdrawal lineage digest")
    if purpose == INTERRUPTED_PURPOSE:
        require(set(doc) == fields | {"overlapTermination"} and "departure" not in doc,
                "interrupted withdrawal fields differ")
        stop = doc["overlapTermination"]
        require(isinstance(stop, dict) and set(stop) == {"attemptId", "grantSha256", "stoppedInterval"}
                and str(UUID(stop["attemptId"])) == stop["attemptId"]
                and HEX.fullmatch(stop["grantSha256"]) and stop["stoppedInterval"] in STOPPED_INTERVALS,
                "interrupted attempt evidence required")
    else:
        require(set(doc) == fields and purpose == PURPOSE, "withdrawal approval fields differ")
    for k in ("authorization", "requester", "tenant", "epoch"):
        require(str(UUID(doc[k])) == doc[k], "noncanonical approval identity")
    require(UUID(doc["authorization"]).version == 4, "fresh authorization required")
    r = doc["receipt"]
    require(set(r) == RECEIPT_FIELDS and r["tenant"] == doc["tenant"] and r["epoch"] == doc["epoch"],
            "withdrawal scope differs")
    require(type(r["generation"]) is int and r["generation"] >= 1 and HEX.fullmatch(r["originalCommitSha256"]),
            "invalid withdrawal generation")
    require(all(isinstance(doc[k], str) and HEX.fullmatch(doc[k]) for k in
                ("certificate","workDigest","onsiteEvidence","firstProbe","secondProbe")), "evidence digest required")
    require(doc["firstProbe"] != doc["secondProbe"] and stamp(doc["lastHeartbeat"]) <= stamp(doc["isolatedAt"])
            and stamp(doc["isolatedAt"]) <= confirmed < stamp(doc["expires"]),
            "stale approval or heartbeat after isolation")
    require(type(doc["channelVersion"]) is int and doc["channelVersion"] > 0, "channel version required")
    fleet = members(doc["original"])
    removed = doc["previouslyRemoved"]
    require(isinstance(removed, dict) and removed.items() <= fleet.items()
            and r["removedSlot"] not in removed and fleet.get(r["removedSlot"]) == r["removedNodeId"],
            "withdrawal target differs")
    left = {slot:node for slot,node in fleet.items() if slot not in removed and slot != r["removedSlot"]}
    require(len(left) >= 2 and len(r["remaining"]) == len(left), "at least two enrolled survivors required")
    for row,slot in zip(r["remaining"], sorted(left)):
        require(set(row) == {"nodeId","slot","channelVersion"} and row["slot"] == slot and row["nodeId"] == left[slot]
                and type(row["channelVersion"]) is int and row["channelVersion"] > 0, "invalid survivor")
    require(raw == canonical(doc), "canonical withdrawal bytes required")
    anchor = doc["clockAnchor"]
    require(isinstance(anchor, dict) and set(anchor) == {"bootId", "bootNs", "utc"}
            and str(UUID(anchor["bootId"])) == anchor["bootId"]
            and type(anchor["bootNs"]) is int and anchor["bootNs"] >= 0
            and stamp(anchor["utc"]) <= confirmed, "invalid withdrawal clock anchor")
    result = dict(r, approvalSha256=digest(raw))
    return doc, dict(result, receiptSha256=digest(canonical(result)))


def read_chain(conn, *, tenant, epoch, original_commit_sha256):
    """Return every verified withdrawal of the epoch when the latest one belongs to this batch."""
    require(HEX.fullmatch(original_commit_sha256), "active withdrawal transaction required")
    chain = read_withdrawals(conn, tenant=tenant, epoch=epoch)
    require_origin(chain, original_commit_sha256)
    return chain


def require_origin(chain, original_commit_sha256):
    require(not chain or chain[-1]["originalCommitSha256"] == original_commit_sha256,
            "withdrawal exists for a different committed fleet in this epoch")


def read_withdrawn_devices(conn, *, tenant, epoch):
    """Return the verified withdrawal facts by device, for a caller which excludes them from a roster."""
    facts = []
    chain = read_withdrawals(conn, tenant=tenant, epoch=epoch, facts=facts)
    return {row["removedNodeId"]: dict(receipt=row, **fact) for row, fact in zip(chain, facts, strict=True)}


def read_withdrawals(conn, *, tenant, epoch, facts=None):
    """Verify all withdrawals of the epoch, including the lineage between their batches."""
    require(not conn.autocommit, "active withdrawal transaction required")
    # Bumping the tenant control version on every withdrawal makes an old
    # REPEATABLE READ snapshot fail serialization, even for an initially empty chain.
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (str(tenant)+"/"+str(epoch),)).fetchone()==(True,), "membership writer busy")
    require(conn.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE NOWAIT",
                         (tenant,)).fetchone() is not None,"tenant control unavailable")
    rows = conn.execute("""
        SELECT approval,signatures,confirmed_at,receipt,work_snapshot,original_commit,evidence_records,authorization_id::text,removed_node,removed_slot,generation
        FROM sv_transition.membership_withdrawals WHERE tenant=%s AND epoch=%s
        ORDER BY generation,original_commit
        """, (tenant,epoch)).fetchall()
    return verify_withdrawal_rows(rows, tenant, epoch, conn, facts)


def referenced_departures(conn, tenant, epoch, documents):
    """Read the regular departures which these (document, evidence) pairs name."""
    from node_withdrawal_lineage import parse, references, regular_departures
    named = []
    for doc, evidence in documents:
        if "departure" in doc:
            named.append(doc["departure"])
        if "lineage" in evidence:
            require(digest(evidence["lineage"]) == doc.get("lineage"),
                    "withdrawal from a later batch requires its complete lineage")
            named.extend(references(parse(evidence["lineage"])))
    if not named:
        return {}
    require(conn is not None, "departure verification requires its ledger")
    return regular_departures(conn, dict(tenantId=str(tenant), epoch=str(epoch)), named)


def verify_withdrawal_rows(rows, tenant, epoch, conn=None, facts=None):
    """Verify every signed record from an ordered, transaction-locked membership read."""
    from node_device_withdrawal import observations
    from node_withdrawal_lineage import verify_origin
    chain, grants = [], {}
    documents = [(json.loads(bytes(row[0]), object_pairs_hook=unique),
                  {key: bytes.fromhex(value) for key, value in row[6].items()}) for row in rows]
    departures = referenced_departures(conn, tenant, epoch, documents)
    removed = {}
    original = None
    for (raw, sigs, confirmed, stored, work, origin, _, grant, node, slot, generation), (_, records) in zip(
            rows, documents, strict=True):
        require(confirmed is not None, "pending withdrawal in this scope")
        doc, value = recorded_receipt(conn, bytes(raw), sigs, confirmed)
        observations(doc, records, confirmed)
        if chain and chain[-1]["originalCommitSha256"] != origin:
            require(all(row["originalCommitSha256"] != origin for row in chain), "withdrawal returned to an older batch")
            original, removed = None, {}
        verify_origin(conn, doc, value, records, chain, grants, departures)
        if original is not None and "departure" in doc:
            # It left this batch's roster before an earlier withdrawal was signed.
            original = {slot: node, **original}
        require(doc["authorization"]==grant and value["removedNodeId"]==node and value["removedSlot"]==slot
                and value["generation"]==generation, "withdrawal ledger scope differs")
        require(value == stored and canonical(value) == canonical(stored) and value["tenant"] == str(tenant)
                and value["epoch"] == str(epoch) and value["originalCommitSha256"] == origin
                and doc["workDigest"] == digest(canonical(work)), "withdrawal receipt or audit differs")
        require(value["generation"] == len(chain)+1 and doc["previouslyRemoved"] == removed
                and value["previousReceiptSha256"] == (chain[-1]["receiptSha256"] if chain else None)
                and (original is None or original == doc["original"]), "withdrawal chain discontinuity")
        original = doc["original"]
        removed[value["removedSlot"]] = value["removedNodeId"]
        grants[value["receiptSha256"]] = grant
        if facts is not None:
            facts.append(dict(purpose=doc["purpose"], certificate=doc["certificate"], confirmedAt=confirmed,
                              revokedVersion=doc["channelVersion"], withdrawnVersion=doc["channelVersion"]+1,
                              departure=doc.get("departure"), authorization=grant))
        chain.append(value)
    return chain
