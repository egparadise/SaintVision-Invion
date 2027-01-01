import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pc5_manager as pc5
import renewal_relay


def test_node5_manager_only(monkeypatch):
    monkeypatch.setattr(pc5, "inspect_volume", lambda cmd: None)
    monkeypatch.setattr(renewal_relay, "ssh", lambda site: ["remote"])
    cfg = dict(managerImage="sha256:" + "a" * 64, hosts=dict.fromkeys(renewal_relay.SLOTS[:-1], {}),
               nodes={slot: "nod_" + slot[-1] * 26 for slot in renewal_relay.SLOTS})
    route = renewal_relay.routes(cfg)["node5"]
    assert route[-2:] == [cfg["managerImage"], renewal_relay.ENTRY]
    assert "--network=none" in route and "--read-only" in route and "--pull=never" in route
    assert not any("wsl" in x.lower() for x in route)
    setup = pc5.manager(cfg, setup=True)
    assert pc5.SOCKET not in " ".join(setup[setup.index("run"):])
    cfg["managerImage"] = "manager:latest"
    with pytest.raises(ValueError):
        pc5.manager(cfg)


@pytest.mark.parametrize("change", [{"Options": {"type": "nfs"}}, {"Mountpoint": "/other"},
                                    {"Scope": "global"}, {"Driver": "remote"}])
def test_reject_volume_change(monkeypatch, change):
    import json
    from types import SimpleNamespace
    volume = dict(Name=pc5.VOLUME, Scope="local", Options=None, Driver="local", Mountpoint=pc5.BASE)
    volume.update(change)
    monkeypatch.setattr(pc5.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps([volume])))
    with pytest.raises(ValueError):
        pc5.inspect_volume(["docker"])


@pytest.mark.skipif(sys.platform != "linux", reason="Linux endpoint")
def test_pc3_clock_boundary(monkeypatch):
    import pc5_linux
    now = 1800000000000000000
    monkeypatch.setattr(pc5_linux.time, "time_ns", lambda: now)
    monkeypatch.setattr(pc5_linux.time, "monotonic", lambda: 100)
    pc5_linux.time_check(f"{now}\n".encode(), 99)
    for offset, since in ((0, 94), (5_000_000_001, 99), (-5_000_000_001, 99)):
        with pytest.raises(ValueError):
            pc5_linux.time_check(f"{now + offset}\n".encode(), since)


@pytest.mark.parametrize("previous", ["", "null", False, 0, "unapproved", "missing"])
def test_manual_rejects_implicit_founder(previous, monkeypatch):
    cfg = dict(nodes={"node5": "nod_" + "0"*26}, generation=1)
    if previous != "missing":
        cfg["previous"] = previous
    monkeypatch.setattr(pc5, "manager", lambda cfg: pytest.fail("unsafe predecessor accepted"))
    with pytest.raises((KeyError, ValueError, TypeError)):
        pc5.manual(cfg, "start")


@pytest.mark.parametrize("previous", [None, "b"*64])
def test_manual_distinguishes_founder(previous, monkeypatch):
    cfg = dict(nodes={"node5": "nod_" + "0"*26}, generation=1, previous=previous)
    monkeypatch.setattr(pc5, "manager", lambda cfg: ["manager"])
    def inspect(cmd, **kwargs):
        assert cmd[-1] == ("--founding-without-predecessor" if previous is None else previous)
        raise InterruptedError()
    monkeypatch.setattr(pc5.subprocess, "Popen", inspect)
    with pytest.raises(InterruptedError):
        pc5.manual(cfg, "start")
