"""Synthetic certificates, no live keys, hardware or network."""
from base64 import b64encode
from datetime import timedelta
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("tools", "deploy/lan", "contracts/proposed/fleet5-node-ca-r3")]
from rehearse import authority
import lan_pki
import node_offline_renewal as r
import node_bootstrap_issuance as boot
import node_bootstrap_windows as windows
import node_issuance_authority as auth
import node_overlap_authorization as votes
import node_requester_identity as requesters


def public(folder, role):
    folder.mkdir(exist_ok=True, parents=True)
    key = Ed25519PrivateKey.generate()
    (folder / (role+".pub")).write_bytes(key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    (folder / (role+".spki-sha256")).write_text(r.pin(key.public_key()))
    return key


def packet(b, cp):
    b["serials"] = r.serials(b)
    return r.canonical(dict(request=b, source=r.sign(r.SOURCE, b, cp)))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    for mod in (boot, windows, auth, votes, requesters, r):
        monkeypatch.setattr(mod, "secure", lambda p: p if p.is_relative_to(tmp_path) else pytest.fail())
    monkeypatch.setattr(auth, "public_key", auth.linux_public_key)
    root = authority("root", 30)
    issuer = authority("issuer", 14, root)
    ca = r.pem(issuer[1])+r.pem(root[1])
    cp = Ed25519PrivateKey.generate()
    t = r.now().replace(microsecond=0)
    b = dict(tenant=str(uuid4()), epoch=str(uuid4()), operation=str(uuid4()), purpose=r.PURPOSE,
             approvalMode=r.ONE, approvalModeVersion=1, requester=None, caDigest=r.digest(ca),
             created=r.stamp(t-timedelta(minutes=2)), expires=r.stamp(t+timedelta(hours=1)),
             leafSeconds=172800, overlapSeconds=3600, safetyHours=48, nodes={})
    def current(key, slot, address=None):
        uri = r.identity(b, slot)[0][0].value
        return r.pem(lan_pki.issue(*issuer, key.public_key(), uri, address=address,
                                   valid_for=timedelta(hours=24))).decode()
    b["control"] = current(cp, "CP")
    for i in range(1, 6):
        slot = "nod_"+str(i)*26
        key = Ed25519PrivateKey.generate()
        csr = x509.CertificateSigningRequestBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, slot)]))
        row = b["nodes"][slot] = dict(channel=1, address=f"10.0.0.{i}", policy="d"*64, policyVersion=1,
                                      csr=b64encode(csr.sign(key, None).public_bytes(ser.Encoding.PEM)).decode())
        row["current"] = current(key, slot, row["address"])
    raw = packet(b, cp)
    owner = public(tmp_path/"issuance", "bootstrap")
    home = tmp_path/"issuance"/"regular"/b["tenant"]
    home.mkdir(parents=True)
    (home/"ca.pem").write_bytes(ca)
    (home/"current.sha256").write_text(r.inventory(b))
    ack = r.confirmation(b, raw, t)
    proof = r.canonical(dict(confirmation=ack, signature=r.sign(r.CONFIRM, ack, owner)))
    monkeypatch.setattr(r, "unlock", lambda p: issuer[0] if p == "issuer" else pytest.fail())
    return tmp_path, b, raw, proof, ca, cp, home


def test_exact_replay_and_no_relabel(sample):
    trust, b, raw, proof, ca, cp, home = sample
    response = r.authorize(trust, raw, proof, "issuer")
    assert r.authorize(trust, raw, proof, None) == response
    b["operation"] = str(uuid4())
    other = packet(b, cp)
    result = r.parse(response)
    result["requestHash"] = r.digest(other)
    with pytest.raises(ValueError):
        r.check_result(other, r.canonical(result), ca, r.now())
    for key in ("CP", *b["nodes"]):
        result = r.parse(response)
        del result["leaves"][key]
        with pytest.raises(ValueError):
            r.check_result(raw, r.canonical(result), ca, r.now())


@pytest.mark.parametrize("case", ["early", "signature", "serial", "generation", "missing", "mode", "duration",
                                  "expired", "chain", "csr", "purpose", "version", "pin"])
