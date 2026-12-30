"""The recovery caller authenticates every member of the originally committed fleet."""
import hashlib
import json
from pathlib import Path
import sys

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]

import node_overlap_recovery as recovery
import peer_policy_phase as phase
from lan_pki import ca_pair, fingerprint, issue, pem


def signed(key, body):
    signature = key.sign(phase.canonical(body) + b"\n")
    return phase.canonical(dict(body, controlSignature=signature.hex()))


@pytest.fixture
def fleet():
    key = Ed25519PrivateKey.generate()
    cert = issue(*ca_pair(), key.public_key(), "spiffe://saintvision.ai/tenant/test/control-plane/epoch/one")
    control = pem(cert)
    common = dict(tenantId="test", recoveryEpoch="one", nextControlCertificateSHA256=fingerprint(cert))
    bundles = {}
    receipts = {}
    rows = []
    for index in (2, 1):
        node = "nod_" + str(index).zfill(26)
        proposal = dict(common, schemaVersion=phase.SCHEMA, rotationId="rotation", nodeId=node,
                        currentChannelVersion=1, targetChannelVersion=2, currentPeerPolicyVersion=6,
                        overlapPeerPolicyVersion=7, finalPeerPolicyVersion=8, nextNodeCertificateSHA256="a"*64,
                        currentPeerPolicySHA256="b"*64, overlapPeerPolicySHA256="c"*64,
                        finalPeerPolicySHA256="d"*64, floorObservationSHA256="e"*64)
        raw = phase.canonical(proposal)
        bundles[node] = raw, proposal, {"control-cert.pem":control}
        receipts[node] = signed(key, phase.commit_body(proposal, raw))
        rows.append(dict(nodeId=node, proposalDigest=phase.digest(raw)))
    batch = phase.canonical(dict(common, batchId="rotation", schemaVersion=phase.BATCH_SCHEMA, nodes=rows))
    return batch, bundles, receipts, control, key


def test_original_commit_matches_withdrawal_wire_format(fleet):
    batch, bundles, receipts, control, _ = fleet
    sha = lambda data: hashlib.sha256(data).hexdigest()
    wire = dict(purpose="saintvision/committed-fleet/v1", tenant="test", epoch="one", batchSha256=sha(batch),
                commits=[dict(nodeId=n, receiptSha256=sha(receipts[n])) for n in sorted(receipts)])
    encoded = json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert recovery.committed_fleet(batch, bundles, receipts, control) == (sha(encoded), dict.fromkeys(bundles, 2))


def test_original_commit_requires_all_signed_fields_and_members(fleet):
    batch, bundles, receipts, control, key = fleet
    node = min(bundles)
    raw, proposal, _ = bundles[node]
    body = phase.commit_body(proposal, raw)
    assert len(body) == 14
    for field in body:
        missing = {k:v for k,v in body.items() if k != field}
        for bad in (missing, dict(body, **{field:None})):
            with pytest.raises(ValueError, match="device commitment differs"):
                recovery.committed_fleet(batch, bundles, dict(receipts, **{node:signed(key, bad)}), control)
    with pytest.raises(InvalidSignature):
        forged = signed(Ed25519PrivateKey.generate(), body)
        recovery.committed_fleet(batch, bundles, dict(receipts, **{node:forged}), control)
    with pytest.raises(ValueError, match="incomplete original committed fleet"):
        recovery.committed_fleet(batch, bundles, {node:receipts[node]}, control)
