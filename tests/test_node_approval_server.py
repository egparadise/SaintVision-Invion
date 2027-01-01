"""Portable checks of Docker boundaries. The separate Linux run uses real containers."""

import json
from uuid import uuid4

import pytest

import node_approval_server as m


@pytest.fixture
def rig(tmp_path, monkeypatch):
    if m.os.name == "nt":
        # Windows lacks directory fsync. Exercise the same serialization in this fixture only.
        monkeypatch.setattr(m, "write", lambda path, value, *args: path.write_text(json.dumps(value)))
    monkeypatch.setattr(m, "deployment_config", lambda path: m.read(path / "api.json"))
    root = tmp_path / "approval-only"
    root.mkdir()
    monkeypatch.setattr(m, "ROOT", root)
    monkeypatch.setattr(m, "LATEST", root / "latest.json")
    monkeypatch.setattr(m, "secure", lambda p: p)
    target = dict(
        operation=str(uuid4()),
        epoch=str(uuid4()),
        purpose="leaf-issuance",
        approvalMode="single-operator",
        approvalModeVersion=1,
        documentDigest="a" * 64,
        planDigest="a" * 64,
        newLeaf=True,
        kill=[1, str(uuid4())],
        predecessor={},
    )
    (tmp_path / "api.json").write_text(
        json.dumps(dict(identity={}, allowedOrigins=[], approvalLogin={}, business="omitted"))
    )
    main = dict(
        Id="a" * 64,
        Image="sha256:" + "b" * 64,
        Config=dict(
            Env=[
                "INV_API_CONFIG=" + m.CONFIG + "/api.json",
                "INV_RUNTIME_DSN=fixture-only",
                "INV_RECOVERY_EPOCH=" + target["epoch"],
            ]
        ),
        HostConfig=dict(PortBindings=m.PORT),
        NetworkSettings=dict(Networks={"private": {}}),
        Mounts=[
            dict(
                Type="volume",
                Driver="local",
                Destination=m.CONFIG,
                Source=str(tmp_path),
                Name="config",
                RW=False,
            )
        ],
    )
    child = dict(
        main,
        Id="c" * 64,
        Config=dict(Env=[*main["Config"]["Env"][1:], "INV_API_CONFIG=" + m.TARGET + "/api.json"]),
        HostConfig=dict(PortBindings=m.PORT, RestartPolicy={"Name": "no"}),
        Mounts=[*main["Mounts"], dict(Destination=m.TARGET, Source=str(root / "active"), RW=False)],
    )
    rows = {
        m.MAIN: [main["Id"], "exited", 0, False, False, "start", "end", 0, "no"],
        m.NAME: [child["Id"], "created", 0, False, False, "", "", "", "no"],
    }
    calls = []

    def docker(cmd, *args, **kw):
        assert "fixture-only" not in repr(args)
        calls.append(cmd)
        if cmd == "create":
            assert args[-1] == main["Image"] and "127.0.0.1:8080:8080" in args
            assert kw["env"]["INV_RUNTIME_DSN"] == "fixture-only"
            child["Config"]["Labels"] = {
                "sv.approval.intent": args[args.index("--label") + 1].split("=")[1]
            }
            return child["Id"]
        if cmd == "container":
            return child["Id"]
        if cmd == "start":
            assert m.read(m.LATEST)["stopped"] is None
            rows[m.NAME][1:7] = ["running", 4, True, False, str(len(calls)), ""]
        if cmd == "stop":
            rows[m.NAME][1:5] = ["exited", 0, False, False]
            rows[m.NAME][6] = "end"
        if cmd == "exec":
            return json.dumps({"status": "ok", "approvalOnly": True})

    monkeypatch.setattr(m, "docker", docker)
    monkeypatch.setattr(m, "inspect", lambda name: main if name == m.MAIN else child)
    monkeypatch.setattr(m, "inspect_stopped", lambda name: rows[name].copy())
    return target, rows, calls, child


def test_reuse(rig):
    target, rows, calls, _ = rig
    for purpose in ("leaf-issuance", "founding-succeed"):
        target["purpose"] = purpose
        m.start(target)
        assert m.read(m.LATEST)["stopped"] is None
        with pytest.raises(ValueError):
            m.start(target)
        m.stop()
        assert m.read(m.LATEST)["stopped"] == rows[m.NAME]
        assert "fixture-only" not in m.LATEST.read_text()
    assert calls.count("create") == 1 and calls.count("start") == 2
    assert len(list(m.ROOT.glob("*.json"))) == 4


def test_no_overlap(rig):
    target, rows, calls, _ = rig
    rows[m.MAIN][3] = True
    with pytest.raises(ValueError):
        m.start(target)
    assert not calls


def test_wrong_image(rig):
    target, _, calls, child = rig
    child["Image"] = "other"
    with pytest.raises(ValueError):
        m.start(target)
    assert "start" not in calls


def test_restarted(rig):
    target, rows, _, _ = rig
    m.start(target)
    rows[m.NAME][5] = "changed"
    with pytest.raises(ValueError):
        m.stop()
    assert m.read(m.LATEST)["stopped"] is None


def test_lost_start_publication(rig, monkeypatch):
    target, rows, calls, child = rig
    write = m.write

    def fail(path, record, *args):
        if path == m.LATEST and record["started"] and not record["stopped"]:
            raise OSError("write interrupted")
        return write(path, record, *args)

    monkeypatch.setattr(m, "write", fail)
    with pytest.raises(OSError):
        m.start(target)
    m.stop()
    assert m.read(m.LATEST)["stopped"] == rows[m.NAME] and not rows[m.NAME][3]


@pytest.mark.parametrize("cut", ["created", "running", "before-start"])
def test_force_exit(rig, monkeypatch, cut):
    target, rows, calls, child = rig
    original = m.docker

    def interrupt(cmd, *args, **kw):
        if cmd == "start" and cut == "before-start":
            raise SystemExit()
        result = original(cmd, *args, **kw)
        if (cmd == "create" and cut == "created") or (cmd == "start" and cut == "running"):
            raise SystemExit()
        return result

    original_stop = m.stop
    with monkeypatch.context() as patch:
        patch.setattr(m, "docker", interrupt)
        patch.setattr(m, "stop", lambda: None)
        with pytest.raises(SystemExit):
            m.start(target)
    if cut == "running":
        # Simulate an immediate process exit that also skips the finally block.
        rows[m.NAME][1:7] = ["running", 4, True, False, "new", ""]
        original_stop()
    else:
        with pytest.raises(ValueError):
            original_stop()
        assert m.read(m.LATEST)["stopped"] is None
        m.start(target)
        original_stop()
    assert calls.count("create") == 1 and m.read(m.LATEST)["stopped"] == rows[m.NAME]
