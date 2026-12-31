"""Isolated Linux pipe, receiver, and disposable PostgreSQL contention exercises."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import os
import sys
from types import SimpleNamespace as NS
import time
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization as fmt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import node_contribution_control as cp
import node_contribution_receiver as node
import node_contribution_wire as wire
import node_contribution_approval as auth
import node_created_start as start
import node_host_boot as boot
import node_overlap_authorization as votes
import node_host_container as container
from test_node_contribution_enrollment import pin
from test_contribution_split import stage


def certificate(key):
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "fixture")])
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
            .not_valid_after(now+timedelta(minutes=10)).sign(key, None))


@pytest.fixture
def rig(tmp_path, monkeypatch):
    for module in (node, cp, auth, votes, start, boot, container, node.host, node.history):
        monkeypatch.setattr(module, "secure", lambda p:p)
    trust, prior, root = (tmp_path/x for x in ("trust", "old", "new"))
    for path in (trust, prior, root):
        path.mkdir()
    ctl, leaf, issuer, one, two = (Ed25519PrivateKey.generate() for _ in range(5))
    a, b, person = (str(uuid4()) for _ in range(3))
    pin(trust, "operator", issuer)
    (trust/"operator.person-id").write_text(person)
    for name, key in ((a, one), (b, two)):
        pin(trust/"overlap-approvers"/name, "approver", key)
    verify = auth.verify
    monkeypatch.setattr(wire, "verify", lambda *args:verify(*args, trust))
    pub = trust/"control.pem"
    pub.write_bytes(certificate(ctl).public_bytes(fmt.Encoding.PEM))
    s = stage()
    s["scope"].update(previousRoot=str(prior), workerRoot=str(root), contribution="stc_"+"A"*26,
                      node="nod_"+"B"*26)
    s["channel"] = dict(tenant_id="t", node_id=s["scope"]["node"], recovery_epoch="e",
                        version=1, endpoint="endpoint", certificate_sha256="pin")
    raw = certificate(leaf)
    files = {"node-cert.pem":raw.public_bytes(fmt.Encoding.PEM),
             "node-key.pem":leaf.private_bytes(fmt.Encoding.PEM, fmt.PrivateFormat.PKCS8, fmt.NoEncryption())}
    s["closure"].update(material={"node-cert.pem":auth.digest(files["node-cert.pem"])},
                        journal="c"*64, attestation="d"*64)
    def sign(doc):
        return dict(proposal=doc, issuer=auth.sign(doc, issuer),
                    votes=[auth.sign(doc, one, a), auth.sign(doc, two, b)])
    old = dict(purpose="saintvision/node-fixed-host-target/v4", tenant="t", node=s["scope"]["node"], epoch="e", container="a"*64, workerRoot=str(prior))
    (prior/"fixed-host.json").write_bytes(auth.canonical(old))
    (prior/"boot-paused").write_bytes(b"maintenance")
    (prior/"boot-container").write_text(old["container"])
    monkeypatch.setattr(boot, "UNIT_PATH", tmp_path/"service")
    boot.UNIT_PATH.write_bytes(boot.unit(prior))
    monkeypatch.setattr(node, "read", lambda old, name:files[name])
    monkeypatch.setattr(node, "require_paused", lambda p:None)
    monkeypatch.setattr(node.host, "require_paused", lambda p:None)
    running = {old["container"]:True, "e"*64:False}
    new = dict(old, container="e"*64, workerRoot=str(root), layout="new")
    def inspect(folder):
        binding = old if folder == prior else new
        on = running[binding["container"]]
        return binding, dict(running=on, restarting=False, status="running" if on else "exited")
    def stopped(cid):
        assert not running[cid]
    for mod in (node, node.host):
        monkeypatch.setattr(mod, "inspect_target", inspect)
        monkeypatch.setattr(mod, "stopped", stopped)
    def prepared():
        running[old["container"]] = False
        (root/"idle.json").write_bytes(auth.canonical(old))
        layout = dict(purpose="saintvision/node-nonroot-bind-layout/v1")
        new["layout"] = auth.digest(auth.canonical(layout))
        grant = dict(previous=old["container"], container=new["container"], operation=s["operation"],
                     purpose="saintvision/fixed-created-start/v2", host=auth.digest(auth.canonical(new)), expires="x")
        plan = dict(purpose=auth.PURPOSE, operation=s["operation"], previousHost=old, host=new, layout=layout,
                    previousRoot=str(prior), stage=auth.digest(auth.canonical(s)), history=s["closure"],
                    channel=s["channel"], registration=s["registration"], start=grant)
        (root/"proposal.json").write_bytes(auth.canonical(plan))
        return plan
    return NS(root=root, prior=prior, old=old, ctl=ctl, cert=raw, leaf=leaf, running=running,
              site=dict(s["scope"],controlCertificate=str(pub)), stage=sign(s), prepare=prepared, sign=sign)


def request(rig, monkeypatch, *, action="status", session="a"*64, extra=None, payload=None):
    monkeypatch.setattr(node.secrets, "token_hex", lambda _: "a"*64)
    req = dict(session=session, action=action, stage=rig.stage, bundle=payload)
    req.update(extra or {})
    source, sink = BytesIO(), BytesIO()
    wire.send(source, wire.signed(rig.ctl, "command", req))
    source.seek(0)
    node.serve(rig.site, source, sink)
    sink.seek(0)
    wire.receive(sink)
    return wire.checked(rig.cert.public_key(), "result", wire.receive(sink))["result"]


@pytest.mark.parametrize("change", ["node","epoch","workerRoot","contribution","session","extra","vote","unit"])
def test_reject_before_record(rig, monkeypatch, change):
    opts = {}
    if change == "session":
        opts["session"] = "b"*64
    elif change == "extra":
        opts["extra"] = {"shell":"invalid"}
    elif change == "vote":
        rig.stage["votes"] *= 2
    elif change == "unit":
        boot.UNIT_PATH.unlink()
    elif change == "workerRoot":
        rig.site[change] = str(rig.root.parent)
    else:
        rig.site[change] += "A"
    with pytest.raises((FileNotFoundError, ValueError)):
        request(rig, monkeypatch, **opts)
    assert not (rig.root/"contribution-stage.json").exists()


def test_serve_and_rotation_collision(rig, monkeypatch):
    with node.exclusive(rig.prior/"leaf-rotation.lock"), pytest.raises((BlockingIOError, ValueError)):
        request(rig, monkeypatch)
    with node.host.exclusive(rig.root), pytest.raises(BlockingIOError):
        request(rig, monkeypatch)
    assert request(rig, monkeypatch)["stage"] == "not-prepared"
    for folder in (rig.prior, rig.root):
        mark = folder/"boot-isolated"
        mark.touch()
        for action in ("status","check","cancel"):
            with pytest.raises(ValueError, match="blocked"):
                request(rig, monkeypatch, action=action)
        mark.unlink()


def test_lost_prepare_cancel_through_serve_and_exchange(rig, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    plan = rig.prepare()
    captured = []
    send = wire.send
    def capture(stream, doc):
        captured.append(auth.canonical(doc))
        send(stream, doc)
    monkeypatch.setattr(wire, "send", capture)
    monkeypatch.setenv("INV_CONTRIBUTOR_TOKEN", "private-contributor-fixture")
    monkeypatch.setenv("INV_PROVISION_DSN", "private-provision-fixture")
    monkeypatch.setattr(node.history, "revalidate", lambda *a, **k:None)
    monkeypatch.setattr(container, "require_paused", lambda p:None)
    import node_fixed_runtime
    def docker(action, cid):
        assert action == "start" and cid == rig.old["container"] and not rig.running["e"*64]
        rig.running[cid] = True
    monkeypatch.setattr(node_fixed_runtime, "docker_action", docker)
    with pytest.raises(ValueError):
        request(rig, monkeypatch, action="cancel")
    assert request(rig, monkeypatch)["stage"] == "cancel-pending"
    r1,w1 = os.pipe()
    r2,w2 = os.pipe()
    with os.fdopen(r1,"rb") as a, os.fdopen(w1,"wb") as b, os.fdopen(r2,"rb") as c, os.fdopen(w2,"wb") as d:
        with ThreadPoolExecutor(1) as pool:
            def respond():
                with d:
                    node.serve(rig.site, a, d)
            task = pool.submit(respond)
            answer = cp.exchange(c, b, "cancel", rig.stage, None, rig.cert, rig.ctl, lambda:int(time.time()), None)
            task.result(timeout=5)
    assert answer == {"stage":"cancelled"} and rig.running[rig.old["container"]]
    assert request(rig, monkeypatch) == answer
    assert not rig.running[plan["host"]["container"]]
    for k in (rig.ctl, rig.leaf):
        raw = k.private_bytes(fmt.Encoding.Raw, fmt.PrivateFormat.Raw, fmt.NoEncryption())
        assert all(raw not in row and raw.hex().encode() not in row for row in captured)
    files = [p.read_bytes() for p in rig.root.iterdir() if p.is_file()]
    for row in captured + files:
        assert not any(secret in row for secret in (b"private-contributor-fixture", b"private-provision-fixture",
                                                   b"PRIVATE KEY", b"batchManifest"))


def test_done_after_power_loss(rig, monkeypatch):
    plan = rig.prepare()
    signed = rig.sign(plan)
    for name, doc in (("issuer", signed["issuer"]), ("vote1", signed["votes"][0]), ("vote2", signed["votes"][1])):
        (rig.root/(name+".json")).write_bytes(auth.canonical(doc))
    node.host.decision(rig.root, plan, "install")
    body = auth.canonical({k:v for k,v in plan["start"].items() if k!="expires"})
    for name in ("initial-created-start.json", "initial-created-start.done"):
        (rig.root/name).write_bytes(body)
    monkeypatch.setattr(auth, "verify", wire.verify)
    assert request(rig, monkeypatch)["stage"] == "restart-required"
    with pytest.raises(ValueError, match="completed"):
        request(rig, monkeypatch, action="install", payload=signed)


def test_deadline_and_wrong_signature(rig):
    r,w = os.pipe()
    with os.fdopen(r,"rb") as src, os.fdopen(w,"wb") as sink:
        sink.write(b"{")
        sink.flush()
        with pytest.raises(TimeoutError):
            node.bounded_reply(src, .05)
    for key, session, error in ((rig.ctl, "a", InvalidSignature), (rig.leaf, "b", ValueError)):
        source = BytesIO()
        wire.send(source, {"session":"a"*64})
        wire.send(source, wire.signed(key, "result", dict(session=session*64, action="status",
                  operation=rig.stage["proposal"]["operation"],result={})))
        source.seek(0)
        with pytest.raises(error):
            cp.exchange(source, BytesIO(), "status", rig.stage, None, rig.cert, rig.ctl, lambda:0, None)


def test_delayed_transport_does_not_hold_fleet_locks(rig, monkeypatch, tmp_path):
    import psycopg
    import json
    if os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or not os.getenv("PG_CLUSTER_CONF_ROOT"):
        pytest.skip("ephemeral pg_virtualenv only")
    # pg_virtualenv starts an empty throwaway cluster. Test actual controller
    # transaction boundaries with independent writers, not a mocked connection.
    root = tmp_path / "control"
    root.mkdir()
    site = dict(rig.stage["proposal"]["scope"], controlKey="private", transport="local")
    (root/"site").write_text(json.dumps(site))
    (root/"retirement.json").write_bytes(b"private")
    monkeypatch.setattr(cp, "TRUST", tmp_path/"trust")
    monkeypatch.setattr(cp, "bundle", lambda *args:rig.stage)
    monkeypatch.setattr(cp, "credentials", lambda *args:(rig.cert,rig.ctl))
    with psycopg.connect(autocommit=True) as db, psycopg.connect(autocommit=True) as other:
        db.execute("CREATE TABLE split_fixture (id text primary key, value int)")
        db.execute("INSERT INTO split_fixture VALUES ('heartbeat',0), ('renewal',0), ('isolation',0)")
        other.execute("SET lock_timeout='300ms'")
        def current(cur, *args, **kwargs):
            cur.execute("SELECT * FROM split_fixture FOR SHARE")
            cur.execute("SELECT pg_advisory_xact_lock(177116)")
            return rig.stage["proposal"], None, None
        monkeypatch.setattr(cp, "current", current)
        @contextmanager
        def connect(_):
            with other.transaction():
                assert other.execute("SELECT pg_try_advisory_xact_lock(177116)").fetchone() == (True,)
                assert other.execute("UPDATE split_fixture SET value=value+1").rowcount == 3
            yield None,None
        monkeypatch.setattr(cp, "connect", connect)
        monkeypatch.setattr(cp, "exchange", lambda *args:dict(stage="not-prepared"))
        args = NS(site=root/"site", root=root, action="status")
        assert cp.execute_control(db, args) == dict(stage="not-prepared")
        assert other.execute("SELECT sum(value) FROM split_fixture").fetchone() == (3,)


@pytest.mark.parametrize("kind", ["duplicate", "wrong-stage", "changed", "issuer"])
def test_approval_substitution(rig, monkeypatch, kind):
    plan = rig.prepare()
    if kind == "duplicate":
        rig.stage["votes"] = [rig.stage["votes"][0]]*2
    if kind == "wrong-stage":
        rig.stage = rig.sign(plan)
    if kind == "changed":
        rig.stage["proposal"]["channel"]["version"] += 1
    if kind == "issuer":
        rig.stage["issuer"] = rig.sign(plan)["issuer"]
    with pytest.raises((ValueError, InvalidSignature)):
        request(rig, monkeypatch)
    assert not (rig.root/"contribution-stage.json").exists()


def test_renewal_signature_and_delayed_container_start(rig, monkeypatch):
    import node_renewal_stop as renewal
    scope = wire.challenge_scope(rig.stage["proposal"], "stop", "a"*64, "b"*64, "c"*64)
    grant = wire.challenge(scope)
    now = grant.request["requestedAt"]
    reply = wire.issue(grant.request, scope, rig.ctl, now)
    wrong = deepcopy(reply)
    wrong["signature"] = rig.ctl.sign(renewal.DOMAIN+auth.canonical(reply["body"])).hex()
    with pytest.raises(ValueError):
        grant.consume(wrong, wire.Control(rig.ctl.public_key()))
    grant = wire.challenge(scope)
    grant.consume(wire.issue(grant.request, scope, rig.ctl, now), wire.Control(rig.ctl.public_key()))
    monkeypatch.setattr(renewal.time, "monotonic", lambda:grant.started+renewal.TTL)
    with pytest.raises(ValueError):
        grant.before_stop("a"*64)
