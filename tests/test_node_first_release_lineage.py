"""Check the five-device recovery inventory separately from 3→4→5 batch eligibility."""
import json
from types import SimpleNamespace

import pytest

from node_first_release_lineage import lineage
from node_transition_approval import digest


def sample(count, target, *, successor=False):
    members=["a","b","c","d","e"]
    active=members[:count]
    original=json.dumps({"nodes":[{"nodeId":x} for x in members[:3]]})
    previous=digest(original.encode())
    tip="child" if successor else "root"
    closed=json.dumps({"operation":"root","batchManifest":original}).encode()
    rows=[("scope/epoch",previous,"switched",None,"plan")]
    if successor:
        rows=[("scope/epoch",previous,"superseded",None,"plan"),[("child",)],
              ("scope/epoch",previous,"complete" if count==5 else "switched","root","plan")]
    rows += [[(closed,digest(closed),"stage3","root")],[("node1","d"),("node5","e")]]
    for i in range(3,count):
        before,after=members[:i],members[:i+1]
        doc=json.dumps(dict(before=before,after=after,added=members[i],previousArchive="arch",
                            tenant="scope",epoch="epoch",certificate="cert"))
        h=digest(doc.encode())
        rows += [[(before,after,members[i],h,h,"stage"+str(i+1),
                   json.dumps({"authorization":doc}).encode(),"arch","cert","cert")]]
    scope=dict(tenant="scope",epoch="epoch",operation="root",node=target,batch="stage"+str(count))
    return scope,active,rows


@pytest.fixture(autouse=True)
def isolate_routing(monkeypatch):
    # Handovers in this routing test are placeholders; cryptographic chain
    # verification has its own signed-material tests.
    import node_first_release_lineage as module
    monkeypatch.setattr(module,"membership_chain",lambda conn,raw,grant,candidate:
                        json.loads(json.loads(raw)["authorization"]))


def evaluate(scope,active,rows):
    class Conn:
        def execute(self,query,params):
            assert "FOR SHARE" in query
            item=rows.pop(0)
            return SimpleNamespace(fetchone=lambda:item,fetchall=lambda:item)
    return lineage(Conn(),scope,active,lambda archived:None)


@pytest.mark.parametrize("size,target",[(3,"b"),(4,"d"),(5,"e")])
@pytest.mark.parametrize("succession",[True,False])
def test_complete_original_backup_at_every_first_finalization(size,target,succession):
    s,m,r=sample(size,target,successor=succession)
    assert evaluate(s,m,r)[1] == ["a","b","c","d","e"]
    assert not r


@pytest.mark.parametrize("size,target",[(3,"e"),(4,"a"),(5,"d")])
def test_prior_or_future_member_cannot_get_first_permit(size,target):
    with pytest.raises(ValueError):
        evaluate(*sample(size,target))


def test_wrong_reserved_slot_refused():
    s,m,r=sample(4,"d")
    r[2]=[("node1","e"),("node5","d")]
    with pytest.raises(ValueError):
        evaluate(s,m,r)


def test_unrelated_first_batch_refused():
    s,m,r=sample(3,"a")
    s["batch"]="different"
    with pytest.raises(ValueError):
        evaluate(s,m,r)
