"""Public PC5 inbox boundaries. Linux integration separately exercises real Docker and signatures."""
from pathlib import Path
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import pc5_renewal as r

NODE = "nod_"+"5"*26
BATCH = "a"*64


@pytest.mark.parametrize("bad", ["node-key.pem","issuer-key.pem","node4.json","scope.json","unexpected"])
def test_exact_inbox(tmp_path, bad):
    (tmp_path/"fleet-check.json").write_bytes(b"{}")
    (tmp_path/bad).write_bytes(b"x")
    with pytest.raises(ValueError):
        r.collect(tmp_path, r.names("install", False), lambda p:p)


def test_round_scope():
    q = dict(batch=BATCH, publication="install", attempt=str(uuid4()))
    files = {"fleet-check.json":b"{}", "scope.json":r.canonical(q)}
    assert r.validate(files, BATCH, NODE, "install") == r.fingerprint(files)
    with pytest.raises(ValueError):
        r.validate(files, "b"*64, NODE, "install")
    files["fleet-check.json"] = b'{"text":"PRIVATE\\u0020KEY"}'
    with pytest.raises(ValueError):
        r.validate(files, BATCH, NODE, "install")


def test_install_expired_during_copy(monkeypatch, tmp_path):
    import os
    if sys.platform != "linux" or os.getuid() != 0:
        pytest.skip("Linux-only inode and lock checks")
    from types import SimpleNamespace
    monkeypatch.setattr(r, "HOME", tmp_path)
    monkeypatch.setattr(r, "ROOT", tmp_path/"worker")
    monkeypatch.setattr(r, "SOURCE", str(tmp_path))
    monkeypatch.setattr(r, "secure", lambda p:p)
    monkeypatch.setattr(r.os, "statvfs", lambda p:SimpleNamespace(f_flag=os.ST_RDONLY))
    monkeypatch.setattr(r, "load", lambda *a:{})
    files = {"fleet-check.json":b"{}"}
    monkeypatch.setattr(r, "collect", lambda *a:files)
    calls = []
    def verify_time(*args):
        calls.append(1)
        if len(calls)>1:
            raise ValueError("expired")
    monkeypatch.setattr(r, "permit", verify_time)
    with pytest.raises(ValueError, match="expired"):
        r.receive("install", BATCH, NODE, "1", r.fingerprint(files))
    assert not list(tmp_path.rglob("ready"))


def test_no_socket_on_transfer(monkeypatch, tmp_path):
    import pc5_manager
    monkeypatch.setattr(pc5_manager, "inspect_volume", lambda cmd:None)
    cfg = {"managerImage":"sha256:"+"b"*64}
    for step in r.STEPS:
        src = tmp_path/"renewal-node5"/BATCH/step
        cmd = pc5_manager.manager(cfg, setup=True, source=src)
        flags = " ".join(cmd[cmd.index("run"):])
        assert "--network=none" in flags and "docker.sock" not in flags and "--cap-add" not in flags
        assert f"source={src},target=/input-node5,readonly" in flags
    with pytest.raises(ValueError):
        pc5_manager.manager(cfg, setup=True, source=tmp_path/"install")


def test_no_missing_volume_creation(monkeypatch):
    import pc5_manager
    calls = []
    def refuse(cmd, **kw):
        calls.append(cmd)
        raise RuntimeError("missing")
    monkeypatch.setattr(pc5_manager.subprocess, "run", refuse)
    with pytest.raises(RuntimeError, match="missing"):
        pc5_manager.manager({"managerImage":"sha256:"+"b"*64})
    assert len(calls)==1 and calls[0][-3:] == ["volume","inspect",pc5_manager.VOLUME]