def test_refuse_before_unlock(sample, case):
    trust, b, raw, proof, ca, cp, home = sample
    first, second = list(b["nodes"])[:2]
    if case == "early":
        ack = r.parse(proof)
        ack["confirmation"]["confirmedAt"] = b["created"]
        proof = r.canonical(ack)
    elif case == "signature":
        proof = r.canonical(dict(r.parse(proof), signature=r.sign(boot.DOMAIN, b, cp)))
    elif case == "serial":
        b["serials"][first] = b["serials"][second]
        raw = r.canonical(dict(request=b, source=r.sign(r.SOURCE, b, cp)))
    else:
        if case == "generation": b["epoch"] = str(uuid4())
        if case == "missing": del b["nodes"][first]
        if case == "mode": b.update(approvalMode=r.TWO, requester=str(uuid4()))
        if case == "duration": b["leafSeconds"] = 518401
        if case == "expired": b["expires"] = b["created"]
        if case == "chain": b["caDigest"] = "a"*64
        if case == "csr": b["nodes"][first]["csr"] = b["nodes"][second]["csr"]
        if case == "purpose": b["purpose"] = auth.PLAN
        if case == "version": b["approvalModeVersion"] += 1
        if case == "pin": (home/"current.sha256").write_text("a"*64)
        raw = packet(b, cp)
    with pytest.raises((ValueError, InvalidSignature)):
        r.authorize(trust, raw, proof, None)
    assert not list(home.glob("issue-*"))


def test_interrupted_spent(sample, monkeypatch):
    trust, b, raw, proof, ca, cp, home = sample
    monkeypatch.setattr(r, "issue", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        r.authorize(trust, raw, proof, "issuer")
    with pytest.raises(ValueError, match="incomplete"):
        r.authorize(trust, raw, proof, None)


def test_publication_requires_unexpired_request_and_both_generations(sample, monkeypatch):
    import node_renewal_exchange as host
    trust, b, raw, proof, ca, cp, home = sample
    response = r.authorize(trust, raw, proof, "issuer")
    at = r.now()
    _, _, previous = r.validate(raw, ca, at)
    _, leaves = r.check_result(raw, response, ca, at)
    ctx = dict(request=b, previous=previous, leaves=leaves)
    manifest = dict(overlapExpiresAt=r.stamp(at+timedelta(hours=1)))
    host.publication_window(ctx, manifest)
    with monkeypatch.context() as patch:
        patch.setattr(host, "now", lambda: r.utc(b["expires"]))
        with pytest.raises(ValueError, match="expired before publication"):
            host.publication_window(ctx, manifest)
    for group in (previous, leaves):
        with monkeypatch.context() as patch:
            from types import SimpleNamespace
            patch.setitem(group, "CP", SimpleNamespace(not_valid_before_utc=at, not_valid_after_utc=at+timedelta(minutes=30)))
            with pytest.raises(ValueError, match="no longer covered"):
                host.publication_window(ctx, manifest)


def test_reserved_serial_blocks_whole_request(sample):
    trust, b, raw, proof, ca, cp, home = sample
    issuer = r.chain(ca, r.now())
    marker = home / ("serial-"+r.pin(issuer.public_key())+"-"+b["serials"]["CP"])
    marker.write_bytes(b"reserved")
    with pytest.raises(FileExistsError):
        r.authorize(trust, raw, proof, None)
    assert not list(home.glob("*.result"))


def test_confirmation_wait_and_single_use(sample, monkeypatch):
    from types import SimpleNamespace
    trust, b, raw, _, ca, cp, home = sample
    owner = public(trust/"issuance", "bootstrap")
    monkeypatch.setattr(r, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True)))
    waits = []
    answers = iter(["wrong", r.digest(raw)])
    def reply(prompt):
        assert waits in ([60, 0.05, 0.05], [60, 0.05, 0.05, 60])
        return next(answers)
    monkeypatch.setattr(r, "input", reply, raising=False)
    monkeypatch.setattr(r, "unlock", lambda _: owner)
    # Even a tiny shortfall at a Windows tick boundary needs another wait.
    ticks = iter([0, 59, 59.99999999999994, 60.04, 100, 160])
    monkeypatch.setattr(r, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=waits.append))
    with pytest.raises(ValueError, match="not confirmed"):
        r.confirm(trust, raw, None)
    assert waits == [60, 0.05, 0.05] and not list(home.glob("confirm-*"))
    proof = r.confirm(trust, raw, None)
    assert waits == [60, 0.05, 0.05, 60]
    assert (home/("confirm-"+b["operation"]+".ack")).read_bytes() == proof
    with pytest.raises(ValueError, match="already confirmed"):
        r.confirm(trust, raw, None)


