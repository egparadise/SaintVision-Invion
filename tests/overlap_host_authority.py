"""Verify the complete device-local grant against fresh synthetic certificates."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_overlap_authorization as auth
import peer_policy_phase as phase
from lan_pki import ca_pair, fingerprint, issue, pem
from pg_overlap_attempts import envelope, setup_keys
from node_transition_approval import digest


def test_complete_signed_device_observation(monkeypatch):
    tenant,epoch,rotation = (str(uuid4()) for _ in range(3))
    node = "nod_" + "1"*26
    now = datetime.now(timezone.utc)
    ca = ca_pair()
    leaf_key,cp_key = Ed25519PrivateKey.generate(),Ed25519PrivateKey.generate()
    leaf = issue(*ca,leaf_key.public_key(),f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}",
                 address="192.0.2.3")
    cp = issue(*ca,cp_key.public_key(),f"spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{epoch}")
    m = dict(schemaVersion=phase.SCHEMA,tenantId=tenant,recoveryEpoch=epoch,nodeId=node,rotationId=rotation,
             currentChannelVersion=1,targetChannelVersion=2,currentPeerPolicyVersion=6,
             overlapPeerPolicyVersion=7,finalPeerPolicyVersion=8,nextNodeCertificateSHA256=fingerprint(leaf),
             nextControlCertificateSHA256=fingerprint(cp),currentPeerPolicySHA256="b"*64,
             overlapPeerPolicySHA256="c"*64,finalPeerPolicySHA256="d"*64,floorObservationSHA256="e"*64,
             overlapExpiresAt=(now-timedelta(seconds=1)).isoformat(),certificateNotAfter=leaf.not_valid_after_utc.isoformat())
    manifest = phase.canonical(m)
    signed_commit = phase.commit_body(m,manifest)
    assert len(signed_commit) == 14
    def sign(body, key, field):
        return dict(body, **{field:key.sign(phase.canonical(body)+b"\n").hex()})
    commit = phase.canonical(sign(signed_commit,cp_key,"controlSignature"))
    def floor(stamp,nonce,instance="7"*64):
        body = dict(schemaVersion="saintvision-node-peer-policy-floor:3",servingInstanceSHA256=instance,tenantId=tenant,nodeId=node,
                    recoveryEpoch=epoch,nonce=nonce,observedAt=int(stamp.timestamp()),
                    certificateDER_SHA256=fingerprint(leaf),peerPolicyVersion=7,peerPolicySHA256="c"*64,
                    floorSHA256="f"*64,journalIdentitySHA256="1"*64,journalUID=1000,servingPID=1,
                    servingProcessSHA256="2"*64,servingExecutableSHA256="3"*64,plainServingProcess=True)
        return dict(body,nodeSignature=leaf_key.sign(phase.INSTANCE_DOMAIN+phase.floor_canonical(body)).hex())
    installed_at = now-timedelta(seconds=2)
    pre = floor(installed_at-timedelta(seconds=1),"8"*64,instance="9"*64)
    post = floor(installed_at,"4"*64)
    receipt = sign(dict(schemaVersion=phase.SCHEMA,rotationId=rotation,proposalDigest=digest(manifest),
                       targetChannelVersion=2,nodeId=node,installedNodeCertificateSHA256=fingerprint(leaf),
                       installedAt=installed_at.isoformat(),restartObserved=True,prePeerFloor=pre,postPeerFloor=post,
                       **phase.binding(m)),leaf_key,"nodeSignature")
    journal = dict(peerSchemaVersion=4,publicationIntent=True,proposalDigest=digest(manifest),rotationId=rotation,
                   targetChannelVersion=2,peerPhaseBinding=phase.binding(m),phase="restarted",receipt=receipt,
                   prePeerFloor=pre,targetContext={"fixture":"pinned"})
    with TemporaryDirectory(dir="/var/lib") as directory:
        trust = Path(directory)
        monkeypatch.setattr(auth,"TRUST",trust)
        keys = setup_keys(trust)
        scope = tenant,epoch,"a"*64,None
        fields = dict(approvalStateSha256=auth.host_state_sha256(journal,post),approvalFloor=floor(now,"5"*64),hostContextSha256=digest(phase.canonical(journal["targetContext"])),
                      proposalSha256=digest(manifest),commitSha256=digest(commit),certificateSha256=fingerprint(leaf),
                      certificateNotAfter=leaf.not_valid_after_utc.isoformat(),installationSha256=digest(phase.canonical(receipt)),
                      finalPolicySha256=m["finalPeerPolicySHA256"])
        grant = envelope(keys,node,scope,fields=fields)
        args = dict(manifest_raw=manifest,commit_raw=commit,journal=journal,floor=floor(now,"6"*64),
                    node_certificate=pem(leaf),control_certificate=pem(cp))
        assert auth.verify_host(*grant,**args)["nodeId"] == node
        # Resign every binding so that only the missing restart prevents acceptance.
        same = floor(installed_at-timedelta(seconds=1),"8"*64)
        unchanged = sign(dict({k:v for k,v in receipt.items() if k!="nodeSignature"},
                              prePeerFloor=same),leaf_key,"nodeSignature")
        no_restart = dict(journal,prePeerFloor=same,receipt=unchanged)
        bound = dict(fields,installationSha256=digest(phase.canonical(unchanged)),
                     approvalStateSha256=auth.host_state_sha256(no_restart,post))
        with pytest.raises(ValueError,match="invalid original installation receipt"):
            auth.verify_host(*envelope(keys,node,scope,fields=bound),**dict(args,journal=no_restart))
        with pytest.raises(ValueError):
            auth.verify_host(*envelope(keys,"nod_"+"2"*26,scope,fields=fields),**args)
        with pytest.raises(ValueError):
            auth.verify_host(*envelope(keys,node,scope,ttl=-1,fields=fields),**args)
        for field in signed_commit:
            altered = dict(signed_commit)
            del altered[field]
            with pytest.raises((ValueError,InvalidSignature)):
                auth.verify_host(*grant,**dict(args,commit_raw=phase.canonical(sign(altered,cp_key,"controlSignature"))))
