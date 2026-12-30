"""Bind a complete public rotation bundle to the independent operator approval."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import ExtendedKeyUsageOID

from node_transition_approval import digest, require, unique

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/"contracts/proposed/fleet5-node-ca-r3"))
sys.path.insert(0,str(BASE/"deploy/lan"))
from ceremony import validate_ca
from worker_leaf_rotation import _leaf
from lan_pki import fingerprint


def spki(key):
    return digest(key.public_bytes(serialization.Encoding.DER,
                                   serialization.PublicFormat.SubjectPublicKeyInfo))


def check_material(doc, batch_raw, batch, bundles, old_pem, signer, operator_pin, login_ca):
    now = datetime.now(timezone.utc)
    require((digest(batch_raw),batch["tenantId"],batch["recoveryEpoch"],digest(old_pem),
             batch["caBundleSHA256"],batch["currentControlCertificateSHA256"],
             batch["nextControlCertificateSHA256"]) ==
            (doc["batch"],doc["tenant"],doc["epoch"],doc["oldChain"],doc["newChain"],
             doc["oldControl"],doc["newControl"]), "batch differs from approved transition")
    require({r["id"] for r in doc["nodes"].values()} == set(bundles), "batch node set")
    start=datetime.fromisoformat(batch["createdAt"].replace("Z","+00:00"))
    end=datetime.fromisoformat(batch["overlapExpiresAt"].replace("Z","+00:00"))
    require(start<=now and timedelta(0)<end-start<=timedelta(hours=4),"batch overlap window")
    issuer=installed_issuer(doc,next(iter(bundles.values()))[2]["ca.pem"],old_pem,signer,operator_pin,login_ca,now)
    prefix = "spiffe://saintvision.ai/tenant/" + doc["tenant"] + "/"
    suffix = "/epoch/" + doc["epoch"]
    for row in doc["nodes"].values():
        node_id = row["id"]
        _, proposal, files = bundles[node_id]
        require((proposal["currentNodeCertificateSHA256"],proposal["nextNodeCertificateSHA256"],
                 proposal["currentChannelVersion"],proposal["targetChannelVersion"]) ==
                (row["before"],row["after"],row["version"],row["nextVersion"]), "node binding mismatch")
        require(digest(files["ca.pem"]) == doc["newChain"], "new CA differs")
        node = _leaf(files["node-cert.pem"],intermediate=issuer,uri=prefix+"node/"+node_id+suffix,
                     usage=ExtendedKeyUsageOID.SERVER_AUTH,address=proposal["nodeIP"],now=now)
        cp = _leaf(files["control-cert.pem"],intermediate=issuer,uri=prefix+"control-plane"+suffix,
                   usage=ExtendedKeyUsageOID.CLIENT_AUTH,now=now)
        require(fingerprint(node)==row["after"] and fingerprint(cp)==doc["newControl"], "new leaf pin differs")
        for cert in (cp,node):
            require(cert.not_valid_after_utc-cert.not_valid_before_utc <= timedelta(hours=72)
                    and cert.not_valid_after_utc <= issuer.not_valid_after_utc, "leaf validity")
        require(digest(files["peer-policy-final.json"])==row["policy"],"policy digest differs")
        for filename, expiry_field in (("peer-policy-overlap.json","overlapExpiresAt"),
                                       ("peer-policy-final.json","certificateNotAfter")):
            policy = json.loads(files[filename],object_pairs_hook=unique)
            require(policy == dict(version=row["nextPolicy"],tenantId=doc["tenant"],nodeId=node_id,
                                   recoveryEpoch=doc["epoch"],expiresAt=proposal[expiry_field],
                                   clientFingerprints=[doc["newControl"]]),"policy scope or version differs")
            deadline = datetime.fromisoformat(policy["expiresAt"].replace("Z","+00:00"))
            require(now < deadline <= min(cp.not_valid_after_utc,node.not_valid_after_utc),"policy lifetime")
    return issuer


def installed_issuer(doc,pem,old_pem,signer,operator_pin,login_ca,now):
    old_chain = x509.load_pem_x509_certificates(old_pem)
    require(any(c.not_valid_after_utc <= now for c in old_chain), "old authority still valid")
    old_keys = {spki(c.public_key()) for c in old_chain}
    require(digest(pem) == doc["newChain"], "installed authority differs")
    chain = x509.load_pem_x509_certificates(pem)
    issuer, root = chain
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    validate_ca(root,1,now)
    validate_ca(issuer,0,now)
    require(root.not_valid_before_utc <= issuer.not_valid_before_utc
            and issuer.not_valid_after_utc <= root.not_valid_after_utc, "issuer validity")
    new_keys = {spki(c.public_key()) for c in chain}
    login_keys = {spki(c.public_key()) for c in x509.load_pem_x509_certificates(login_ca)}
    policy_key = spki(Ed25519PublicKey.from_public_bytes(signer))
    require(policy_key == doc["policySigner"] and len(new_keys)==2 and not new_keys & old_keys
            and login_keys.isdisjoint(new_keys | old_keys)
            and policy_key not in new_keys | old_keys | login_keys
            and operator_pin not in old_keys | new_keys | login_keys | {policy_key},
            "trust roles overlap")
    return issuer
