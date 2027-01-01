"""Real Docker and systemd race controls, only in a disposable GitHub runner."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_host_boot as boot
import node_host_container as host
from node_fixed_runtime import docker_action


@pytest.fixture
def target(monkeypatch):
    assert os.environ["SV_ISOLATION_FIXTURE"] == "github-hosted" and os.geteuid() == 0
    parent = Path(__file__).resolve().parents[2]
    assert parent.parent == Path("/var/lib") and parent.name.startswith("sv-five-fleet-")
    assert not os.path.lexists(boot.UNIT_PATH)
    root = parent / ("race-" + os.urandom(8).hex())
    root.mkdir(mode=0o700)
    cid = host.docker("create", "--network", "none", "--restart=no", "--stop-timeout=1",
                      "--pull=never", "alpine:3.21", "sleep", "180")
    try:
        boot.save(root / "boot-container", cid.encode())
        boot.save(root / "boot-paused", b"maintenance")
        boot.save(boot.UNIT_PATH, boot.unit(root), 0o644)
        boot.system("daemon-reload")
        host.require_paused(root)
        yield root, cid
    finally:
        host.docker("rm", "-f", cid)
        if boot.UNIT_PATH.exists():
            assert boot.UNIT_PATH.read_bytes() == boot.unit(root)
            boot.UNIT_PATH.unlink()
        boot.system("daemon-reload")


@pytest.mark.parametrize("action", ["isolate", "retire"])
@pytest.mark.parametrize("first", ["start", "contain"])
def test_serialized_start(target, action, first, monkeypatch, capsys):
    root, cid = target
    monkeypatch.setattr(sys, "argv", ["node_host_boot.py", action, "--worker-root", str(root)])
    entered, proceed, contended = Event(), Event(), Event()
    original = fcntl.flock

    def observe_lock(fd, mode):
        try:
            return original(fd, mode)
        except BlockingIOError:
            contended.set()
            raise

    monkeypatch.setattr(fcntl, "flock", observe_lock)

    def launch(op, container):
        assert first == "start"
        entered.set()
        assert proceed.wait(15)
        docker_action(op, container)

    def start():
        host.require_paused(root)
        if first == "contain":
            entered.set()
            assert proceed.wait(30)
        host.start_paused(root, cid, launch)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(start)
        assert entered.wait(15)
        stop = pool.submit(boot.main)
        try:
            if first == "start":
                assert contended.wait(4) and not stop.done()
            else:
                stop.result(timeout=25)
        finally:
            proceed.set()
        if first == "start":
            pending.result(timeout=10)
        else:
            with pytest.raises(host.BootRefusal, match="boot-isolated|boot-retired"):
                pending.result(timeout=5)
        stop.result(timeout=30)
    assert json.loads(capsys.readouterr().out)["containerStopped"] is True
    host.stopped(cid)
    status = host.docker("inspect", "-f", "{{.State.Status}}", cid)
    assert status == ("created" if first == "contain" else "exited")


def test_busy_cannot_claim_stopped(target, monkeypatch, capsys):
    root, cid = target
    monkeypatch.setattr(sys, "argv", ["node_host_boot.py", "isolate", "--worker-root", str(root)])
    docker_action("start", cid)
    with host.boot_lock(root):
        with pytest.raises(host.BootRefusal, match="stop not confirmed"):
            boot.main()
    assert capsys.readouterr().out == ""
    assert host.docker("inspect", "-f", "{{.State.Running}}", cid) == "true"
    boot.main()
    host.stopped(cid)


@pytest.mark.parametrize("path", ["initial", "renewal"])
def test_expired_while_waiting_never_starts(target, path, monkeypatch):
    import node_created_start as created
    import node_fixed_runtime as runtime

    root, cid = target
    contended, expired = Event(), Event()
    original = fcntl.flock
    actions = []

    def observe_lock(fd, mode):
        try:
            return original(fd, mode)
        except BlockingIOError:
            contended.set()
            raise

    def check(*args):
        if expired.is_set():
            raise ValueError("approval expired")
        return {"container": cid}

    def action(op, container):
        actions.append(op)

    monkeypatch.setattr(fcntl, "flock", observe_lock)
    monkeypatch.setattr(created, "signed_document", check)
    monkeypatch.setattr(created, "docker_action", action)
    monkeypatch.setattr(runtime, "docker_action", action)
    entries = iter([dict(running=True, restarting=False), dict(running=False, status="exited")])
    monkeypatch.setattr(runtime, "inspect_target", lambda _: ({"container": cid}, next(entries)))
    monkeypatch.setattr(runtime, "journal_floor", lambda _: b"floor")
    monkeypatch.setattr(runtime, "read", lambda *_: b'{"version":4}')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with host.boot_lock(root):
            if path == "initial":
                pending = pool.submit(created.start_approved, root, check(), b"grant", b"signature")
            else:
                pending = pool.submit(runtime.restart, root, check=check)
            assert contended.wait(4)
            expired.set()
        with pytest.raises(ValueError, match="approval expired"):
            pending.result(timeout=5)
    assert actions == ([] if path == "initial" else ["stop"])
    host.stopped(cid)


def test_founding_and_replacement_projection(monkeypatch):
    """Check real, unstarted containers with the same projection as the signing endpoint."""
    from uuid import uuid4
    import node_layout_endpoint as ep

    assert os.environ["SV_ISOLATION_FIXTURE"] == "github-hosted" and os.geteuid() == 0
    parent = Path(__file__).resolve().parents[2]
    assert parent.parent == Path("/var/lib") and parent.name.startswith("sv-five-fleet-")
    base = parent / ("bind-" + os.urandom(8).hex())
    base.mkdir(mode=0o700)
    monkeypatch.setattr(ep, "LINUX", base)
    config, worker = ep.paths("node1")
    worker.mkdir(mode=0o700, parents=True)
    config.mkdir()
    state = config / "state"
    state.mkdir()
    os.chown(state, 1000, 1000)
    (state/"journal").mkdir(mode=0o700)
    os.chown(state/"journal",1000,1000)
    image = host.docker("image", "inspect", "--format", "{{.Id}}", "sv-bind-check:trial")
    q = dict(slot="node1", node="nod_"+"A"*26, tenant=str(uuid4()), epoch=str(uuid4()),
             operation=str(uuid4()), founding="1"*64, policy="2"*64, executable="3"*64, leaf="4"*64,
             image=image, expires="2099-01-01T00:00:00Z", endpoint="https://127.0.0.2:18443")
    command = ["--serve","--node",q["node"],"--tenant",q["tenant"],"--epoch",q["epoch"],
               "--state","/state/journal","--tls-cert","/config/node-cert.pem","--tls-key","/config/node-key.pem",
               "--client-ca","/config/client-ca.pem","--peer-policy","/state/peer-policy.json",
               "--public-key","/config/launch-signer.pub","--socket",ep.SOCK,"--listen","0.0.0.0:8443",
               "--profile","fixture","--image",image,"--executable","/inv-node"]
    plan = dict(address="127.0.0.2", port=18443, image=image, command=command)
    ids = []
    try:
        ids.append(host.create_founding(slot="node1", **plan))
        for first in (True, False):
            if not first:
                ids.append(host.create(name=base.name, hostname=base.name, config=config,
                                       reference=image, previous=ids[0], **plan))
            entry, gid = ep.layout.inspect_projection(ids[-1])
            assert entry["status"] == "created"
            assert all(m["BindOptions"]["Propagation"] == "rprivate" for m in entry["HostConfig"]["Mounts"])
            docs = ep.documents(q, entry, gid, ep.host.founding_objects(config))
            assert docs["host"]["container"] == ids[-1]
            from node_fixed_files import MARKER
            paths = [d/MARKER for d in (config,state,state/"journal")]
            for i,path in enumerate(paths):
                held = base/"held-marker"
                path.rename(held)
                with pytest.raises(FileNotFoundError):
                    ep.host.check_sources(docs["host"])
                assert not path.exists()
                other = paths[(i+1)%3]
                other.rename(path)
                held.rename(other)
                with pytest.raises(ValueError):
                    ep.host.check_sources(docs["host"])
                other.rename(held)
                path.rename(other)
                held.rename(path)
                original = path.read_bytes()
                path.write_bytes(bytes([original[0]^1])+original[1:])
                with pytest.raises(ValueError):
                    ep.host.check_sources(docs["host"])
                path.write_bytes(original)
                ep.host.check_sources(docs["host"])
            if first:
                with monkeypatch.context() as mp:
                    check_founding_boot(mp,worker,config,docs["host"],entry)
    finally:
        for cid in reversed(ids):
            host.docker("rm", cid)


def check_founding_boot(mp,worker,config,binding,entry):
    """Run the actual pin including certificate, floor, identity and signed completion."""
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from node_signed_layout import canonical
    from node_transition_approval import digest
    key = Ed25519PrivateKey.generate()
    trust = worker/"fixture-trust"
    trust.mkdir()
    mp.setattr(boot,"TRUST",trust)
    mp.setattr(boot,"inspect_target",lambda *a,**kw:(binding,entry))
    pub = key.public_key()
    fmt = ser.PublicFormat.SubjectPublicKeyInfo
    (trust/"operator.pub").write_bytes(pub.public_bytes(ser.Encoding.PEM,fmt))
    (trust/"operator.spki-sha256").write_text(digest(pub.public_bytes(ser.Encoding.DER,fmt)))
    (worker/"fixed-host.json").write_bytes(canonical(binding))
    grant = {k:binding[k] for k in ("node","tenant","epoch","container","expires")}
    grant.update(purpose=boot.FIRST,slot="node1",operation="00000000-0000-4000-8000-000000000001",
                 host=digest(canonical(binding)),founding="a"*64)
    raw=canonical(grant)
    (worker/"founding-start.json").write_bytes(raw)
    (worker/"founding-start.done").write_bytes(raw)
    (worker/"founding-start.sig").write_bytes(key.sign(boot.FIRST.encode()+b"\0"+raw))
    tenant,node,epoch=(binding[k] for k in ("tenant","node","epoch"))
    uri=f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}"
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(x509.Name([]))
          .public_key(pub).serial_number(1).not_valid_before(now-timedelta(minutes=1))
          .not_valid_after(now+timedelta(hours=1)).add_extension(
              x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]),False).sign(key,None))
    (config/"node-cert.pem").write_bytes(cert.public_bytes(ser.Encoding.PEM))
    policy=canonical(dict(version=1,nodeId=node,tenantId=tenant,recoveryEpoch=epoch))
    (config/"state/peer-policy.json").write_bytes(policy)
    journal=config/"state/journal"
    for name,data in ((".peer-policy",boot.expected_floor(policy)),
                      ("identity.json",canonical(dict(Tenant=tenant,Node=node,Epoch=epoch)))):
        (journal/name).write_bytes(data)
        os.chown(journal/name,1000,1000)
        (journal/name).chmod(0o600)
    from node_fixed_relocation import snapshot
    measured=snapshot(config/"state")
    assert measured["objects"]==[binding[k+"Object"] for k in ("config","state","journal")]
    assert "device" not in measured
    assert boot.pin(worker,None)[0]["node"]==node
    (journal/"identity.json").write_bytes(b"{}")
    with pytest.raises(ValueError,match="identity"):
        boot.pin(worker,None)
