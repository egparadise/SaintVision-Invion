"""Disposable Linux host double. Real receiver, installation, start and restore."""
from datetime import datetime, timedelta, timezone
import os
import signal
import sys
import time
import traceback

import pytest
from cryptography.hazmat.primitives import hashes

from contribution_split_live import rig, cp, auth, node, wire, boot, container, start
import node_fixed_runtime as runtime
import node_fixed_files as files
import node_fixed_backup as backup
import node_signed_layout as layout

host = node.host
OLD, NEW = "a"*64, "b"*64


@pytest.fixture
def machine(rig, tmp_path, monkeypatch):
    assert os.geteuid() == 0 and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
    assert tmp_path.is_relative_to("/root")
    r = rig
    control = r.stage["proposal"]
    control["channel"].update(certificate_sha256=r.cert.fingerprint(hashes.SHA256()).hex(),
                              endpoint="https://127.0.0.1:10443")
    control["registration"].update(version=1, contribution_id=r.site["contribution"])
    r.stage = r.sign(control)
    r.source = tmp_path/"storage"/r.site["contribution"]
    r.source.mkdir(parents=True)
    config = tmp_path/"config"
    state = config/"state"
    (state/"journal").mkdir(parents=True)
    target = config/"transition-layout"
    target.mkdir()
    original = dict(purpose=layout.PURPOSE, socket={}, image="fixture", node=r.site["node"], tenant="t", epoch="e")
    (target/"layout.json").write_bytes(auth.canonical(original))
    (target/"layout.sig").write_bytes(b"old signature")
    r.old.update(configSource=str(config), stateSource=str(state), configObject=1, stateObject=1,
                 generation=1, layout=auth.digest(auth.canonical(original)),
                 expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    (r.prior/"fixed-host.json").write_bytes(auth.canonical(r.old))
    for m in (host, start):
        monkeypatch.setattr(m, "TRUST", tmp_path/"trust")
    monkeypatch.setattr(backup, "secure", lambda p:p)
    monkeypatch.setattr(auth, "verify", wire.verify)
    monkeypatch.setattr(host, "SOURCE", r.source.parent)
    monkeypatch.setattr(layout, "STORAGE_BASE", r.source.parent)
    monkeypatch.setattr(host, "object_id", lambda *a:1)
    monkeypatch.setattr(host, "validate", lambda *a, **kw:None)
    monkeypatch.setattr(runtime, "require_idle_adoption", lambda *a:None)
    monkeypatch.setattr(node.Device, "device_history", lambda *a, **kw:
                        {k:control["closure"][k] for k in ("attestation","journal","retirement")})
    monkeypatch.setattr(host, "docker", lambda *a:"" if a[0]=="ps" else "fixture")
    monkeypatch.setattr(host, "create", lambda **kw:NEW)
    monkeypatch.setattr(files, "publish_storage_policy", lambda *a:None)
    monkeypatch.setattr(start, "initial_storage_floor", lambda *a:(".storage-fixture", "test"))
    monkeypatch.setattr(start, "expected_floor", lambda *a:b"floor")
    monkeypatch.setattr(start, "journal_floor", lambda *a:b"floor")
    monkeypatch.setattr(start, "preserved_after_start", lambda *a, **kw:None)
    monkeypatch.setattr(start, "wait_for_published_floor", lambda *a:None)
    policy = auth.canonical(dict(version=1))
    monkeypatch.setattr(start, "observe", lambda *a:dict(peerPolicyVersion=1, peerPolicySHA256=auth.digest(policy)))
    monkeypatch.setattr(container, "check_policy", lambda *a:None)
    monkeypatch.setattr(container, "require_paused", lambda *a:None)
    monkeypatch.setattr(boot, "system", lambda *a:None)
    monkeypatch.setattr(boot, "verify_disabled", lambda:None)

    def read(binding, name):
        return node.read(binding, name) if name == "node-cert.pem" else policy

    def state_of(cid):
        return (tmp_path/cid).read_text()
    (tmp_path/OLD).write_text("running")
    (tmp_path/NEW).write_text("created")
    r.state = state_of
    r.crash = None

    def hit(name):
        if r.crash == name:
            os._exit(86)  # no finally, no application cleanup in this fixture child

    def docker(action, cid):
        if action == "start":
            assert state_of(NEW if cid==OLD else OLD) != "running"
            (tmp_path/cid).write_text("running")
            hit("start")
        else:
            assert action == "stop"
            (tmp_path/cid).write_text("exited")

    def projection(cid):
        args = ["--serve"] + (["--storage-policy","/config/storage-by-cert"] if cid == NEW else [])
        status = state_of(cid)
        return dict(Id=cid, Image="fixture", Config=dict(Cmd=args), Args=args, HostConfig={},
                    Mounts=[dict(Destination="/state", Type="bind", Source=str(state), RW=True)],
                    status=status, running=status=="running", restartCount=0, restarting=False), None

    def inspect(root):
        binding = auth.load(root/"fixed-host.json")
        return binding, projection(binding["container"])[0]

    def stopped(cid):
        assert state_of(cid) in ("created","exited")

    for m in (node, host, start):
        monkeypatch.setattr(m, "inspect_target", inspect)
    for m in (node, host, container, boot):
        monkeypatch.setattr(m, "stopped", stopped)
    for m in (host, start):
        monkeypatch.setattr(m, "inspect_projection", projection)
        monkeypatch.setattr(m, "snapshot", lambda *a, **kw:{"journal":"fixture"})
        monkeypatch.setattr(m, "read", read)
    for m in (start, runtime, boot):
        monkeypatch.setattr(m, "docker_action", docker)
    replace = host.replace
    def interrupt(path, value, *args):
        replace(path, value, *args)
        if path == target/"layout.json":
            hit("layout")
        if path == boot.UNIT_PATH:
            hit("unit")
    monkeypatch.setattr(host, "replace", interrupt)
    return r


def call(r, action, *, plan=None, crash=None, at_permit=None, refused=False):
    """Use an actual receiver process and one-shot signed exchange for every call."""
    r1,w1 = os.pipe()
    r2,w2 = os.pipe()
    child = os.fork()
    if not child:
        os.close(w1)
        os.close(r2)
        signal.alarm(12)
        r.crash = crash
        try:
            with os.fdopen(r1,"rb") as source, os.fdopen(w2,"wb") as sink:
                node.serve(r.site, source, sink)
        except Exception:
            if not refused:
                traceback.print_exc()
            os._exit(2)
        os._exit(0)
    os.close(r1)
    os.close(w2)
    def now():
        if at_permit:
            at_permit()
        return int(time.time())
    try:
        with os.fdopen(r2,"rb") as source, os.fdopen(w1,"wb") as sink:
            approval = r.sign(plan) if action in ("install","rollback","resume") else None
            answer = cp.exchange(source, sink, action, r.stage, approval, r.cert, r.ctl, now, plan)
    except ValueError:
        if not (crash or refused):
            raise
        answer = None
    finally:
        code = os.waitstatus_to_exitcode(os.waitpid(child,0)[1])
        assert code == (86 if crash else 2 if refused else 0)
    return answer


@pytest.mark.parametrize("point", ["layout", "unit", "start"])
def test_resume_after_crash(machine, point):
    m = machine
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash=point)
    assert call(m, "status")["stage"] == "incomplete"
    assert call(m, "resume", plan=plan)["stage"] == "awaiting-sample"
    assert (m.state(OLD), m.state(NEW)) == ("exited","running")
    call(m, "install", plan=plan, refused=True)