def test_independent_two(sample):
    trust, b, raw, proof, ca, cp, home = sample
    b.update(approvalMode=r.TWO, requester=str(uuid4()), approvalModeVersion=0)
    (home/"current.sha256").write_text(r.inventory(b))
    raw = packet(b, cp)
    requester = public(trust/"requesters"/b["requester"], "requester")
    evidence = dict(requester=requester.sign(requesters.request_message(r.PURPOSE, raw)).hex(), approvals={})
    for _ in range(2):
        person = str(uuid4())
        folder = trust/"overlap-approvers"/person
        voter = public(folder, "approver")
        (folder/"custody").write_text("offline-independent")
        with pytest.raises(ValueError):
            r.authorize(trust, raw, r.canonical(evidence), None)
        evidence["approvals"][person] = voter.sign(r.PURPOSE.encode()+b"/approve\0"+raw).hex()
    result = r.authorize(trust, raw, r.canonical(evidence), "issuer")
    assert len(r.check_result(raw, result, ca, r.now())[1]) == 6


@pytest.mark.parametrize("missing", [2, 5])
def test_relay_approved_renewal_after_closed_departure(sample, monkeypatch, missing):
    """Real CP, operator and issuer signatures. Only DB and transport are simulated."""
    from types import SimpleNamespace
    import renewal_roster as roster
    import renewal_relay as relay
    import node_authority as mode
    import node_renewal_survivors as history
    import pc5_manager

    trust, b, _, _, ca, cp, home = sample
    monkeypatch.setattr(roster, "TRUST", trust)
    monkeypatch.setattr(roster, "secure", lambda p: p)
    (trust/"ca.pem").write_bytes(ca)
    owner = public(trust/"issuance", "bootstrap")
    ids = dict(zip(relay.SLOTS, b["nodes"]))
    cfg = dict(nodes=ids, hosts={s:s for s in relay.SLOTS[:-1]}, managerImage="test")
    removed = ids[f"node{missing}"]
    state = dict(tenantId=b["tenant"], epoch=b["epoch"])
    records = {}
    pilot = SimpleNamespace(configured_nodes=lambda st: [
        dict(nodeId=n, credentialRevoked=n in records) for n in ids.values()])
    monkeypatch.setattr(history, "history", lambda *a: records)
    monkeypatch.setattr(history, "validate_inventory", lambda *a: set(ids.values())-set(records))
    monkeypatch.setattr(mode, "lock_mode", lambda *a: (r.ONE, 1))
    monkeypatch.setattr(relay, "ssh", lambda site: [site])
    monkeypatch.setattr(pc5_manager, "manager", lambda cfg: ["manager"])
    monkeypatch.setattr(relay, "phase", lambda cmds, role, *a: b"verified" if role=="check" else b"restarting")
    for count in (5, 4):
        if count == 4:
            del b["nodes"][removed]
            records[removed] = ({}, "sha", None)
            b["operation"] = str(uuid4())
            if missing == 5:
                monkeypatch.setattr(pc5_manager, "manager", lambda cfg: pytest.fail("retired manager"))
        b["expires"] = r.stamp(r.now().replace(microsecond=0)+timedelta(minutes=5))
        for row in b["nodes"].values():
            row["policy"] = r.digest(b"policy")
        raw = packet(b, cp)
        ack = r.confirmation(b, raw, r.now().replace(microsecond=0))
        proof = r.canonical(dict(confirmation=ack, signature=r.sign(r.CONFIRM, ack, owner)))
        (home/"current.sha256").write_text(r.inventory(b))
        response = r.authorize(trust, raw, proof, "issuer")
        _, _, old = r.validate(raw, ca, r.now())
        _, leaves = r.check_result(raw, response, ca, r.now())
        folder = trust/"issuance"/"exchange"/str(uuid4())
        folder.mkdir(parents=True)
        (trust/("renewal-"+b["operation"]+".request")).write_bytes(raw)
        for filename, data in zip(("request", "approval", "response"), (raw, proof, response)):
            (folder/(filename+".json")).write_bytes(data)
        t = r.now().replace(microsecond=0)
        manifest = dict(batchId=r.digest(r.canonical([r.PURPOSE, r.digest(raw), r.digest(response)]))[:32],
                        nodes=[dict(nodeId=n) for n in b["nodes"]], tenantId=b["tenant"], recoveryEpoch=b["epoch"],
                        currentControlCertificateSHA256=r.fingerprint(old["CP"]), createdAt=r.stamp(t),
                        overlapExpiresAt=r.stamp(t+timedelta(seconds=b["overlapSeconds"])))
        bundles = {n: (b"", dict(currentPeerPolicyVersion=1, currentChannelVersion=1,
                                currentNodeCertificateSHA256=r.fingerprint(old[n])),
                       {"ca.pem":ca, "previous-peer-policy.json":b"policy", "control-cert.pem":r.pem(leaves["CP"]),
                        "node-cert.pem":r.pem(leaves[n])}) for n in b["nodes"]}
        approved = roster.verify_packet(trust, manifest, bundles, "prepared")
        (folder/"approval.json").write_bytes(r.canonical(dict(r.parse(proof), signature="wrong")))
        with pytest.raises((ValueError, InvalidSignature)):
            roster.verify_packet(trust, manifest, bundles, "prepared")
        (folder/"approval.json").write_bytes(proof)
        from node_renewal_stop import TTL
        end = r.utc(manifest["overlapExpiresAt"])
        with monkeypatch.context() as clock:
            clock.setattr(r, "now", lambda: end-timedelta(seconds=TTL+1))
            assert r.now() > r.utc(b["expires"])
            for phase in ("staging", "staged", "switched"):
                assert roster.verify_packet(trust, manifest, bundles, phase) == approved
            clock.setattr(r, "now", lambda: end-timedelta(seconds=TTL))
            with pytest.raises(ValueError, match="outside stop window"):
                roster.verify_packet(trust, manifest, bundles, "switched")
        args = (None, pilot, trust, state, manifest, bundles, approved)
        if count == 4:
            with pytest.raises(ValueError, match="unfinished"):
                roster.membership(*args)
            records[removed] = ({}, "sha", b"closed")
        active, closed = roster.membership(*args)
        assert len(active)==count
        from contextlib import nullcontext
        import build_normal_renewal_pilot as builder
        package = trust/"package"
        (package/"tools").mkdir(exist_ok=True, parents=True)
        script = package/"tools"/"lan_pilot.py"
        script.write_bytes(b"approved fixture")
        (trust/"renewal-package").write_text(str(package))
        (trust/"layout-state").write_text(str(trust))
        raw_batch = r.canonical(manifest)
        batch = r.digest(raw_batch)
        (trust/"batch.json").write_bytes(raw_batch)
        state["adminDSN"] = "fixture"
        journal = dict(phase="switched", batchDigest=batch, bundlePath=str(trust), stagedNodeIds=active)
        pilot.__file__ = str(script)
        pilot.leaf_writer = lambda path: nullcontext()
        pilot.load = lambda path: state
        pilot._load_batch_journal = lambda path: journal
        pilot._batch_material = lambda path: (raw_batch, manifest, bundles)
        def assert_batch(j, *, manifest_raw, manifest, bundle):
            assert j == journal and manifest_raw == raw_batch and bundle == trust
        pilot._assert_batch_journal = assert_batch
        pilot.psycopg = SimpleNamespace(connect=lambda *a, **kw: nullcontext())
        pilot.node_by_id = lambda state, n: dict(nodeId=n, nodeIP=b["nodes"][n]["address"], nodePort=1234)
        for n, (_, proposal, _) in bundles.items():
            proposal.update(targetChannelVersion=2, nextNodeCertificateSHA256=r.fingerprint(leaves[n]))
        pilot._channel_row = lambda c,s,row,lock: (2, r.fingerprint(leaves[row["nodeId"]]), end+timedelta(days=1),
                                                   True, "https://"+row["nodeIP"]+":1234")
        with monkeypatch.context() as lab:
            lab.setattr(sys, "path", list(sys.path))
            lab.setattr(builder, "RESULT", r.digest(script.read_bytes()))
            lab.setitem(sys.modules, "lan_pilot", pilot)
            lab.setattr(r, "now", lambda: end-timedelta(seconds=TTL+1))
            assert roster.roster(batch, "finalize")["active"] == active
            with pytest.raises(ValueError, match="wrong active"):
                roster.roster(batch, "install")
            lab.setattr(pilot, "_channel_row", lambda *a, **kw: (1, "", end, False, ""))
            with pytest.raises(ValueError, match="channel changed"):
                roster.roster(batch, "finalize")
            journal["batchDigest"] = "0"*64
            with pytest.raises(ValueError, match="wrong active"):
                roster.roster(batch, "finalize")
        if count == 5:
            continue  # first renewal has its own release path
        def query(cmd, **kw):
            assert cmd[:3] == ["node3", "roster", batch]
            return SimpleNamespace(stdout=relay.canonical(dict(batch=batch, action=cmd[-1], active=active, closed=closed)))
        monkeypatch.setattr(relay.subprocess, "run", query)
        visits = []
        monkeypatch.setattr(relay, "transfer", lambda cmds, slot, node, batch, action: visits.append((action,node)))
        for action in ("install", "finalize"):
            relay.run(cfg, batch, action)
        assert visits == [(act,n) for act in ("install", "finalize") for n in active]
        closed.clear()
        with pytest.raises(ValueError, match="unconfirmed"):
            relay.run(cfg, batch, "install")
