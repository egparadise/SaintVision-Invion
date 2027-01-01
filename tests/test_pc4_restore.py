"""Ownership refusals must never delete an unrelated Docker object."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pc4_restore as pc4


@pytest.fixture
def engine(monkeypatch):
    obj = pc4.Owned("pc4-verify-")
    changes = []
    state = dict(id=b"", volume=b"", label=obj.token, volume_label=obj.token, linked=True)

    def run(*args):
        if args[0] == "create":
            state["id"] = b"a"*64
            if state.get("timeout"):
                raise TimeoutError
            return state["id"]
        if args[:2] == ("volume", "create"):
            state["volume"] = obj.name.encode()
            return state["volume"]
        if args[0] == "inspect":
            return json.dumps([dict(Id=state["id"].decode(), Name="/"+obj.name,
                                    Config={"Labels": {pc4.LABEL: state["label"]}},
                                    HostConfig={"NetworkMode": "none"},
                                    Mounts=[dict(Type="volume", Name=obj.name,
                                                 Destination="/var/lib/postgresql/data")]
                                    if state["linked"] else [])])
        if args[:2] == ("volume", "inspect"):
            return json.dumps([dict(Name=obj.name, Labels={pc4.LABEL: state["volume_label"]})])
        if args[0] == "rm":
            assert args == ("rm", "-fv", "a"*64)
            changes.append("container")
            state["id"] = b""
        elif args[:2] == ("volume", "rm"):
            changes.append("volume")
            state["volume"] = b""
        elif args[0] == "ps" and args[-1] == "volume="+obj.name:
            return state["id"]
        else:
            raise AssertionError(args)
        return b""

    monkeypatch.setattr(pc4, "docker", run)
    monkeypatch.setattr(pc4, "containers", lambda name: state["id"])
    monkeypatch.setattr(pc4, "volumes", lambda name: state["volume"])
    return obj, state, changes


@pytest.mark.parametrize("volume", [False, True])
def test_create_timeout_preserves_unknown_objects(engine, volume):
    obj, state, changes = engine
    state["timeout"] = True
    with pytest.raises(TimeoutError):
        obj.create([], volume=volume)
    with pytest.raises(ValueError):
        obj.clean()
    assert not changes


@pytest.mark.parametrize("field,value", [("id", b"b"*64), ("label", "other")])
def test_replaced_id_or_label(engine, field, value):
    obj, state, changes = engine
    obj.create([], volume=True)
    state[field] = value
    with pytest.raises(ValueError):
        obj.clean()
    assert not changes


def test_unlinked_volume_is_not_removed(engine):
    obj, state, changes = engine
    state["linked"] = False
    with pytest.raises(ValueError):
        obj.create([], volume=True)
    with pytest.raises(ValueError):
        obj.clean()
    assert changes == ["container"]


def test_other_volume_is_not_removed(engine):
    obj, state, changes = engine
    obj.create([], volume=True)
    state["volume_label"] = "other"
    with pytest.raises(ValueError):
        obj.clean()
    assert changes == ["container"]


def test_names_reused_after_cleanup(engine):
    obj, state, changes = engine
    obj.create([], volume=True)
    obj.clean()
    assert changes == ["container", "volume"]
    state.update(id=b"b"*64, volume=obj.name.encode(), label="other", volume_label="other")
    with pytest.raises(ValueError):
        obj.clean()
    assert changes == ["container", "volume"]


@pytest.mark.parametrize("first", [b"starting", b"0.0.0.0|5432", b"127.0.0.1|5433", b"docker-error"])
def test_founding_readiness(monkeypatch, first):
    import pc4_founding_restore as module
    from types import SimpleNamespace

    target = module.Founding(SimpleNamespace(cid="peer"), "image")
    target.alias, target.cid = "alias", "db"
    monkeypatch.setattr(target, "inspect", lambda: {
        "HostConfig": {"PortBindings": {}, "NetworkMode": "container:peer"},
        "NetworkSettings": {"Ports": {}}})
    calls = []

    def output(cmd, **kw):
        assert 0 < kw["timeout"] <= 20
        if cmd[3] == "cat":
            return b"postgres"
        calls.append(cmd)
        if first == b"docker-error":
            raise module.subprocess.CalledProcessError(2, cmd)
        return first if len(calls) == 1 else b"127.0.0.1|5432"

    monkeypatch.setattr(module.subprocess, "check_output", output)
    req = (["inspect", "--format", "{{json .NetworkSettings.Ports}}", "alias"], None)
    if first == b"starting":
        assert target.request(req) == b"127.0.0.1|5432"
        assert len(calls) == 2
    else:
        with pytest.raises(module.subprocess.CalledProcessError if first == b"docker-error" else ValueError):
            target.request(req)
        assert len(calls) == 1
