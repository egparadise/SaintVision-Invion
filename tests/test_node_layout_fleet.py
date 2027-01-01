"""Synthetic measurements only. No daemon, operator credentials or remote calls."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_node_signed_layout import sample
import node_layout_endpoint as ep
import node_layout_fleet as fleet


def new_objects():
    return [dict(inode=i,markerInode=i+10,markerSha256=str(i)*64) for i in range(1,4)]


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
    if slot == "node5":
        c["HostConfig"].update(Binds=None,Mounts=[dict(Type="bind",Source=ep.SOCK,Target=ep.SOCK)])
        for m in c["Mounts"][:-1]:
            sub = "config" if m["Destination"] == "/config" else "config/state"
            m.update(Type="volume",Name="sv-pc5-fixed",Driver="local",Propagation="",Source=ep.PC5.as_posix())
            c["HostConfig"]["Mounts"].append(dict(Type="volume",Source=m["Name"],Target=m["Destination"],
                ReadOnly=not m["RW"], VolumeOptions=dict(NoCopy=True,Subpath=sub)))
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
                                   "privileged","unsafe","env","zero","root","volume","wrong_port","propagation"])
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
    if change=="volume": mounts[0]["Type"]="bind"
    if change=="propagation": mounts[0]["Propagation"]="rslave"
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

def test_virgin_created_only(sample):
    from uuid import uuid4
    q,c=fixture(sample,"node2")
    c.update(status="created",running=False,started="0001-01-01T00:00:00Z",restartCount=0)
    with pytest.raises(ValueError):
        ep.documents(q,c,998,[[1,2],[1,3]])
    q.update(operation=str(uuid4()),founding="b"*64,policy="a"*64)
    docs=ep.documents(q,c,998,new_objects())
    fleet.check(q,docs)
    for key,bad in (("started","2027-01-01T00:00:00Z"),("restartCount",1),("status","exited"),("running",True)):
        with pytest.raises(ValueError):
            ep.documents(q,dict(c,**{key:bad}),998,new_objects())


@pytest.mark.parametrize("reason",["approval","plan","receipt","stopped","leaf"])
def test_after_challenge_expiry_no_start(sample,monkeypatch,reason,tmp_path):
    from datetime import datetime,timedelta,timezone
    import io
    from contextlib import nullcontext
    from uuid import uuid4
    import node_layout_gate as gate
    import node_first_launch as launch
    now=datetime.now(timezone.utc)
    later=(now+timedelta(hours=2)).isoformat()
    soon=(now+timedelta(seconds=1)).isoformat()
    def expiry(k):
        return soon if reason==k else later
    end=gate.deadline(dict(expires=expiry("approval"),renewal=dict(controlExpiry=expiry("leaf"),
                      nodeExpiries={"node1":later})),dict(expires=expiry("plan"),approvalMode="single-operator"),
                      dict(receipt=dict(expires=expiry("receipt"))),dict(expires=expiry("stopped")),now)
    assert end==now+timedelta(seconds=1)
    q,c=fixture(sample,"node1")
    q.update(operation=str(uuid4()),founding="c"*64,policy=ep.digest(b"policy"))
    docs=ep.documents(q,c,998,new_objects())
    grant=launch.first_grant(q,docs["host"])
    clock=[now]
    nonce="d"*64
    calls=[]
    def signed(raw,*args):
        d=ep.decode(raw)
        ep.require(clock[0]<datetime.fromisoformat(d["expires"].replace("Z","+00:00")),"expired")
        return d
    def preflight(*args):
        if calls:
            clock[0]=now+timedelta(seconds=2)
        calls.append(1)
    monkeypatch.setattr(launch,"signed_document",signed)
    monkeypatch.setattr(launch,"preflight",preflight)
    monkeypatch.setattr(launch,"read",lambda *a:b"policy")
    monkeypatch.setattr(launch,"expected_floor",lambda *a:b"floor")
    monkeypatch.setattr(launch,"boot_lock",lambda *a:nullcontext())
    monkeypatch.setattr(launch,"inspect_target",lambda *a:(docs["host"],{"status":"created"}))
    monkeypatch.setattr(launch.secrets,"token_hex",lambda *a:nonce)
    monkeypatch.setattr(launch.signal,"alarm",lambda *a:None,raising=False)
    monkeypatch.setattr(launch,"docker_action",lambda *a:pytest.fail("expired start"))
    monkeypatch.setattr(ep,"publish",lambda *a:None)
    monkeypatch.setattr(ep,"measure",lambda *a:docs)
    live=dict(purpose=launch.LIVE,nonce=nonce,intent=ep.digest(ep.canonical(grant)),expires=end.isoformat())
    monkeypatch.setattr(sys,"stdin",io.TextIOWrapper(io.BytesIO(ep.canonical(dict(live=live,sig="00")))))
    with pytest.raises(ValueError,match="expired"):
        launch.launch(q,docs,grant,b"sig")
    assert len(calls)==2


def test_no_mixed_or_missing_completion(sample,tmp_path,monkeypatch):
    from uuid import uuid4
    import node_host_boot as boot
    from node_first_launch import first_grant
    q,c=fixture(sample,"node1")
    q.update(operation=str(uuid4()),founding="b"*64,policy="c"*64)
    binding=ep.documents(q,c,998,new_objects())["host"]
    raw=ep.canonical(first_grant(q,binding))
    monkeypatch.setattr(boot,"secure",lambda p:p)
    monkeypatch.setattr(boot,"signed_document",lambda data,*a,**kw:ep.decode(data))
    (tmp_path/"founding-start.json").write_bytes(raw)
    (tmp_path/"founding-start.sig").write_bytes(b"sig")
    with pytest.raises(FileNotFoundError):
        boot.confirm_first(tmp_path,binding)
    (tmp_path/"founding-start.done").write_bytes(raw)
    boot.confirm_first(tmp_path,binding)
    legacy=dict(binding,configObject=[1,2],stateObject=[1,3])
    del legacy["journalObject"]
    with pytest.raises(ValueError,match="durable"):
        boot.confirm_first(tmp_path,legacy)
    (tmp_path/"initial-created-start.done").write_bytes(raw)
    with pytest.raises(ValueError):
        boot.confirm_first(tmp_path,binding)

@pytest.mark.parametrize("field",["Name","Source","Driver","ReadOnly","NoCopy","Subpath","Options","linux","signature"])
def test_volume_only_for_pc5(sample,field):
    q,c=fixture(sample,"node5")
    if field=="signature":
        docs=ep.documents(q,c,998,[[1,2],[1,3]])
        docs["host"]["volume"]["mounts"][1]["readOnly"]=True
        with pytest.raises(ValueError):
            fleet.check(q,docs)
        return
    if field=="linux":
        q["slot"]="node1"
    elif field=="ReadOnly":
        c["HostConfig"]["Mounts"][1]["ReadOnly"]=False
    elif field in ("NoCopy","Subpath","Options"):
        c["HostConfig"]["Mounts"][1]["VolumeOptions"][field]="unexpected"
    else:
        c["Mounts"][0][field]="unexpected"
    with pytest.raises(ValueError):
        ep.documents(q,c,998,[[1,2],[1,3]])


@pytest.mark.parametrize("slot",ep.SLOTS)
def test_signed_renewal_context(sample,slot,monkeypatch,tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization as ser
    from datetime import datetime,timezone
    import node_fixed_runtime as runtime
    import node_fixed_backup as backup
    key=Ed25519PrivateKey.generate()
    pub=key.public_key()
    fmt=ser.PublicFormat.SubjectPublicKeyInfo
    (tmp_path/"operator.pub").write_bytes(pub.public_bytes(ser.Encoding.PEM,fmt))
    (tmp_path/"operator.spki-sha256").write_text(ep.digest(pub.public_bytes(ser.Encoding.DER,fmt)),encoding="ascii")
    monkeypatch.setattr(runtime,"TRUST",tmp_path)
    monkeypatch.setattr(backup,"secure",lambda path:path)
    q,c=fixture(sample,slot)
    docs=ep.documents(q,c,998,[[1,2],[1,3]])
    def verify(host):
        value={}
        for name,doc in (("host",host),("layout",docs["layout"])):
            raw=ep.canonical(doc)
            value[name]=raw.decode()
            value[name+"Signature"]=key.sign(doc["purpose"].encode()+b"\0"+raw).hex()
        return runtime.verify_context(value,q["node"],q["tenant"],q["epoch"],datetime.now(timezone.utc))
    host=docs["host"]
    assert verify(host)==(host,docs["layout"])
    bad=deepcopy(host)
    if slot=="node5":
        del bad["volume"]
        other=deepcopy(host)
        other["volume"]["mounts"][0]["readOnly"]=1
        with pytest.raises(ValueError):
            verify(other)
    else:
        bad.update(ep.layout.volume_binding(ep.PC5.as_posix()+"/config"))
    for invalid in (bad,dict(host,unexpected=True)):
        with pytest.raises(ValueError):
            verify(invalid)

@pytest.mark.parametrize("slot",ep.SLOTS)
def test_durable_source_set(sample,slot):
    from uuid import uuid4
    q,c=fixture(sample,slot)
    q.update(operation=str(uuid4()),founding="b"*64,policy="c"*64)
    docs=ep.documents(q,c,998,new_objects())
    fleet.check(q,docs)
    for key in ("journalObject","stateObject","configObject"):
        for change in (None,[2,3],dict(new_objects()[0],markerInode=True)):
            bad=deepcopy(docs)
            if change is None:
                del bad["host"][key]
            else:
                bad["host"][key]=change
            with pytest.raises(ValueError):
                fleet.check(q,bad)
    with pytest.raises(ValueError):
        ep.documents(q,c,998,[[1,2],[1,3]])
