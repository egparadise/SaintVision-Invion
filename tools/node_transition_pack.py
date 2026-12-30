"""Assemble a public batch and unsigned approval draft on a private operator host.

Input draft uses the detached approval fields. Each input node contains the
measured before/version/floor and approved after pin/nextPolicy. ca.pem,
control-cert.pem and <nodeId>.pem contain the offline ceremony output. No
private signing keys are needed. Output is a new directory.
"""
import argparse
from datetime import datetime,timezone,timedelta
import json
from pathlib import Path
import tempfile
import os
from uuid import uuid4

from cryptography import x509
import lan_pilot as pilot
from node_transition_approval import digest,require


def pack(state_dir,material,draft,out):
    state=pilot.load(state_dir)
    doc=json.loads(draft.read_bytes())
    nodes={n["nodeId"]:n for n in pilot.active_configured_nodes(state)}
    if "succession" in doc:
        for item in doc["enrollments"].values():
            nodes.pop(item["id"],None)
    require({r["id"] for r in doc["nodes"].values()}==set(nodes) and len(nodes)==3,"rotation set differs")
    require(not out.exists() and not out.is_symlink(),"output already exists")
    require((state["tenantId"],state["epoch"])==(doc["tenant"],doc["epoch"]),"scope differs")
    chain=(material/"ca.pem").read_bytes()
    control=(material/"control-cert.pem").read_bytes()
    require(digest(chain)==doc["newChain"] and digest((state_dir/"ca.pem").read_bytes()) in ({doc["oldChain"],doc["newChain"]} if "succession" in doc else {doc["oldChain"]}),
            "authority input differs")
    require(pilot.fingerprint(x509.load_pem_x509_certificate(control))==doc["newControl"],"control pin differs")
    leaves={nid:(material/(nid+".pem")).read_bytes() for nid in nodes}
    expiry=min(x509.load_pem_x509_certificate(pem).not_valid_after_utc for pem in [control,*leaves.values()])
    now=datetime.now(timezone.utc)
    # Leave room for installation, receipts and global commit.
    overlap=min(now+timedelta(hours=4),expiry-timedelta(minutes=5))
    require(overlap>now+timedelta(minutes=10),"insufficient issuance window")
    rotation=uuid4().hex
    common=dict(tenantId=doc["tenant"],recoveryEpoch=doc["epoch"],createdAt=pilot._utc_z(now),
                overlapExpiresAt=pilot._utc_z(overlap),certificateNotAfter=pilot._utc_z(expiry),
                currentControlCertificateSHA256=doc["oldControl"],nextControlCertificateSHA256=doc["newControl"],
                caBundleSHA256=doc["newChain"])
    batch=dict(common,schemaVersion=pilot.BATCH_ROTATION_SCHEMA,batchId=rotation,nodes=[])
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        working=Path(scratch)/"batch"
        for row in sorted(doc["nodes"].values(),key=lambda r:r["id"]):
            nid=row["id"]
            require(pilot.fingerprint(x509.load_pem_x509_certificate(leaves[nid]))==row["after"],"node pin differs")
            policy=dict(version=row["nextPolicy"],tenantId=doc["tenant"],nodeId=nid,recoveryEpoch=doc["epoch"],
                        clientFingerprints=[doc["newControl"]])
            files={"ca.pem":chain,"control-cert.pem":control,"node-cert.pem":leaves[nid],
                   "peer-policy-final.json":pilot._canonical_json(dict(policy,expiresAt=common["certificateNotAfter"])),
                   "peer-policy-overlap.json":pilot._canonical_json(dict(policy,expiresAt=common["overlapExpiresAt"]))}
            row["policy"]=digest(files["peer-policy-final.json"])
            proposal=dict(common,schemaVersion=pilot.ROTATION_SCHEMA,rotationId=rotation,nodeId=nid,nodeIP=nodes[nid]["nodeIP"],
                          currentChannelVersion=row["version"],targetChannelVersion=row["nextVersion"],
                          currentNodeCertificateSHA256=row["before"],nextNodeCertificateSHA256=row["after"],
                          files={name:digest(data) for name,data in files.items()})
            raw=pilot._canonical_json(proposal)
            relative="nodes/"+nid
            folder=working/relative
            folder.mkdir(parents=True)
            for name,data in files.items(): pilot.atomic_write(folder/name,data)
            pilot.atomic_write(folder/"rotation.json",raw)
            batch["nodes"].append(dict(nodeId=nid,bundlePath=relative,proposalDigest=digest(raw),
                                       currentChannelVersion=row["version"],targetChannelVersion=row["nextVersion"],
                                       nextNodeCertificateSHA256=row["after"]))
        raw=pilot._canonical_json(batch)
        pilot.atomic_write(working/"batch.json",raw)
        doc["batch"]=digest(raw)
        pilot.atomic_write(working/"unsigned-approval.json",pilot._canonical_json(doc))
        pilot._batch_material(working)
        os.rename(working,out)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("state","public_material","private_draft","new_output"):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    pack(args.state,args.public_material,args.private_draft,args.new_output)
