"""Two independent processes, private temporary roots and throwaway signing keys."""
from contextlib import nullcontext
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_contribution_approval as auth
import node_contribution_control as cp
import node_contribution_receiver as node
import node_contribution_wire as wire


def stage():
    return dict(purpose=auth.STAGE, operation=str(uuid4()),
                scope=dict(tenant="t", epoch="e", node="n", owner="u",
                           previousRoot="/old", workerRoot="/new", contribution="c"),
                closure=dict(previous="a"*64, retirement="b"*64), channel={},
                registration=dict(registered_by_user_id="u"))


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX pipe deadlines")
def test_split_process_permit(tmp_path, monkeypatch):
    # No network, shell, service or inherited application environment.
    control = Ed25519PrivateKey.generate()
    root = tmp_path / "node"
    root.mkdir()
    (tmp_path / "control").mkdir()
    monkeypatch.chdir(tmp_path / "control")
    secret = "control-only-fixture"
    for name in ("INV_PROVISION_DSN", "INV_CONTRIBUTOR_TOKEN", "CONTROL_KEY"):
        monkeypatch.setenv(name, secret)
    public = control.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    (root/"control.pub").write_bytes(public)
    script = """
from pathlib import Path
import sys, os
sys.path.insert(0,sys.argv[1])
import node_contribution_receiver as node
import node_contribution_wire as wire
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import secrets
assert not any(k in os.environ for k in ('INV_PROVISION_DSN','INV_CONTRIBUTOR_TOKEN','CONTROL_KEY'))
public = Ed25519PublicKey.from_public_bytes(Path('control.pub').read_bytes())
key = Ed25519PrivateKey.generate()
source, sink = sys.stdin.buffer,sys.stdout.buffer
sink.write(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
session = secrets.token_hex(32)
wire.send(sink,dict(session=session))
request = wire.checked(public,'command',wire.receive(source))
assert request['session']==session and request['action']=='prepare'
stage = request['stage']['proposal']
dev = node.Device(stage,'prepare',session,source,sink,key,public)
dev.permit('stop',stage['closure']['previous'])
try:
    dev.permit('stop',stage['closure']['previous'])
except ValueError:
    pass
else:
    raise AssertionError
wire.send(sink,wire.signed(key,'result',dict(session=session,action='prepare',
    operation=stage['operation'],result=dict(stage='prepared'))))
"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    seen = []
    real_send = wire.send

    def capture(stream, doc):
        seen.append(auth.canonical(doc))
        real_send(stream, doc)

    monkeypatch.setattr(wire, "send", capture)
    with subprocess.Popen([sys.executable, "-B", "-c", script, str(Path(cp.__file__).parent)],
                          cwd=root, env={k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        key = Ed25519PublicKey.from_public_bytes(p.stdout.read(32))
        result = cp.exchange(p.stdout, p.stdin, "prepare", dict(proposal=stage()), None,
                             SimpleNamespace(public_key=lambda: key), control, lambda: int(time.time()), None)
        assert p.wait(timeout=10) == 0 and result == {"stage":"prepared"}
    assert len(seen) == 2 and all(secret.encode() not in row and b"PRIVATE KEY" not in row for row in seen)


@pytest.mark.parametrize("field", ["node", "proposal", "publication", "session", "container", "epoch", "nonce"])
def test_single_use_and_scope(field):
    key = Ed25519PrivateKey.generate()
    scope = wire.challenge_scope(stage(), "start", "target", "digest", "session")
    grant = wire.challenge(scope)
    now = grant.request["requestedAt"]
    with pytest.raises(ValueError):
        wire.issue(dict(grant.request, **{field:"changed"}), scope, key, now)
    with pytest.raises(ValueError):
        wire.issue(grant.request, scope, key, now + 20)
    reply = wire.issue(grant.request, scope, key, now)
    public = wire.Control(key.public_key())
    with pytest.raises(ValueError):
        wire.challenge(scope).consume(reply, public)
    grant.consume(reply, public)
    grant.before_stop("target")
    with pytest.raises(ValueError):
        grant.consume(reply, public)
    with pytest.raises(ValueError):
        grant.before_stop("target")


@pytest.mark.parametrize("raw", [b'{"action":"run","action":"check"}\n', b'{}', b'x'*(wire.LIMIT+1)], ids=["duplicate","truncated","oversized"])
def test_bad_frame(raw):
    with pytest.raises(ValueError):
        wire.receive(BytesIO(raw))


def test_no_control_environment(monkeypatch):
    seen = {}
    class Child:
        stdout, stdin = BytesIO(), BytesIO()
        def poll(self):
            return 0
        def wait(self, **kwargs):
            return 0

    def spawn(argv, **kwargs):
        seen.update(kwargs)
        return Child()

    monkeypatch.setattr(cp, "secure", lambda p:p)
    monkeypatch.setattr(cp.subprocess, "Popen", spawn)
    for name, val in (("SIGALRM", 14), ("alarm", lambda n:0), ("signal", lambda *a:None)):
        monkeypatch.setattr(cp.signal, name, val, raising=False)
    with cp.connect({"transport":"local"}):
        pass
    assert seen["close_fds"] and seen["env"] == dict(
        PATH="/usr/bin:/bin", HOME="/nonexistent", SSH_ORIGINAL_COMMAND="contribution-fixed")


@pytest.mark.skipif(sys.platform != "linux", reason="Linux durable locks")
def test_four_nodes_crash_owner_and_serialization(tmp_path, monkeypatch):
    import node_created_start
    for mod in (cp, cp.host, cp.history, node_created_start):
        monkeypatch.setattr(mod, "secure", lambda path:path)
    monkeypatch.setattr(cp, "TRUST", tmp_path)
    for i in range(4):
        s = stage()
        site = dict(s["scope"], node=str(i))
        s["scope"] = site
        with cp.fleet(site, s, "prepare"):
            pass  # refused by current() before delivery
        assert not list(tmp_path.rglob("pending.json"))
        with cp.fleet(site, s, "prepare") as claim:
            claim()  # process dies before recording the result
        with pytest.raises(ValueError):
            with cp.fleet(dict(site,node="other"), dict(stage(),scope=dict(site,node="other")), "prepare") as claim:
                claim()
        with cp.fleet(site, s, "status") as finish:
            finish()
        with pytest.raises((FileNotFoundError, ValueError)):
            with cp.fleet(site, s, "install"):
                pytest.fail()
    with pytest.raises(ValueError):
        with cp.fleet(dict(site,owner="other"), dict(stage(),scope=dict(site,owner="other")), "prepare") as claim:
            claim()


def test_response_loss_resume_and_isolation(tmp_path, monkeypatch):
    s = stage()
    dev = node.Device(s, "install", "session", None, None, None, None)
    plan = dict(host={"container":"new"})
    (tmp_path/"proposal.json").touch()
    monkeypatch.setattr(node, "proposal", lambda p:plan)
    monkeypatch.setattr(wire, "check_plan", lambda *a:None)
    monkeypatch.setattr(wire, "votes", lambda b:plan)
    monkeypatch.setattr(node, "record", lambda *a:None)
    monkeypatch.setattr(node, "boot_lock", lambda p:nullcontext())
    monkeypatch.setattr(node, "require_paused", lambda p:None)
    monkeypatch.setattr(node, "load", lambda p:{"action":"install"})
    starts = []

    def install(*args):
        if not (tmp_path/"decision.json").exists():
            (tmp_path/"decision.json").touch()
            raise InterruptedError()
        starts.append("start")
        (tmp_path/"initial-created-start.done").touch()

    monkeypatch.setattr(node.host, "install", install)
    monkeypatch.setattr(node, "completed", lambda *a:dict(stage="awaiting-sample"))
    def act(action):
        dev.action = action
        return node.apply(dev, tmp_path, tmp_path, dict(issuer={}, votes=[{},{}]))["stage"]
    with pytest.raises(InterruptedError):
        act("install")
    assert act("status") == "incomplete"
    with pytest.raises(ValueError):
        act("install")
    with monkeypatch.context() as m:
        import node_host_container
        m.setattr(node, "require_paused", node_host_container.require_paused)
        (tmp_path/"boot-isolated").touch()
        with pytest.raises(ValueError, match="blocked"):
            act("resume")
    assert not starts
    (tmp_path/"boot-isolated").unlink()
    act("resume")  # lose this result
    monkeypatch.setattr(node, "inspect_target", lambda p:(plan["host"], {"running":True,"restarting":False}))
    assert act("status") == "awaiting-sample"
    with pytest.raises(ValueError):
        act("resume")
    assert starts == ["start"]


@pytest.mark.parametrize("fault", ["ok", "expired", "fifth-channel", "fifth-renewing", "missing"])
def test_all_five_closures_and_first_renewal(fault):
    def raw(obj):
        return auth.canonical(obj).decode()
    manifest = dict(targetChannelVersion=2, nextNodeCertificateSHA256="pin")
    step = raw(dict(evidence=raw(dict(rotationManifest=raw(manifest)))))
    archive = dict(batchManifest="manifest", nodeFinalizations={str(i):step for i in range(5)})
    class Cursor:
        def execute(self, sql, params):
            if "closed_node_steps" in sql:
                row = dict(version=2, pin="pin", evidence=auth.digest(step.encode()))
                if params[-1] == "4" and fault == "fifth-channel":
                    row["version"] += 1
            elif "m.before_nodes" in sql:
                row = dict(before_nodes=list("0123"), added_node="4")
            elif "array_agg" in sql:
                row = dict(members=list("0124" if fault == "missing" else "0123"), fresh=fault != "expired")
            else:
                row = fault == "fifth-renewing"
            return SimpleNamespace(fetchone=lambda:row)
    with nullcontext() if fault == "ok" else pytest.raises(ValueError):
        cp.bootstrap(Cursor(), stage()["scope"], archive)
    cp.bootstrap(Cursor(), stage()["scope"], archive, restoring=True)


def test_withdrawn_registration_can_only_restore(monkeypatch):
    s = stage()
    proof = node.Channel("t", "n", "e", 1, "endpoint", "pin")
    leaf = SimpleNamespace(fingerprint=lambda _:SimpleNamespace(hex=lambda:"pin"))
    material = {}, b"", 1, s["closure"], leaf, None
    flags = []

    def registration(cur, site, contribution, *, restoring=False, **kw):
        if not restoring:
            raise ValueError("withdrawn")
        assert contribution is None
        return proof

    monkeypatch.setattr(cp.host, "registration", registration)
    monkeypatch.setattr(cp.history, "server_closure", lambda *a:flags.append("closure"))
    monkeypatch.setattr(cp, "bootstrap", lambda *a, restoring:flags.append(restoring))
    cur = SimpleNamespace(execute=lambda *a:SimpleNamespace(fetchone=lambda:{"kill_switch":True}))
    with pytest.raises(ValueError, match="withdrawn"):
        cp.current(cur, s["scope"], material, s["operation"])
    result, actual, _ = cp.current(cur, s["scope"], material, s["operation"], restoring=s)
    assert actual == proof and result["registration"] == s["registration"] and flags == ["closure", True]
    cur.execute = lambda *a:SimpleNamespace(fetchone=lambda:{"kill_switch":False})
    with pytest.raises(ValueError, match="assignments"):
        cp.current(cur, s["scope"], material, s["operation"], restoring=s)


def test_cancel_before_intent_and_lost_cancel_reply(monkeypatch, tmp_path):
    s = stage()
    dev = node.Device(s, "status", "session", None, None, None, None)
    monkeypatch.setattr(node, "require_paused", lambda p:None)
    monkeypatch.setattr(node, "inspect_target", lambda p:({"container":"a"*64},{"running":True}))
    monkeypatch.setattr(auth, "secure", lambda p:p)
    assert node.apply(dev, tmp_path, tmp_path, None)["stage"] == "not-prepared"
    dev.action = "cancel"
    result = node.apply(dev, tmp_path, tmp_path, None)
    assert result == {"stage":"cancelled"}
    (tmp_path/"restored.json").write_bytes(auth.canonical(dict(result, operation=dev.operation)))
    with pytest.raises(ValueError, match="already restored"):
        node.apply(dev, tmp_path, tmp_path, None)
    dev.action = "status"
    assert node.apply(dev, tmp_path, tmp_path, None) == result
