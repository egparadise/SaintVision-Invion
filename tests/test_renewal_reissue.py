"""An interrupted renewal can only prove the same running channel again."""
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_fixed_runtime as runtime
from node_renewal_stop import check_reissue, TTL


@pytest.mark.parametrize("action", ["install", "finalize"])
@pytest.mark.parametrize("fault", ["ok", "deadline", "expired", "proposal", "node", "epoch",
                                   "process", "binary", "policy", "certificate"])
def test_reissue_binding(action, fault):
    manifest = dict(tenantId="t", nodeId="n", recoveryEpoch="e",
                    overlapExpiresAt="2030-01-01T00:00:00Z",
                    currentNodeCertificateSHA256="previous", nextNodeCertificateSHA256="next",
                    currentPeerPolicyVersion=1, currentPeerPolicySHA256="current",
                    overlapPeerPolicyVersion=2, overlapPeerPolicySHA256="overlap")
    raw = json.dumps(manifest).encode()
    scope = dict(tenant="t", node="n", epoch="e", publication=action,
                 proposal=hashlib.sha256(raw).hexdigest())
    prior = dict(process_sha256="instance", executable_sha256="binary")
    install = action == "install"
    floor = dict(servingInstanceSHA256="instance", servingExecutableSHA256="binary",
                 peerPolicyVersion=1 if install else 2,
                 peerPolicySHA256="current" if install else "overlap",
                 certificateDER_SHA256="previous" if install else "next")
    deadline = 1893456000
    now = deadline - TTL - 1
    if fault == "ok":
        return check_reissue(scope, prior, floor, raw, now)
    if fault == "deadline":
        now += 1
    elif fault == "expired":
        now = deadline + 1
    elif fault in scope:
        scope[fault] = "different"
    else:
        floor[dict(process="servingInstanceSHA256", binary="servingExecutableSHA256",
                   policy="peerPolicySHA256", certificate="certificateDER_SHA256")[fault]] = "different"
    with pytest.raises(ValueError):
        check_reissue(scope, prior, floor, raw, now)


@pytest.mark.parametrize("state,cert,policy,result", [
    ("installing", b"old", b"current", "live"),
    ("installing", b"new", b"current", "prior"),
    ("installing", b"new", b"overlap", "prior"),
    ("installing", b"old", b"overlap", "reject"),
    ("installed", b"new", b"current", "reject"),
    ("installed", b"new", b"overlap", "prior"),
    ("finalizing", b"new", b"overlap", "live"),
    ("finalizing", b"new", b"final", "prior"),
    ("finalizing", b"old", b"final", "reject"),
    ("installing", b"other", b"current", "reject"),
])
def test_publication_prefix(monkeypatch, state, cert, policy, result):
    proof = dict(servingInstanceSHA256="instance", nonce="n", observedAt=1, nodeSignature="sig")
    record = dict(rotationId="rotation", phase=state, publicationIntent=True, proposalDigest="d",
                  peerSchemaVersion=4, restartRequired=True, peerPhaseBinding={}, targetContext={},
                  prePeerFloor=proof, receipt=dict(postPeerFloor=proof))
    files = {"previous-node-cert.pem": b"old", "node-cert.pem": b"new",
             "previous-peer-policy.json": b"current", "peer-policy-overlap.json": b"overlap",
             "peer-policy-final.json": b"final"}
    monkeypatch.setitem(sys.modules, "fixed_worker_plain_rotation", SimpleNamespace(_record=lambda _: record))
    monkeypatch.setitem(sys.modules, "peer_policy_phase", SimpleNamespace(
        binding=lambda _: {}, verify_floor=lambda *a, **k: None, match_floor=lambda *a: None))
    monkeypatch.setattr(runtime, "inspect_target", lambda _: ({}, None))
    monkeypatch.setattr(runtime, "context", lambda _: {})
    monkeypatch.setattr(runtime, "stable_context", lambda value: value)
    monkeypatch.setattr(runtime, "read", lambda _, name: cert if name == "node-cert.pem" else policy)
    finalize = state == "finalizing"
    monkeypatch.setattr(runtime, "journal_floor", lambda _: b"overlap" if finalize else b"current")
    monkeypatch.setattr(runtime, "expected_floor", lambda value: value)

    def observe():
        return runtime.prior_observation(None, "finalize" if finalize else "install",
                                         dict(rotationId="rotation"), files, "d")
    if result == "reject":
        with pytest.raises(ValueError):
            observe()
    elif result == "live":
        assert observe() is None
    else:
        assert observe()[0] == (b"new" if finalize else b"old")
        monkeypatch.setattr(runtime, "journal_floor", lambda _: b"restarted")
        with pytest.raises(ValueError):
            observe()
        record["publicationIntent"] = False
        with pytest.raises(ValueError, match="interrupted publication"):
            observe()
