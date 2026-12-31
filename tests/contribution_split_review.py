"""Reviewer's cases on the owner's host double: the points the owner's file does not interrupt. Never merge."""
import os

import pytest

from contribution_split_crash import machine, rig, call, OLD, NEW, node, host, start, runtime

RECORDS = {"intent": "intent.json", "idle": "idle.json", "proposal": "proposal.json", "decision": "decision.json",
           "container": "boot-container", "done": "initial-created-start.done", "rollback-chosen": "rollback.json"}


@pytest.fixture
def m(machine, monkeypatch, tmp_path):
    r, record, create, act, replace = machine, start.record, host.create, runtime.docker_action, host.replace
    made = []

    def hit(name):
        if r.crash == name:
            os._exit(86)

    def recorded(path, data):
        record(path, data)
        for name, file in RECORDS.items():
            if path.name == file:
                hit(name)

    def created(**kw):
        (tmp_path / "made").touch()
        cid = create(**kw)
        hit("create")
        return cid

    def acted(action, cid):
        act(action, cid)
        if action == "stop":
            hit("stop")

    def replaced(path, *args):
        replace(path, *args)
        hit(path.name)

    monkeypatch.setattr(start, "record", recorded)
    monkeypatch.setattr(host, "create", created)
    monkeypatch.setattr(host, "replace", replaced)
    monkeypatch.setattr(host, "docker", lambda *a: (NEW if (tmp_path / "made").exists() else "") if a[0] == "ps" else "fixture")
    for module in (start, runtime):
        monkeypatch.setattr(module, "docker_action", acted)
    return r


def both(r):
    return r.state(OLD), r.state(NEW)


BEFORE = ["intent", "idle", "stop", "create", "proposal"]


@pytest.mark.parametrize("point", BEFORE)
def test_prepare_killed_then_cancel_without_status(m, point):
    call(m, "prepare", crash=point)
    assert call(m, "cancel")["stage"] == "cancelled"
    assert both(m)[0] == "running" and both(m)[1] != "running"


@pytest.mark.parametrize("point", BEFORE)
def test_prepare_killed_then_continued(m, point):
    call(m, "prepare", crash=point)
    seen = call(m, "status")
    if point == "proposal":
        assert seen["stage"] == "prepared"
        plan = seen["proposal"]
    else:
        assert seen["stage"] in ("interrupted", "not-prepared")
        plan = call(m, "prepare")["proposal"]
    assert call(m, "install", plan=plan)["stage"] == "awaiting-sample"
    assert both(m) == ("exited", "running")


INSTALL = ["decision", "fixed-host.json", "fixed-host.sig", "created-start.json", "created-start.sig", "layout.json", "layout.sig", "container"]


@pytest.mark.parametrize("finish", ["resume", "rollback"])
@pytest.mark.parametrize("point", INSTALL)
def test_install_killed(m, point, finish):
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash=point)
    assert both(m) == ("exited", "created")
    assert call(m, "status")["stage"] == "incomplete"
    ended = call(m, finish, plan=plan)["stage"]
    assert (ended, both(m)) == (("awaiting-sample", ("exited", "running")) if finish == "resume" else ("rolled-back", ("running", "created")))


def test_killed_after_start_then_rebooted(m):
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash="start")
    runtime.docker_action("stop", NEW)
    assert call(m, "status")["stage"] == "incomplete"
    call(m, "resume", plan=plan, refused=True)
    assert both(m) == ("exited", "exited")
    assert call(m, "rollback", plan=plan)["stage"] == "rolled-back"
    assert both(m) == ("running", "exited")


def test_killed_after_done_then_rebooted(m):
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash="done")
    assert call(m, "status")["stage"] == "awaiting-sample"
    runtime.docker_action("stop", NEW)
    assert call(m, "status")["stage"] == "restart-required"
    call(m, "rollback", plan=plan, refused=True)
    assert call(m, "resume", plan=plan)["stage"] == "awaiting-sample"
    assert both(m) == ("exited", "running")


@pytest.mark.parametrize("point", ["rollback-chosen", "layout.json", "layout.sig", "service", "start"])
def test_rollback_killed(m, point):
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash="unit")
    call(m, "rollback", plan=plan, crash=point)
    assert call(m, "status")["stage"] == "rollback-pending"
    call(m, "resume", plan=plan, refused=True)
    assert m.state(NEW) == "created"
    assert call(m, "rollback", plan=plan)["stage"] == "rolled-back"
    assert both(m) == ("running", "created")


@pytest.mark.parametrize("point", ["decision", "start"])
def test_cancel_killed(m, point):
    plan = call(m, "prepare")["proposal"]
    call(m, "cancel", plan=plan, crash=point)
    assert call(m, "status")["stage"] == "cancel-pending"
    call(m, "install", plan=plan, refused=True)
    assert call(m, "cancel", plan=plan)["stage"] == "cancelled"
    assert both(m) == ("running", "created")


@pytest.mark.parametrize("side", ["root", "prior"])
def test_isolated_accepts_nothing(m, side):
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash="layout")
    (getattr(m, side) / "boot-isolated").touch()
    for action in ("status", "check", "cancel", "resume", "rollback", "install"):
        call(m, action, plan=plan, refused=True)
    assert both(m) == ("exited", "created")


def test_old_node_running_again(m):
    plan = call(m, "prepare")["proposal"]
    runtime.docker_action("start", OLD)
    call(m, "install", plan=plan, refused=True)
    assert both(m) == ("running", "created")
