"""Evidence for a forward recovery of an unfinalized fixed node after its overlap."""
from datetime import datetime, timezone
import json

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import peer_policy_phase as phase
from node_transition_approval import HEX, NODE, digest, require


COMMIT_PURPOSE = "saintvision/committed-fleet/v1"
PURPOSE = "saintvision/node-expired-overlap-final-publication/v1"
SLOTS = {"node1", "node2", "node3", "node4", "node5"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def committed_fleet(batch_raw, bundles, receipts, control_pem):
    """Use the original batch file and every CP-signed per-node commit, including departed nodes."""
    batch = phase.strict(batch_raw)
    expected = {row["nodeId"]: row["proposalDigest"] for row in batch["nodes"]}
    require(batch["schemaVersion"] == phase.BATCH_SCHEMA and len(expected) == len(batch["nodes"])
            and 2 <= len(expected) <= 5 and set(receipts) == set(bundles) == set(expected),
            "incomplete original committed fleet")
    cert = x509.load_pem_x509_certificate(control_pem)
    pub = cert.public_key()
    require(isinstance(pub, Ed25519PublicKey) and cert.fingerprint(hashes.SHA256()).hex()
            == batch["nextControlCertificateSHA256"], "original control certificate differs")
    versions, commits = {}, []
    for node, checksum in sorted(expected.items()):
        raw, proposal, files = bundles[node]
        require(NODE.fullmatch(node) and digest(raw) == checksum and phase.canonical(phase.strict(raw)) == phase.canonical(proposal)
                and (proposal["schemaVersion"], proposal["nodeId"], proposal["rotationId"], proposal["tenantId"],
                     proposal["recoveryEpoch"], proposal["nextControlCertificateSHA256"])
                == (phase.SCHEMA,node,batch["batchId"],batch["tenantId"],batch["recoveryEpoch"],
                    batch["nextControlCertificateSHA256"])
                and files["control-cert.pem"] == control_pem, "proposal differs from original commitment")
        phase.versions(proposal)
        body = phase.commit_body(proposal,raw)
        receipt = phase.strict(receipts[node])
        require(phase.signed_shape(receipt,body,"controlSignature"), "original device commitment differs")
        pub.verify(bytes.fromhex(receipt["controlSignature"]), phase.canonical(body) + b"\n")
        versions[node] = body["channelVersion"]
        commits.append({"nodeId":node,"receiptSha256":digest(receipts[node])})
    authority = dict(purpose=COMMIT_PURPOSE,tenant=batch["tenantId"],epoch=batch["recoveryEpoch"],
                     batchSha256=digest(batch_raw),commits=commits)
    return digest(canonical(authority)), versions


def remaining_fleet(conn, tenant, epoch, original_commit, versions, *, recovery_login=False):
    """Read the authoritative chain in the caller's transaction; accept no external member list."""
    from node_departure_receipt import read_withdrawals, require_origin, verify_withdrawal_rows
    require(not conn.autocommit and 2 <= len(versions) <= 5
            and all(NODE.fullmatch(node) and phase.version(version) for node, version in versions.items()),
            "original committed membership is invalid")
    facts = []
    if recovery_login:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(tenant),))
        conn.execute("SELECT sv_transition.overlap_lock_fleet(%s,%s)", (tenant,epoch))
        rows = conn.execute("""SELECT approval,signatures,confirmed_at,receipt,work_snapshot,
                    original_commit,evidence_records,authorization_id::text,removed_node,removed_slot,generation
                FROM sv_transition.membership_withdrawals WHERE tenant=%s AND epoch=%s
                ORDER BY generation,original_commit""",(tenant,epoch)).fetchall()
        chain = verify_withdrawal_rows(rows,tenant,epoch,conn,facts)
    else:
        chain = read_withdrawals(conn, tenant=tenant, epoch=epoch, facts=facts)
    require_origin(chain, original_commit)
    departed = {row["removedNodeId"] for row, fact in zip(chain, facts, strict=True) if fact["departure"]}
    remaining = dict(versions)
    # Earlier batches were connected by the verified lineage. Only this batch's devices are removed here.
    earlier = [record for record in chain if record["originalCommitSha256"] != original_commit]
    tip, slots = earlier[-1]["receiptSha256"] if earlier else None, {}
    require(not {record["removedNodeId"] for record in earlier} & set(versions), "retired device returned")
    for generation, record in enumerate(chain[len(earlier):], start=len(earlier)+1):
        unsigned = {key:value for key,value in record.items() if key != "receiptSha256"}
        require(set(unsigned) == {"tenant","epoch","originalCommitSha256","approvalSha256","previousReceiptSha256",
                                  "generation","removedSlot","removedNodeId","remaining"}
                and record["receiptSha256"] == digest(canonical(unsigned))
                and (record["tenant"],record["epoch"],record["originalCommitSha256"],
                     record["previousReceiptSha256"],record["generation"]) == (tenant,epoch,original_commit,tip,generation)
                and type(record["generation"]) is int and HEX.fullmatch(record["approvalSha256"]),
                "withdrawal receipt lineage differs")
        node, slot = record["removedNodeId"],record["removedSlot"]
        require(slot in SLOTS and (node in departed or node in remaining and (not slots or slots.get(slot) == node)),
                "withdrawal does not remove an original survivor")
        remaining.pop(node, None)
        rows = record["remaining"]
        require(len(rows) == len(remaining) >= 2 and all(
            set(row) == {"slot","nodeId","channelVersion"} and row["slot"] in SLOTS
            and row["slot"] != slot and type(row["channelVersion"]) is int
            and remaining.get(row["nodeId"]) == row["channelVersion"]
            and (not slots or slots.get(row["slot"]) == row["nodeId"]) for row in rows),
            "withdrawal changed a survivor or its channel version")
        names = [row["slot"] for row in rows]
        require(names == sorted(set(names)) and {row["nodeId"] for row in rows} == set(remaining),
                "duplicate or substituted surviving slot")
        slots = {row["slot"]:row["nodeId"] for row in rows}
        tip = record["receiptSha256"]
    require(len(remaining) >= 2, "fewer than two committed survivors")
    return remaining, tip


def recovery_window(manifest, leaf_pem):
    overlap = datetime.fromisoformat(manifest["overlapExpiresAt"])
    end = datetime.fromisoformat(manifest["certificateNotAfter"])
    leaf = x509.load_pem_x509_certificate(leaf_pem)
    now = datetime.now(timezone.utc)
    require(leaf.fingerprint(hashes.SHA256()).hex() == manifest["nextNodeCertificateSHA256"]
            and leaf.not_valid_before_utc <= now < end == leaf.not_valid_after_utc
            and overlap.tzinfo == timezone.utc and overlap <= now, "outside post-overlap recovery window")
    return end
