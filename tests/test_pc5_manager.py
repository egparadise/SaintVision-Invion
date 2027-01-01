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

@pytest.mark.skipif(sys.platform != "linux", reason="Linux endpoint")
@pytest.mark.parametrize("state", ["running", "exited", "changed"])
def test_capture_uses_paused_target_without_starting(state, monkeypatch, capsys):
    import io
    import json
    import time
    from contextlib import nullcontext
    from uuid import uuid4
    from types import SimpleNamespace
    import pc5_linux as linux
    import founding_observation_report as diag

    node = "nod_" + "0"*26
    facts = dict(node=node, tenant=str(uuid4()), epoch=str(uuid4()), certificate="a"*64,
                 policy="b"*64, container="c"*64)
    calls = []
    def checked(*args):
        calls.append(args)
        return facts, "exited" if state == "exited" else "running"
    monkeypatch.setattr(linux, "target", checked)
    monkeypatch.setattr(linux, "blocked", lambda root: False)
    monkeypatch.setattr(linux, "secure", lambda path: path)
    monkeypatch.setattr(linux, "exclusive", lambda path: nullcontext())
    monkeypatch.setattr(linux, "boot_lock", lambda path: nullcontext())
    monkeypatch.setattr(linux, "docker_action", lambda *a: pytest.fail("capture must not start"))
    monkeypatch.setattr(linux, "pin", lambda *a: (
        {} if state == "changed" else facts, dict(running=True, restarting=False, started="2026-01-01T00:00:00Z")))
    monkeypatch.setattr(linux.select, "select", lambda *a: ([1], [], []))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(f"{time.time_ns()}\n".encode())))
    args = ("capture", node, "1", "--founding-without-predecessor")
    if state == "running":
        linux.manual(*args)
        prompt, data = capsys.readouterr().out.splitlines()
        assert prompt == "clock"
        diag.validate_boundary(json.loads(data))
    else:
        with pytest.raises(ValueError):
            linux.manual(*args)
    assert calls == [(node, 1, None)]*2