def test_rollback_after_crash(machine):
    m = machine
    plan = call(m, "prepare")["proposal"]
    call(m, "install", plan=plan, crash="unit")
    assert call(m, "status")["stage"] == "incomplete"
    call(m, "rollback", plan=plan, crash="layout")
    assert call(m, "status")["stage"] == "rollback-pending"
    assert call(m, "rollback", plan=plan)["stage"] == "rolled-back"
    assert m.state(OLD)=="running" and m.state(NEW)!="running"


@pytest.mark.parametrize("action", ["prepare","install"])
@pytest.mark.parametrize("kind", ["inode","symlink"])
def test_exchange_mount_during_permit(machine, action, kind):
    m = machine
    plan = call(m,"prepare")["proposal"] if action=="install" else None
    def change():
        previous = m.source.with_name("preserved")
        m.source.rename(previous)
        if kind == "inode":
            m.source.mkdir()
        else:
            m.source.symlink_to(previous)
    call(m, action, plan=plan, at_permit=change, refused=True)
    assert m.state(OLD) == ("running" if action=="prepare" else "exited")
    assert m.state(NEW)=="created"


def test_isolate_during_unanswered_start(machine):
    m = machine
    plan = call(m,"prepare")["proposal"]
    def isolate():
        pid = os.fork()
        if not pid:
            sys.argv = ["node_host_boot.py","isolate","--worker-root",str(m.root)]
            try:
                boot.main()
            except Exception:
                traceback.print_exc()
                os._exit(3)
            os._exit(0)
        assert os.waitstatus_to_exitcode(os.waitpid(pid,0)[1])==0
        raise ValueError("isolation took priority")
    call(m,"install",plan=plan,at_permit=isolate,refused=True)
    assert (m.root/"boot-isolated").exists()
    assert m.state(NEW)=="exited" and m.state(OLD)=="exited"
    call(m,"resume",plan=plan,refused=True)


def test_power_loss_between_unpause_and_enable(machine):
    m = machine
    plan = call(m, "prepare")["proposal"]
    assert call(m, "install", plan=plan)["stage"] == "awaiting-sample"
    assert call(m, "check", plan=plan)["stage"] == "awaiting-sample"
    original = sys.argv
    try:
        sys.argv = ["node_host_boot.py", "unpause", "--worker-root", str(m.root)]
        boot.main()
    finally:
        sys.argv = original
    assert not (m.root/"boot-paused").exists()
    runtime.docker_action("stop", NEW)
    assert (m.state(OLD),m.state(NEW)) == ("exited","exited")
    assert call(m, "status")["stage"] == "restart-required"
    assert call(m, "resume", plan=plan)["stage"] == "awaiting-sample"
    assert (m.root/"boot-paused").read_bytes() == b"maintenance"
    assert (m.state(OLD),m.state(NEW)) == ("exited","running")
