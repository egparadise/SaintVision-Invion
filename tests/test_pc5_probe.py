"""Probe lifecycle tests. No live socket, private key, service or Docker call."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import ssl
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"fieldtrial"))
import pc5_trial as probe

MANAGER, IMAGE = ("sha256:"+c*64 for c in "ab")
CID, NET, TOKEN = (c*64 for c in "cde")
NAME = "sv-pc5-test-"+TOKEN


class Local:
    def __enter__(self):
        return self

    def __exit__(self,*args):
        pass

    def bind(self,address):
        assert address==("127.0.0.1",0)

    def getsockname(self):
        return "127.0.0.1",42233


class Fixture:
    def __init__(self,fault):
        self.fault=fault
        self.volume=self.network=self.cid=False
        self.state="created"
        self.started=0
        self.removed=[]
        self.labels={probe.LABEL:TOKEN}
        self.pins=[hashlib.sha256(c).hexdigest() for c in (b"1",b"2")]

    def __call__(self,*cmd):
        fault=self.fault
        if cmd[0]=="ps":
            if fault=="last-query" and NAME in self.removed:
                raise ValueError("final query failed")
            if "--filter" in cmd and fault=="helper-timeout" and self.volume and not self.cid:
                return "f"*64
            return ""
        if cmd[:2]==("volume","ls"):
            return NAME if self.volume or fault=="collision" else ""
        if cmd[:2]==("volume","create"):
            self.volume=True
            if fault in ("volume-loss","volume-foreign"):
                raise subprocess.TimeoutExpired("volume",1)
            return NAME
        if cmd[:2]==("volume","inspect"):
            assert self.volume and cmd[-1]==NAME
            return json.dumps([dict(Name=NAME,Driver="local",Scope="local",Options=None,
                                    Labels={} if fault in ("label","volume-foreign") else self.labels,
                                    Mountpoint="/var/lib/docker/volumes/"+NAME+"/_data")])
        if cmd[:2]==("network","ls"):
            return NAME if self.network else ""
        if cmd[:2]==("network","create"):
            assert all(k+"=false" in cmd for k in probe.BRIDGE)
            self.network=True
            if fault in ("network-loss","network-foreign"):
                raise subprocess.TimeoutExpired("network",1)
            return NET
        if cmd[:2]==("network","inspect"):
            assert self.network and cmd[-1] in (NAME,NET)
            return json.dumps([dict(Id=NET,Name=NAME,Labels={} if fault=="network-foreign" else self.labels,Internal=False,Driver="bridge",Containers={},
                                   Options={k:"false" for k in probe.BRIDGE})])
        if cmd[0]=="run":
            assert "--rm" in cmd and MANAGER in cmd and not any("docker.sock" in v for v in cmd[:cmd.index(MANAGER)])
            assert "--network=none" in cmd and any(v.startswith("type=bind,") and v.endswith(",readonly") for v in cmd)
            if fault=="helper-timeout":
                self.helper="/"+cmd[cmd.index("--name")+1]
                raise subprocess.TimeoutExpired("fake",1)
            if "rotate" in cmd and fault=="interrupted":
                raise KeyboardInterrupt()
            return "verified"
        if cmd[0]=="create":
            assert IMAGE in cmd and "127.0.0.1:42233:8443" in cmd
            self.cid=True
            if fault in ("container-loss","container-foreign","lookup-error"):
                raise subprocess.TimeoutExpired("create",1)
            return CID
        if cmd[0]=="inspect":
            if cmd[-1]=="f"*64:
                return json.dumps([dict(Id=cmd[-1], Image=MANAGER, Name=self.helper,
                                        Config=dict(Labels=self.labels))])
            if fault=="lookup-error":
                raise ValueError("daemon unavailable")
            assert cmd[-1] in (NAME,CID) and self.cid
            host=dict(RestartPolicy=dict(Name="no"),ReadonlyRootfs=True,
                      Mounts=[dict(Source=NAME,Type="volume",Target=target,ReadOnly=ro,
                                   VolumeOptions=dict(Subpath=sub,NoCopy=True))
                              for target,sub,ro in (("/config","config",True),("/state","config/state",False))])
            return json.dumps([dict(Id=CID,Name="/"+NAME,Image=IMAGE,Config=dict(User="1000:1000",
                    Labels={} if fault in ("container-label","container-foreign") else self.labels),Path="/inv-node",HostConfig=host,
                    State=dict(Status=self.state,Running=self.state=="running",ExitCode=0),
                    NetworkSettings=dict(Ports={"8443/tcp":[dict(HostIp="0.0.0.0" if fault=="public" else "127.0.0.1",
                    HostPort="42233")]},Networks={NAME:{}}))])
        if cmd[0]=="start":
            self.started+=1
            self.state="running"
            return CID
        if cmd[0]=="wait":
            return "0"
        if cmd[0]=="stop":
            self.state="exited"
            return CID
        if cmd[:2]==("rm","-f"):
            if cmd[2]=="f"*64:
                self.removed.append(cmd[2])
                return cmd[2]
            assert cmd[2]==CID and self.cid
            self.cid=False
        elif cmd[:2]==("network","rm"):
            assert cmd[2]==NET and self.network
            self.network=False
        elif cmd[:2]==("volume","rm"):
            assert cmd[2]==NAME and self.volume
            if fault=="cleanup":
                raise subprocess.CalledProcessError(1,["fake"])
            self.volume=False
        else:
            raise AssertionError(cmd[0])
        self.removed.append(cmd[-1])
        return cmd[-1]


@pytest.mark.parametrize("fault",["","collision","label","container-label","public","interrupted","old-leaf","cleanup","helper-timeout",
        "volume-loss","network-loss","container-loss","volume-foreign","network-foreign","container-foreign","lookup-error","last-query"])
def test_isolated_probe(monkeypatch,fault,capsys):
    f=Fixture(fault)
    monkeypatch.setattr(probe,"protect",lambda root:None)
    monkeypatch.setattr(probe,"generate",lambda *args:dict(token=TOKEN,pins=f.pins,args=[],node="node",
                        tenant="tenant",epoch="epoch",operator="pin",command=["--serve"]))
    monkeypatch.setattr(probe,"heartbeat",lambda *args:dict(nodeId="node",tenantId="tenant",recoveryEpoch="epoch",
                        observedAt=datetime.now(timezone.utc).isoformat()))
    def leaf(address,timeout):
        assert address==("127.0.0.1",42233)
        return ssl.DER_cert_to_PEM_cert(b"1" if f.started<3 or fault=="old-leaf" else b"2")
    monkeypatch.setattr(probe,"socket",SimpleNamespace(socket=Local))
    monkeypatch.setattr(probe.secrets,"token_hex",lambda _:TOKEN)
    monkeypatch.setattr(probe.ssl,"get_server_certificate",leaf)
    if not fault:
        assert probe.prove(f,MANAGER,IMAGE,18443,{})>=0
        assert f.started==3 and f.removed==[CID,NET,NAME]
        return
    expected={"helper-timeout":subprocess.TimeoutExpired,"cleanup":subprocess.CalledProcessError,"interrupted":KeyboardInterrupt}.get(fault,ValueError)
    if fault.endswith("-loss"):
        expected=subprocess.TimeoutExpired
    with pytest.raises(expected):
        probe.prove(f,MANAGER,IMAGE,18443,{})
    if fault.endswith("-loss"):
        assert f.removed=={"volume-loss":[NAME],"network-loss":[NET,NAME],"container-loss":[CID,NET,NAME]}[fault]
    if fault=="last-query":
        assert f.removed==[CID,NET,NAME] and "PC5_NODE_CLEANUP_UNCONFIRMED "+NAME in capsys.readouterr().err
    if fault.endswith("-foreign") or fault=="lookup-error":
        assert not f.removed and "PC5_NODE_CLEANUP_UNCONFIRMED "+NAME in capsys.readouterr().err
    if fault in ("collision","label"):
        assert NAME not in f.removed
    if fault=="container-label":
        assert CID not in f.removed
    if fault in ("public","interrupted","old-leaf"):
        assert f.removed==[CID,NET,NAME]
    if fault=="helper-timeout":
        assert f.removed==["f"*64,NET,NAME]


@pytest.mark.parametrize("ready_ok",[False,True])
def test_ready_precedes_trial(monkeypatch,capsys,ready_ok):
    events=[]
    monkeypatch.setattr(probe,"sys",SimpleNamespace(platform="win32",executable="python",
        argv=["pc5_trial.py","--image",MANAGER,"--node-image",IMAGE,"--port","18443"]))
    monkeypatch.setattr(probe,"engine",lambda:["fake"])
    monkeypatch.setattr(probe,"inventory",lambda *args:{})
    def run(cmd,**kwargs):
        if cmd[0]=="fake":
            return SimpleNamespace(stdout=cmd[-1].encode())
        assert cmd[-5:]==["ready","--image",MANAGER,"--port","18443"] and kwargs["check"]
        events.append("ready")
        if not ready_ok:
            raise subprocess.CalledProcessError(1,["fake"])
    monkeypatch.setattr(probe.subprocess,"run",run)
    def prove(*args):
        events.append("trial")
        return 2.5
    monkeypatch.setattr(probe,"prove",prove)
    if ready_ok:
        probe.main()
        assert events==["ready","trial"]
        assert "PC5_NODE_PROBE_OK seconds=2.50" in capsys.readouterr().out
    else:
        with pytest.raises(subprocess.CalledProcessError):
            probe.main()
        assert events==["ready"] and "PC5_NODE_PROBE_OK" not in capsys.readouterr().out
