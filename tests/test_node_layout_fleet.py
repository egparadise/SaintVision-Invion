"""Synthetic measurements only. No daemon, operator credentials or remote calls."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_node_signed_layout import sample
import node_layout_endpoint as ep
import node_layout_fleet as fleet


def fixture(sample, slot):
    doc, c, _, _ = sample
    c = deepcopy(c)
    config, root = ep.paths(slot)
    i = slot[-1]
    q = dict(slot=slot, tenant=doc["tenant"], epoch=doc["epoch"], node="nod_"+i*26,
             image=c["Image"], expires="2099-01-01T00:00:00Z", executable="a"*64,
             endpoint="https://127.0.0.2:8443", leaf="b"*64)
    c.update(Id=i*64, running=True, restarting=False, status="running")
    c["HostConfig"]["GroupAdd"]=["998"]
    c["Config"]["Entrypoint"]=["/inv-node"]
    c["Config"]["Cmd"]=["--serve","--node",q["node"],"--tenant",q["tenant"],"--epoch",q["epoch"],
        "--state","/state/journal","--tls-cert","/config/node-cert.pem","--tls-key","/config/node-key.pem",
        "--client-ca","/config/client-ca.pem","--peer-policy","/state/peer-policy.json",
        "--public-key","/config/launch-signer.pub","--socket",ep.SOCK,"--listen","0.0.0.0:8443",
        "--profile","fixture","--image","fixture-image","--executable","/job"]
    for m in c["Mounts"]:
        m["Source"]=(config if m["Destination"]=="/config" else config/"state").as_posix()
    c["Mounts"].append(dict(Source=ep.SOCK,Destination=ep.SOCK,Type="bind",Propagation="rprivate",RW=True))
    return q,c


@pytest.mark.parametrize("slot", ep.SLOTS)
def test_both_documents(sample, slot):
    q,c=fixture(sample,slot)
    docs=ep.documents(q,c,998,[[1,2],[1,3]])
    fleet.check(q,docs)
    assert docs["host"]["workerRoot"] == ep.paths(slot)[1].as_posix()
    assert docs["layout"]["socket"]["group"] == 998
    for field in ("workerRoot","container","layout","node","purpose","stateObject"):
        bad=deepcopy(docs)
        bad["host"][field]="wrong"
        with pytest.raises(ValueError):
            fleet.check(q,bad)


@pytest.mark.parametrize("change",["gid","extra","missing","source","readonly","duplicate","image","restart",
                                   "privileged","unsafe","env","zero","root","volume","wrong_port"])
def test_refuse_before_signing(sample,change):
    q,c=fixture(sample,"node5")
    mounts=c["Mounts"]
    gid=998
    if change=="gid": gid=999
    if change=="zero": gid=0
    if change=="extra": mounts.append(dict(mounts[0],Destination="/extra"))
    if change=="missing": mounts.pop()
    if change=="source": mounts[-1]["Source"]="/run/other.sock"
    if change=="readonly": mounts[-1]["RW"]=False
    if change=="duplicate": c["Config"]["Cmd"].extend(["--socket",ep.SOCK])
    if change=="image": c["Image"]="sha256:"+"e"*64
    if change=="restart": c["restarting"]=True
    if change=="privileged": c["HostConfig"]["Privileged"]=True
    if change=="unsafe": c["Config"]["Cmd"].extend(["--extra","data"])
    if change=="env": c["envNames"]=["UNAPPROVED"]
    if change=="root": c["Config"]["User"]="0"
    if change=="volume": mounts[0]["Type"]="volume"
    if change=="wrong_port": q["endpoint"]="https://127.0.0.2:8444"
    with pytest.raises(ValueError):
        ep.documents(q,c,gid,[[1,2],[1,3]])


@pytest.mark.parametrize("changed",[False,True])
def test_five_recheck_before_sign(sample,monkeypatch,changed):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    k=Ed25519PrivateKey.generate()
    nodes,commands,rows,docs={},{},{},{}
    for slot in ep.SLOTS:
        q,c=fixture(sample,slot)
        nodes[slot]=q["node"]
        commands[slot]=slot
        rows[slot]=dict(id=q["node"],leaf=q["leaf"],executable=q["executable"],endpoint=q["endpoint"],
                        layout=dict(directory="/config",ca="client-ca.pem",leaf="node-cert.pem",
                                    policyDirectory="/state",policy="peer-policy.json"))
        docs[slot]=ep.documents(q,c,998,[[1,2],[1,3]])
    doc=dict(tenant=q["tenant"],epoch=q["epoch"],members=rows,purpose="saintvision/node-fleet-founding/v1")
    calls=[]
    def send(slot,frame):
        calls.append(slot)
        if len(calls)<=10:
            assert set(frame)=={"query"}
            return {} if len(calls)==10 and changed else docs[slot]
        for name,d in docs[slot].items():
            k.public_key().verify(bytes.fromhex(frame["signatures"][name]),d["purpose"].encode()+b"\0"+ep.canonical(d))
        return {"verified":ep.digest(ep.canonical(docs[slot]))}
    monkeypatch.setattr(fleet,"call",send)
    monkeypatch.setattr(fleet,"unlock",lambda:k)
    monkeypatch.setattr("builtins.input",lambda prompt:"SIGN FIVE")
    args=(doc,nodes,commands,q["image"],q["expires"])
    if changed:
        with pytest.raises(ValueError):
            fleet.run(*args)
        assert len(calls)==10
    else:
        fleet.run(*args)
        assert len(calls)==15
