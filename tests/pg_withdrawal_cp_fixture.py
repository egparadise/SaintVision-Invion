"""The recovery caller authenticates every member of the originally committed fleet."""
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_overlap_recovery as recovery
import peer_policy_phase as phase
from lan_pki import ca_pair, fingerprint, issue, pem


def signed(key, body):
    signature = key.sign(phase.canonical(body) + b"\n")
    return phase.canonical(dict(body, controlSignature=signature.hex()))


def signed_fleet(tenant, epoch, fleet):
    key = Ed25519PrivateKey.generate()
    cert = issue(*ca_pair(), key.public_key(), f"spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{epoch}")
    control = pem(cert)
    common = dict(tenantId=tenant, recoveryEpoch=epoch, nextControlCertificateSHA256=fingerprint(cert))
    bundles = {}
    receipts = {}
    rows = []
    rotation = str(uuid4())
    for node in sorted(fleet.values(), reverse=True):
        proposal = dict(common, schemaVersion=phase.SCHEMA, rotationId=rotation, nodeId=node,
                        currentChannelVersion=1, targetChannelVersion=2, currentPeerPolicyVersion=6,
                        overlapPeerPolicyVersion=7, finalPeerPolicyVersion=8, nextNodeCertificateSHA256="a"*64,
                        currentPeerPolicySHA256="b"*64, overlapPeerPolicySHA256="c"*64,
                        finalPeerPolicySHA256="d"*64, floorObservationSHA256="e"*64)
        raw = phase.canonical(proposal)
        bundles[node] = raw, proposal, {"control-cert.pem":control}
        receipts[node] = signed(key, phase.commit_body(proposal, raw))
        rows.append(dict(nodeId=node, proposalDigest=phase.digest(raw)))
    batch = phase.canonical(dict(common, batchId=rotation, schemaVersion=phase.BATCH_SCHEMA, nodes=rows))
    body = phase.commit_body(proposal, raw)
    assert len(body) == 14
    invalid = {**receipts, node:phase.canonical(dict(body, controlSignature="00"*64))}
    with pytest.raises(InvalidSignature):
        recovery.committed_fleet(batch, bundles, invalid, control)
    with pytest.raises(ValueError):
        recovery.committed_fleet(batch, bundles, {n:r for n,r in receipts.items() if n!=node}, control)
    return batch, bundles, receipts, control
