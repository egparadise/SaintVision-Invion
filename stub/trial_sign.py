"""Throwaway signatures, so that the real step program can check what the stand-ins answer."""
from hashlib import sha256
import json
from pathlib import Path
import time

from cryptography.hazmat.primitives.serialization import load_pem_private_key

canonical = lambda v: json.dumps(v, sort_keys=True, separators=(",", ":")).encode()
key = lambda path: load_pem_private_key(Path(path).read_bytes(), None)
digest = lambda raw: sha256(raw).hexdigest()


def permit(bundle, count, signer):
    body = dict(kind="install", issued=time.time(), count=count, remaining=count, proposal=digest((bundle / "rotation.json").read_bytes()), closure=False)
    return canonical(dict(body=body, signature=signer.sign(b"saintvision/fleet-install-check/v1\0" + canonical(body)).hex()))


def commit(bundle, signer):
    from peer_policy_phase import commit_body
    raw = (bundle / "rotation.json").read_bytes()
    body = commit_body(json.loads(raw), raw)
    return canonical(dict(body, controlSignature=signer.sign(canonical(body) + b"\n").hex()))


def receipt(bundle, signer):
    import peer_policy_phase as phase
    raw = (bundle / "rotation.json").read_bytes()
    m = json.loads(raw)
    floor = dict(schemaVersion="saintvision-node-peer-policy-floor:3", servingExecutableSHA256="5" * 64)
    body = dict(schemaVersion=phase.SCHEMA, rotationId=m["rotationId"], proposalDigest=digest(raw), targetChannelVersion=m["targetChannelVersion"],
                nodeId=m["nodeId"], installedNodeCertificateSHA256=m["nextNodeCertificateSHA256"], installedAt=int(time.time()), restartObserved=True,
                prePeerFloor=dict(floor, servingInstanceSHA256="6" * 64), postPeerFloor=dict(floor, servingInstanceSHA256="7" * 64), **phase.binding(m))
    return canonical(dict(body, nodeSignature=signer.sign(canonical(body) + b"\n").hex()))


def attest(bundle, signer):
    raw = (bundle / "rotation.json").read_bytes()
    body = dict(nodeId=json.loads(raw)["nodeId"], proposal=digest(raw), finalized=True)
    return canonical(dict(body, nodeSignature=signer.sign(canonical(body)).hex()))
