"""The unchanged product: NB-152 gives all five places one node image number. With PC5 in the other store nothing is signed."""
import pytest
from test_node_signed_layout import sample
from test_node_layout_fleet import fixture, ep, fleet


def mixed(sample, monkeypatch, same=False):
    nodes, entries, rows = {}, {}, {}
    for slot in ep.SLOTS:
        q, c = fixture(sample, slot)
        if slot == "node5" and not same:
            c["Image"] = "sha256:" + "5"*64   # the same file in the other image store of Docker
        nodes[slot], entries[slot] = q["node"], c
        rows[slot] = dict(id=q["node"], leaf=q["leaf"], executable=q["executable"], endpoint=q["endpoint"],
                          layout=dict(directory="/config", ca="client-ca.pem", leaf="node-cert.pem",
                                      policyDirectory="/state", policy="peer-policy.json"))
    sent = []
    def send(slot, frame):
        sent.append(frame)
        docs = ep.documents(frame["query"], entries[slot], 998, [[1, 2], [1, 3]])
        return {"verified": ep.digest(ep.canonical(docs))} if "signatures" in frame else docs
    monkeypatch.setattr(fleet, "call", send)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    monkeypatch.setattr(fleet, "unlock", Ed25519PrivateKey.generate)
    monkeypatch.setattr("builtins.input", lambda prompt: "SIGN FIVE")
    doc = dict(tenant=q["tenant"], epoch=q["epoch"], members=rows, purpose="saintvision/node-fleet-founding/v1")
    return (doc, nodes, {s: s for s in ep.SLOTS}), {s: e["Image"] for s, e in entries.items()}, q["expires"], sent


@pytest.mark.parametrize("which", ["node1", "node5"])
def test_one_number_for_a_mixed_five_signs_nothing(sample, monkeypatch, which):
    args, image, expires, sent = mixed(sample, monkeypatch)
    with pytest.raises(ValueError):
        fleet.run(*args, image[which], expires)
    assert not any("signatures" in f for f in sent)


def test_the_same_number_everywhere_is_signed(sample, monkeypatch):
    args, image, expires, sent = mixed(sample, monkeypatch, same=True)
    fleet.run(*args, image["node1"], expires)
    assert sum("signatures" in f for f in sent) == 5
