"""Corrupt one fact at a time in a signed founding archive. No worker receipts."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sys
from pathlib import Path

for folder in ("tools", "deploy/lan"):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / folder))
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_first_release_founding as founding
from node_authority import canonical
from node_transition_approval import digest
from lan_pki import ca_pair, issue, pem
import peer_policy_phase as peer


def fixture(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(founding, "secure", lambda path: path)
    tenant, epoch, op = [str(uuid4()) for _ in range(3)]
    key = tenant + "/" + epoch
    ca = ca_pair()
    material = tmp_path / "founding" / op / "material"
    material.mkdir(parents=True)

    def cert(identity, path, address=None):
        private = Ed25519PrivateKey.generate()
        public = private.public_key()
        value = issue(*ca, public, f"spiffe://saintvision.ai/tenant/{tenant}/{identity}/epoch/{epoch}",
                      address=address)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(pem(value))
        return (private, value.fingerprint(hashes.SHA256()).hex(),
                digest(public.public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)))

    signer, cp, spki = cert("control-plane", material / "control-cert.pem")
    nonce = "e"*64
    observations, members, bundles = {}, {}, {}
    for i in range(1,6):
        slot, node = "node"+str(i), "host"+str(i)
        path = material / slot / "node-cert.pem"
        private, leaf, pin = cert("node/"+node, path, "127.0.0."+str(i))
        members[slot] = dict(id=node, endpoint=node, csr=digest(node.encode()), spki=pin, leaf=leaf,
                             executable="d"*64, layout={"policyDirectory":"/state"}, policy="f"*64)
        floor = dict(schemaVersion="saintvision-node-peer-policy-floor:2", tenantId=tenant, nodeId=node,
                     recoveryEpoch=epoch, nonce=nonce, observedAt=int(datetime.now(timezone.utc).timestamp()),
                     certificateDER_SHA256=leaf, peerPolicyVersion=1, peerPolicySHA256="f"*64,
                     floorSHA256="1"*64, journalIdentitySHA256="2"*64, journalUID=1000, servingPID=1,
                     servingProcessSHA256="3"*64, servingExecutableSHA256="d"*64, plainServingProcess=True)
        floor["nodeSignature"] = private.sign(peer.DOMAIN + peer.floor_canonical(floor)).hex()
        observations[node] = floor
        proposal = dict(tenantId=tenant, nodeId=node, recoveryEpoch=epoch, currentChannelVersion=1,
                        targetChannelVersion=2, currentNodeCertificateSHA256=leaf, currentControlCertificateSHA256=cp,
                        currentPeerPolicyVersion=1, currentPeerPolicySHA256="f"*64,
                        nextNodeCertificateSHA256=leaf, nextControlCertificateSHA256=cp)
        bundles[node] = (None, proposal, {"node-cert.pem":path.read_bytes(),
                                         "control-cert.pem":(material/"control-cert.pem").read_bytes()})
    doc = dict(purpose="saintvision/node-fleet-founding/v1", operation=op, tenant=tenant, epoch=epoch,
               approvalMode="single-operator", approvalModeVersion=3, predecessor=None, members=members,
               controlCertificate=cp, controlSpki=spki, kill=[1,"test"], planDigest="a"*64)
    signatures = {}
    if fault in ("two", "vote"):
        from pg_fleet_founding import keys, signed
        people = keys(tmp_path, monkeypatch)
        doc.update(approvalMode="independent-two", approvalModeVersion=0, requester=next(iter(people)))
        _, proof = signed(doc, people)
        signatures = json.loads(proof)
        if fault == "vote":
            signatures["approvals"].popitem()
    raw = canonical(doc)
    authority = digest(raw)
    kind = "saintvision/closed-fleet-founding/v1"
    body = dict(kind=kind, operation=op, approval=authority, channelVersion=1, observations=observations)
    if fault == "signature":
        observations["host2"]["nodeSignature"] = "0"*128
    archive = canonical(dict(body,controlSignature=signer.sign(kind.encode()+bytes(1)+canonical(body)).hex()))
    pin = digest(archive)
    ids = sorted(bundles)
    scope = dict(tenant=tenant,epoch=epoch,operation=op,batch="b"*64,node="host1",generation=1)
    rows = [(s,*[m[k] for k in ("id","endpoint","csr","spki","leaf","executable","layout")])
            for s,m in sorted(members.items())]
    steps = [(m["id"],m["leaf"],1,pin) for m in members.values()]
    if fault=="missing":
        rows.pop()
    if fault=="late":
        steps.append(("host1","9"*64,2,pin))
    if fault=="channel":
        bundles["host4"][1]["targetChannelVersion"]=3
    if fault=="epoch":
        bundles["host5"][1]["recoveryEpoch"]=str(uuid4())
    if fault=="backup":
        scope["operation"]=str(uuid4())

    def execute(sql,args=None):
        if "pg_try_advisory" in sql:
            return SimpleNamespace(fetchone=lambda:(fault!="busy",))
        if "control_epoch" in sql:
            data=[(epoch,)]
        elif "JOIN sv_transition.fleet_foundings" in sql:
            data=[("complete",doc["planDigest"],digest(canonical(members)),None,authority,"begin",op,
                   doc["approvalMode"],4 if fault=="mode" else doc["approvalModeVersion"],raw,signatures,cp,spki)]
        elif "single_use_proof" in sql:
            data=[(authority,3,"approve","other" if fault=="use" else op,False)]
        elif "predecessor=" in sql:
            data=[]
        elif "founding_members" in sql:
            data=rows
        elif "renewal_layouts" in sql:
            data=[(n,True,authority) for n in ids]
        elif "transition_closures" in sql:
            data=[(nonce,archive,"0"*64 if fault=="archive" else pin)]
        elif "closed_node_steps" in sql:
            data=steps
        elif "node_channels" in sql:
            data=[(args[1],)]
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda:data)
    return SimpleNamespace(execute=execute),scope,ids,bundles,tmp_path


@pytest.mark.parametrize("mode", [None, "two"])
def test_signed_founding(tmp_path,monkeypatch,mode):
    args=fixture(tmp_path,monkeypatch,mode)
    assert founding.founding(*args)[:2]==("a"*64,args[2])


@pytest.mark.parametrize(("fault","reason"),[
    ("vote","two canonical signatures required"), ("missing","founding identities differ"),
    ("late","not the first founding renewal"), ("channel","first rotation does not continue founding"),
    ("epoch","first rotation does not continue founding"), ("mode","stored operation differs"),
    ("archive","founding archive digest differs"), ("signature",None), ("backup","stored operation differs"),
    ("busy","founding writer busy"), ("use","document use differs")])
def test_refuse(tmp_path,monkeypatch,fault,reason):
    from cryptography.exceptions import InvalidSignature
    args = fixture(tmp_path,monkeypatch,fault)
    with pytest.raises(ValueError if reason else InvalidSignature,match=reason):
        founding.founding(*args)


@pytest.mark.parametrize("damage", [None, "parent", "origin", "identity", "child"])
def test_switched_successor(tmp_path, damage):
    tenant, epoch, begin, tip = [str(uuid4()) for _ in range(4)]
    scope = tenant + "/" + epoch
    original = dict(purpose="saintvision/node-fleet-founding/v1", approvalMode="single-operator",
                    approvalModeVersion=1, operation=begin, tenant=tenant, epoch=epoch, kill=[1,"test"],
                    predecessor=None, planDigest="a"*64, controlSpki="c"*64, controlCertificate="d"*64,
                    legacy=[], caDigest="b"*64, signerSpki="e"*64, serverIP="127.0.0.1",
                    searchDigest="1"*64, provenanceDigest="2"*64,
                    members={s:dict(id=s,spki=digest(s.encode()),endpoint=s,layout={}) for s in founding.SLOTS})
    prior = digest(canonical(original))
    successor = dict(original,operation=tip,purpose=original["purpose"]+"/succeed",planDigest="f"*64,
                     controlCertificate="9"*64, predecessor=dict(operation=begin,phase="switched",
                     digest="0"*64 if damage=="parent" else prior,checkpoint="6"*64))
    if damage=="identity":
        successor["members"]=dict(original["members"],node1=dict(original["members"]["node1"],id="other"))
    def execute(sql,args):
        if "JOIN sv_transition.fleet_foundings" in sql:
            new=args[1]==tip
            d=successor if new else original
            raw=canonical(d)
            data=[("complete" if new else "superseded",d["planDigest"],digest(canonical(d["members"])),
                   begin if new else None,digest(raw),"succeed" if new else "begin",
                   tip if damage=="origin" and new else begin,"single-operator",1,raw,{},
                   d["controlCertificate"],d["controlSpki"])]
        elif "single_use_proof" in sql:
            op=args[1].split("/")[-1]
            data=[(prior if op==begin else digest(canonical(successor)),1,"approve",op,False)]
        elif "predecessor=" in sql:
            data=[] if args[0]==tip else [(tip,)]
            if damage=="child" and data:
                data.append((str(uuid4()),))
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchall=lambda:data)
    args=SimpleNamespace(execute=execute),scope,tip,tmp_path
    if damage:
        with pytest.raises(ValueError,match="founding ancestry differs|founding identity changed"):
            founding._history(*args)
    else:
        assert founding._history(*args)==(successor,[tip,digest(canonical(successor)),begin,prior],2,prior)
