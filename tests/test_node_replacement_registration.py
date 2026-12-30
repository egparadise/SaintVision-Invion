"""Check replacement authorization and the single-slot inventory update without a live operator tree."""
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_departure_receipt as receipt
import node_requester_identity as requester
from node_replacement_registration import approved, PURPOSE, replace_config
from node_transition_approval import digest


def test_replacement_approval_binds_history_coverage_and_all_archives(tmp_path,monkeypatch):
    # Exercise real signature and pin checks using private fixture directories.
    monkeypatch.setattr(receipt,"secure",lambda p:p)
    monkeypatch.setattr(requester,"secure",lambda p:p)
    who,one,two = [str(uuid4()) for _ in range(3)]
    keys = {}
    for person in (who,one,two):
        k=Ed25519PrivateKey.generate()
        keys[person]=k
        name="requester" if person==who else "approver"
        base=tmp_path/("requesters" if person==who else "withdrawal-approvers")/person
        base.mkdir(parents=True)
        encoding=serialization.Encoding
        fmt=serialization.PublicFormat.SubjectPublicKeyInfo
        (base/(name+".pub")).write_bytes(k.public_key().public_bytes(encoding.PEM,fmt))
        (base/(name+".spki-sha256")).write_text(digest(k.public_key().public_bytes(encoding.DER,fmt)))
        (base/"custody").write_text("offline-independent")
    disposition=dict(removedNodeId="nod_"+"X"*26,withdrawalReceiptSha256="1"*64,
                     withdrawalApprovalSha256="2"*64,originalCommitSha256="3"*64,
                     termination=dict(attemptId=str(uuid4()),grantSha256="4"*64,
                                      stoppedInterval="after-container-stop-without-floor"),
                     finalized={"nod_"+c*26:digest(c.encode()) for c in "ABCD"})
    grant=dict(id=str(uuid4()),tenant=str(uuid4()),epoch=str(uuid4()),purpose=PURPOSE,requester=who,
               slot="node2",added="nod_"+"Y"*26,nonce="a"*64,certificate="b"*64,csr="c"*64,
               previousArchive="d"*64,disposition=disposition,uncheckedFingerprints=1,
               expires="2027-01-01T00:00:00+00:00")
    raw=receipt.canonical(grant)
    signatures=dict(requester=keys[who].sign(requester.request_message(PURPOSE,raw)).hex(),
                    approvals={p:keys[p].sign(PURPOSE.encode()+bytes(1)+raw).hex() for p in (one,two)})
    assert approved(raw,signatures,tmp_path)==grant
    for change in (dict(uncheckedFingerprints=0),dict(slot="node3"),dict(previousArchive="e"*64),
                   dict(disposition=dict(disposition,withdrawalReceiptSha256="8"*64)),
                   dict(disposition=dict(disposition,finalized={})), dict(nonce="5"*64)):
        with pytest.raises(InvalidSignature):
            approved(receipt.canonical(dict(grant,**change)),signatures,tmp_path)
    with pytest.raises(ValueError):
        approved(raw,dict(signatures,approvals={one:signatures["approvals"][one]}),tmp_path)
    with pytest.raises(ValueError):
        approved(raw,dict(signatures,approvals={one:signatures["approvals"][one],who:"0"*128}),tmp_path)


@pytest.mark.parametrize("slot",range(5))
def test_replace_one_slot_and_restore_previous_inventory(slot):
    import lan_pilot as pilot
    nodes=[dict(nodeId="nod_"+c*26,nodeIP="10.22.0."+str(i+1),nodePort=18443,provisioned=True)
           for i,c in enumerate("ABCDE")]
    old=nodes[slot]
    old.update(credentialRevoked=True,credentialRevocationReason="cessation-of-operation")
    state=pilot.normalized_state(dict(nodes=nodes,serverIP="10.22.9.1"))
    fresh=dict(nodeId="nod_"+"Z"*26,nodeIP=old["nodeIP"],nodePort=18443,provisioned=True)
    after=replace_config(pilot,state,old["nodeId"],fresh)
    assert after["nodeId"]==after["nodes"][0]["nodeId"]
    assert len(pilot.active_configured_nodes(after))==5
    assert all(before==current for i,(before,current) in enumerate(zip(state["nodes"],after["nodes"])) if i!=slot)
    assert replace_config(pilot,after,fresh["nodeId"],old)==state

@pytest.mark.parametrize("change",["peer","twice","unrelated","wrong-certificate","missing","valid"])
def test_channel_bump_requires_withdrawal_transaction(change):
    from node_transition_closure import verify_retirement_channels
    versions={n:2 for n in "ABCDE"}
    bundles={n:(None,dict(nextNodeCertificateSHA256=n*64)) for n in versions}
    approval=dict(channelVersion=3,certificate="B"*64)
    audit=(3,4,"B"*64) if change!="unrelated" else None
    rows=[(n,"online",True,2+int(change=="peer" and n=="A"),n*64) for n in "ACDE"]
    if change!="missing":
        rows.append(("B","quarantined",False,4+int(change=="twice"),("A" if change=="wrong-certificate" else "B")*64))
    args=("B",approval,audit,rows,versions,bundles)
    if change=="valid":
        verify_retirement_channels(*args)
    else:
        with pytest.raises(ValueError):
            verify_retirement_channels(*args)
