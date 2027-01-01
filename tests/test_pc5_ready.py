"""No live Docker or Desktop calls, even on a Windows host."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import pc5_ready as gate
import pc5_probe
import pc5_volume_check as probe

IMAGE = "sha256:"+"a"*64
CID = "c"*64
TOKEN = "b"*64
NAME = "sv-pc5-probe-"+TOKEN


@pytest.mark.parametrize("override", [{}, {"DisableUpdate":False}, {"SilentModulesUpdate":True},
                                      {"AutoDownloadUpdates":True}, {"DisableUpdate":1}, {"DisableUpdate":None}])
def test_settings(tmp_path, override):
    path = tmp_path/"settings-store.json"
    opts = dict(DisableUpdate=True, SilentModulesUpdate=False, AutoDownloadUpdates=False)
    opts.update(override)
    path.write_text(json.dumps(opts))
    if override:
        with pytest.raises(ValueError):
            gate.updates(path)
    else:
        gate.updates(path)
    path.write_text("{}")
    with pytest.raises(ValueError):
        gate.updates(path)


@pytest.mark.parametrize("fault", ["", "busy", "relaunch", "cancel", "version", "api", "ping", "root",
                                   "lost", "hash", "substituted", "restarted", "unchanged", "updates",
                                   "same-name", "never-down", "never-up", "running", "cleanup"])
def test_full_gate(monkeypatch, capsys, fault):
    calls, settings = [], []
    after = False
    def backend():
        if not any(a[0]=="inspect" for a in calls):
            return {1}
        if not getattr(backend,"observed",False):
            backend.observed=True
            return {1}
        if fault=="never-down":
            return {1}
        if not getattr(backend,"down",False):
            backend.down = True
            return set()
        return set() if fault=="never-up" else {2}

    def prefs():
        settings.append(True)
        if fault=="updates" and after:
            raise ValueError("updates enabled")
    def fake(argv, **kwargs):
        nonlocal after
        assert argv[0]=="fake"
        a=argv[1:]
        calls.append(a)
        def out(value):
            return SimpleNamespace(stdout=str(value).encode())
        if a[0]=="ps":
            return out("invalid" if fault in ("busy","relaunch") else "")
        if a[0]=="version":
            if fault=="api":
                return out("28 28 1.44")
            return out("28 25 1.48" if after and fault=="version" else "28 28 1.48")
        if a[0]=="volume":
            if a[1]=="ls":
                return out(NAME if fault=="same-name" else "existing")
            assert a[-1]==NAME
            if a[1]=="inspect":
                if after and fault=="lost":
                    raise subprocess.CalledProcessError(1, ["fake"])
                return out(json.dumps([dict(Name=NAME, Driver="local", Scope="local",Options=None,
                    Labels={probe.LABEL:"different" if after and fault=="substituted" else TOKEN},
                    Mountpoint="/var/lib/docker/volumes/"+NAME+"/_data")]))
            return out("unexpected" if fault=="cleanup" and a[1]=="rm" else NAME)
        if a[0]=="run":
            assert IMAGE in a and "--network=none" in a and "--pull=never" in a
            if "-d" in a:
                assert "--restart=no" in a
                return out(CID)
            if "st_gid if" in a[-1]:
                return out("0" if fault=="root" else "123")
            if "/_ping" in a[-1]:
                assert "--user=1000:1000" in a and "123" in a
                return out("403" if fault=="ping" else "200 OK")
            if a[-1]==probe.WRITE:
                return out("")
            assert a[-1]==probe.READ
            return out("e"*64 if after and fault=="hash" else "d"*64)
        if a[0]=="inspect":
            if "--format" in a:
                return out("always")
            assert a[-1]==CID
            running=not after or fault=="running"
            return out(json.dumps([dict(Id=CID,Image=IMAGE,Config=dict(Labels={probe.LABEL:TOKEN}),
                        HostConfig=dict(RestartPolicy=dict(Name="no")),RestartCount=int(after and fault=="restarted"),
                        State=dict(Status="running" if running else "exited",Running=running,
                                   StartedAt="new" if after and fault=="unchanged" else "old"))]))
        if a[0]=="info":
            after=True
            return out("linux")
        assert a==["rm",CID]
        return out(CID)

    monkeypatch.setattr(pc5_probe, "prove", lambda *args: 4.1)
    monkeypatch.setattr(gate, "settings", prefs)
    monkeypatch.setattr(gate, "desktop", backend)
    monkeypatch.setattr(probe, "engine", lambda: ["fake"])
    monkeypatch.setattr(probe.secrets, "token_hex", lambda _:TOKEN)
    monkeypatch.setattr(probe.subprocess,"run",fake)
    monkeypatch.setattr(sys,"argv",["test","ready","--image",IMAGE,"--port","18443","--node-image","sha256:"+"e"*64])
    monkeypatch.setattr("builtins.input",lambda _: "NO" if fault=="cancel" else "RESTART")
    times=iter(range(0,10000,50))
    monkeypatch.setattr(gate,"time",SimpleNamespace(monotonic=lambda:next(times),sleep=lambda _:None))
    if fault:
        with pytest.raises((ValueError,subprocess.CalledProcessError,TimeoutError)):
            probe.main()
        assert "PC5_READY_OK" not in capsys.readouterr().out
        if fault!="cleanup":
            assert ["volume","rm",NAME] not in calls
    else:
        probe.main()
        assert capsys.readouterr().out.count("PC5_READY_OK")==1
        assert calls[-1]==["volume","rm",NAME] and len(settings)==2
    assert not any(a[0] in ("start","restart","stop","kill","prune") for a in calls)

@pytest.mark.parametrize("fault", ["", "stopped-always", "node", "volume", "port", "socket", "different-id",
                                   "different-config", "different-volume", "absent", "stopped", "changed-policy"])
def test_existing_workload(monkeypatch, capsys, fault):
    old = "f"*64
    item = dict(Id=old, Name="/existing", Image=IMAGE, Config={"Env":["hidden-variable"]},
                HostConfig=dict(RestartPolicy=dict(Name="always"), NetworkMode="bridge", Privileged=False,
                                PortBindings={"80/tcp":[dict(HostPort="43001")]}),
                State=dict(Status="running",Running=True,Paused=False,Restarting=False,Dead=False),
                NetworkSettings=dict(Ports={}), Mounts=[dict(Type="volume", Name="data", Source="/data")])
    def existing(*a):
        if a[0]=="ps":
            return old
        if a[0]=="volume":
            return ""
        assert a==("inspect","--type=container",old)
        return json.dumps([item])
    if fault=="stopped-always":
        item["State"].update(Status="exited",Running=False)
    if fault=="node":
        item["Name"]="/saintvision-nod_abc"
    if fault=="volume":
        item["Mounts"][0]["Name"]=gate.VOLUME
    if fault=="port":
        item["HostConfig"]["PortBindings"]["80/tcp"][0]["HostPort"]="18443"
    if fault=="socket":
        item["Mounts"][0].update(Type="bind",Source="/var/run/docker.sock")
    if fault in ("stopped-always","node","volume","port","socket"):
        with pytest.raises(ValueError):
            gate.inventory(existing,18443)
        return
    monkeypatch.setattr(gate, "desktop",lambda:{1})
    monkeypatch.setattr(gate,"settings",lambda:None)
    monkeypatch.setattr("builtins.input",lambda _: "RESTART")
    _, before, port = gate.prepare(existing,18443)
    printed = capsys.readouterr().out
    assert "/existing running always" in printed and "hidden-variable" not in printed
    if fault=="different-id":
        item["Id"]=CID
    if fault=="different-config":
        item["Config"]["Env"]=[]
    if fault=="different-volume":
        item["Mounts"][0]["Name"]="other"
    if fault=="stopped":
        item["State"].update(Status="exited",Running=False)
    if fault=="changed-policy":
        item["HostConfig"]["RestartPolicy"]["Name"]="no"
    if fault=="absent":
        existing=lambda *args:""
    if fault:
        with pytest.raises(ValueError):
            gate.require(gate.inventory(existing,port)==before, "not restored")
    else:
        assert gate.inventory(existing,port)==before
