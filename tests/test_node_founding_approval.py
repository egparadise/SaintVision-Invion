"""Authorization tests independent of the offline issuer or a live fleet."""
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.exceptions import InvalidSignature

from pg_fleet_founding import materials, keys, signed, uid, h, member, node
import node_founding_approval as auth


@pytest.fixture
def grant(tmp_path, monkeypatch):
    people = keys(tmp_path,monkeypatch)
    doc = dict(purpose=auth.PURPOSE, approvalMode="independent-two",approvalModeVersion=0,operation=uid(),
               tenant=uid(),epoch=uid(),requester=next(iter(people)),predecessor=None,
               legacy=[dict(id=node(7),node=h("row"),channel=None,audit=h("audit"))],
               serverIP="192.0.2.2",kill=[1,uid()],renewal={},
               expires=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),
               members={f"node{i}":member(i) for i in range(1,6)})
    doc.update({k:h(k) for k in auth.FIELDS-doc.keys()})
    return doc,people


@pytest.mark.parametrize("action",["begin","cancel","succeed"])
@pytest.mark.parametrize("case",["valid","no-request","one","same-person","same-key","requester-key",
                                 "wrong-purpose","changed","expired","solo","duplicate-member","extra"])
def test_exact_authority(tmp_path, monkeypatch, grant, action, case):
    doc, people = grant
    requester, a, b = people
    if action != "begin":
        doc.update(purpose=auth.PURPOSE+"/"+action,
                   predecessor=dict(operation=uid(),digest=h("prior"),phase="prepared",checkpoint=h("live")))
    if case == "expired":
        doc["expires"] = "2001-01-01T00:00:00Z"
    if case == "solo":
        doc["approvalMode"] = "solo"
    if case == "duplicate-member":
        doc["members"]["node1"]["id"] = node(2)
    if case == "extra":
        doc["override"] = True
    if case in ("same-key","requester-key"):
        source = a if case == "same-key" else requester
        people[b] = people[source]
        path = tmp_path/"overlap-approvers"/b
        origin = tmp_path/("overlap-approvers" if source == a else "requesters")/source
        for suffix in (".pub",".spki-sha256"):
            (path/("approver"+suffix)).write_bytes((origin/(("approver" if source == a else "requester")+suffix)).read_bytes())
    materials(doc,tmp_path)
    monkeypatch.setattr(auth,"secure",lambda p:p)
    raw, proof = signed(doc,people)
    proof = auth.parse(proof)
    if case == "no-request":
        del proof["requester"]
    if case == "one":
        del proof["approvals"][a]
    if case == "same-person":
        proof["approvals"][requester] = proof["approvals"].pop(b)
    if case == "changed":
        raw = auth.canonical(dict(doc,operation=uid()))
    if case == "wrong-purpose":
        raw = auth.canonical(dict(doc,purpose=auth.ISSUE))
    seen = []
    monkeypatch.setattr(auth,"check_material",lambda *args:seen.append(True))
    if case == "valid":
        assert auth.read_approval(raw,auth.canonical(proof),tmp_path) == doc
        assert bool(seen) == (action != "cancel")
    else:
        with pytest.raises((ValueError,InvalidSignature)):
            auth.read_approval(raw,auth.canonical(proof),tmp_path)
        assert not seen


def test_unreviewed_or_noncanonical_document_is_rejected():
    for raw in (b'{"x":true,"x":false}', b'{"x": 1}', b'{"x":NaN}', b'[]', b'{}\n'):
        with pytest.raises(ValueError):
            auth.parse(raw)


@pytest.mark.parametrize("field",["tenantId","nodeId","recoveryEpoch","version","bool","expiresAt",
                                 "clientFingerprints","extra","layout","report","wrong-hash"])
def test_signed_but_inconsistent_pre_retirement_material(tmp_path, monkeypatch, grant, field):
    doc, people = grant
    home = materials(doc,tmp_path)
    monkeypatch.setattr(auth,"secure",lambda p:p)
    monkeypatch.setattr(auth,"check_material",lambda *args:pytest.fail("reached issuer stage"))
    member = doc["members"]["node5"]
    path = home/"material/node5/peer-policy.json"
    policy = auth.parse(path.read_bytes())
    if field == "layout":
        member["layout"]["policyDirectory"] = "/other"
    elif field == "report":
        (home/"search.md").write_bytes(b"other")
    elif field == "wrong-hash":
        member["policy"] = h(42)
    else:
        policy["version" if field == "bool" else field] = (
            True if field == "bool" else 2 if field == "version" else "wrong")
        path.write_bytes(auth.canonical(policy))
        member["policy"] = auth.digest(path.read_bytes())
    with pytest.raises(ValueError,match="policy|search"):
        auth.read_approval(*signed(doc,people),tmp_path)
