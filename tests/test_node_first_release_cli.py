"""Issuer persistence, transcript framing and cross-target refusals with synthetic inputs."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "tools"))
import node_first_release_cli as cli


def test_measure_requires_exact_committed_peer_policy(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from lan_pki import ca_pair, issue, pem
    import peer_policy_phase as phase
    import node_first_release_lineage

    monkeypatch.setattr(cli, "secure", lambda path: path)
    monkeypatch.setattr(node_first_release_lineage, "lineage", lambda *args: ("previous", ["node"], ["stage"]))
    key = Ed25519PrivateKey.generate()
    control = pem(issue(*ca_pair(), key.public_key(), "spiffe://saintvision.ai/tenant/test/control-plane/epoch/one"))
    manifest = dict(schemaVersion=phase.SCHEMA, rotationId="1"*32, nodeId="node", targetChannelVersion=4,
                    nextNodeCertificateSHA256="b"*64, currentPeerPolicyVersion=7, overlapPeerPolicyVersion=8,
                    finalPeerPolicyVersion=9, currentPeerPolicySHA256="c"*64, overlapPeerPolicySHA256="d"*64,
                    finalPeerPolicySHA256="e"*64, floorObservationSHA256="f"*64)
    raw = phase.canonical(manifest)
    files = {"control-cert.pem":control, "node-cert.pem":b"leaf", "peer-policy-final.json":b"policy"}
    for name, data in files.items():
        (tmp_path/name).write_bytes(data)
    batch = {"tenantId":"tenant", "recoveryEpoch":"epoch"}
    batch_raw = phase.canonical(batch)
    scope = dict(tenant="tenant", epoch="epoch", node="node", batch=cli.digest(batch_raw))
    canonical = lambda data: phase.canonical(data) + b"\n"
    pilot = SimpleNamespace(load=lambda path: dict(tenantId="tenant", epoch="epoch"),
        _batch_material=lambda path: (batch_raw, batch, {"node":(raw, manifest, files)}),
        _load_batch_journal=lambda path: dict(phase="switched", stagedNodeIds=["node"]),
        _assert_batch_journal=lambda *a, **kw: None, active_configured_nodes=lambda state: [{"nodeId":"node"}],
        node_by_id=lambda state,node: node, node_certificate_path=lambda *args: tmp_path/"node-cert.pem",
        node_policy_path=lambda *args: tmp_path/"peer-policy-final.json", peer_phase=phase, _canonical_json=canonical)
    channel = (4, "b"*64, True, "epoch", "fixture", datetime.now(timezone.utc)+timedelta(hours=1))
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: channel))
    args = SimpleNamespace(state=tmp_path, batch=tmp_path, commits=tmp_path)
    expected = phase.commit_body(manifest, raw)
    def present(body):
        (tmp_path/"node.json").write_bytes(canonical(dict(body, controlSignature=key.sign(canonical(body)).hex())))
        return cli.measure(pilot, conn, args, scope)
    assert present(expected)["expected"] == expected
    for field in phase.PEER_FIELDS:
        with pytest.raises(ValueError, match="control receipt differs"):
            present({k:v for k,v in expected.items() if k != field})
        changed = expected[field]+1 if type(expected[field]) is int else "0"*64
        with pytest.raises(ValueError, match="control receipt differs"):
            present(dict(expected, **{field:changed}))
    stale = dict(manifest, currentPeerPolicyVersion=4, overlapPeerPolicyVersion=5, finalPeerPolicyVersion=6)
    with pytest.raises(ValueError, match="control receipt differs"):
        present(phase.commit_body(stale, phase.canonical(stale)))


@pytest.fixture
def registry(tmp_path,monkeypatch):
    # Windows cannot fsync a directory or verify POSIX ownership. Replace only
    # the filesystem boundary here; the hosted packaging exercise uses Linux.
    monkeypatch.setattr(cli,"secure",lambda p:p)
    monkeypatch.setattr(cli,"publish",lambda p,raw:p.write_bytes(raw))
    return tmp_path / "slot"


def grant(nonce, delta=120):
    return cli.release.canonical(dict(operation="synthetic",node="fixture",epoch="epoch",tenant="test",
        generation=1,batch="a"*64,checkpoint="b"*64,inventory="c"*64,controlCommit="d"*64,
        restoreEvidence=None,nonce=nonce,expires=(datetime.now(timezone.utc)+timedelta(seconds=delta)).isoformat()))


def test_lost_response_recovers_same_permit(registry):
    first = grant("one"), b"first"
    assert cli.retained(registry,*first) == first
    assert cli.retained(registry,grant("two"),b"second") == first


def test_expired_permit_reissued_only_for_same_evidence(registry):
    cli.retained(registry,grant("old",-1),b"first")
    second = grant("new"), b"second"
    assert cli.retained(registry,*second) == second
    assert cli.retained(registry,grant("third"),b"third") == second


@pytest.mark.parametrize("field",["operation","node","epoch","tenant","generation","batch","inventory",
                                  "checkpoint","controlCommit","restoreEvidence"])
def test_expiry_does_not_reset_binding(registry,field):
    cli.retained(registry,grant("old",-1),b"old")
    candidate = json.loads(grant("new"))
    candidate[field] = "different"
    with pytest.raises(ValueError,match="previous release evidence differs"):
        cli.retained(registry,cli.release.canonical(candidate),b"new")


@pytest.mark.parametrize("frame",[b'{"scope":1,"scope":2}\n',b'{}',b'x'*65536+b'\n'], ids=['duplicate','truncated','oversized'])
def test_incomplete_oversized_or_ambiguous_measurement_rejected(frame):
    with pytest.raises(ValueError):
        cli.read_frame(BytesIO(frame))


def test_measurement_round_trip():
    stream = BytesIO()
    cli.send_frame(stream,{"checkpoint":"a"*64})
    stream.seek(0)
    assert cli.read_frame(stream) == {"checkpoint":"a"*64}

def test_encrypted_signing_key_stays_encrypted(tmp_path,monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import secrets
    monkeypatch.setattr(cli,"private_file",lambda path:path)
    secret = secrets.token_bytes(32).hex().encode()
    pair = Ed25519PrivateKey.generate()
    blob = pair.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,
                              serialization.BestAvailableEncryption(secret))
    keyfile,passfile = tmp_path/"key",tmp_path/"pass"
    keyfile.write_bytes(blob)
    passfile.write_bytes(secret+b"\n")
    pair.public_key().verify(cli.signing_key(keyfile,passfile).sign(b"fixture"),b"fixture")
    passfile.write_bytes(b"incorrect")
    with pytest.raises(ValueError):
        cli.signing_key(keyfile,passfile)
    with pytest.raises(TypeError):
        cli.signing_key(keyfile,None)
    assert keyfile.read_bytes() == blob


def test_issue_takes_exactly_one_way_to_sign(monkeypatch, tmp_path, capsys):
    seen = []
    monkeypatch.setattr(cli, "issue", seen.append)
    names = ("layout", "layout-signature", "inventory", "inventory-signature", "backup-directory", "age-identity",
             "output-root", "cp-host", "cp-user", "operation", "node", "confirm", "batch-digest")
    common = ["cli", "issue", *(part for name in names for part in ("--"+name, "x"))]
    local, remote = ["--operator-key", "k", "--operator-key-password-file", "p"], ["--sign-exchange", "e"]
    for extra in ([], local + remote):
        monkeypatch.setattr(sys, "argv", common + extra)
        with pytest.raises(SystemExit):
            cli.main()
    for extra in (local, remote):
        monkeypatch.setattr(sys, "argv", common + extra)
        assert cli.main() == 0
    assert [(a.operator_key, a.sign_exchange) for a in seen] == [(Path("k"), None), (None, Path("e"))]

    def late(args):
        raise cli.SignatureTimeout("late")
    monkeypatch.setattr(cli, "issue", late)
    assert cli.main() == 1 and "run issue again" in capsys.readouterr().err


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("change_after_signature", [False, True])
def test_issue_with_slow_backup_reads(registry, monkeypatch, change_after_signature, remote):
    """Advance a logical clock by six minutes per full disk pass; exercise the CLI order."""
    from contextlib import contextmanager, nullcontext
    import hashlib
    import os
    from types import SimpleNamespace
    from uuid import uuid4

    root = registry.parent
    artifact = root / "large.dump"
    artifact.write_bytes(b"x" * (16 * 1024 * 1024))
    operation = str(uuid4())
    args = SimpleNamespace(confirm=cli.CONFIRM, node="nod_"+"A"*26, operation=operation,
        batch_digest="a"*64, layout=root/"layout", inventory=root/"inventory",
        layout_signature=root/"sig", inventory_signature=root/"sig", operator_key_password_file=root/"pw",
        backup_directory=root, age_identity=root/"identity", output_root=root/"out")
    if remote:
        args.sign_exchange, args.operator_key_password_file = root/"exchange", None
    layout = dict(node=args.node, tenant=str(uuid4()), epoch=str(uuid4()), generation=1,
                  expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    for path in (args.layout, args.inventory, args.inventory_signature):
        path.write_bytes(b"fixture")
    pins = root/"first-release-inventories"
    pins.mkdir()
    (pins/(operation+".sha256")).write_text(cli.digest(b"fixture"))
    expected = hashlib.sha256(artifact.read_bytes()).digest()
    elapsed = 0
    reads = []
    clock_at_signature = None

    @contextmanager
    def backups(directory, entries):
        nonlocal elapsed
        with artifact.open("rb") as stream:
            stat_before = os.fstat(stream.fileno())
            def identity(stat):
                return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
            def check(*, contents=False):
                nonlocal elapsed
                if contents:
                    stream.seek(0)
                    assert hashlib.file_digest(stream, "sha256").digest() == expected
                    elapsed += 360
                    reads.append(elapsed)
                if identity(os.fstat(stream.fileno())) != identity(stat_before):
                    raise ValueError("retained backup changed")
            check(contents=True)
            yield check

    def issue(scope, **options):
        nonlocal clock_at_signature
        assert isinstance(options["signer"], cli.RemoteSigner) == remote
        options["before_sign"]()
        clock_at_signature = elapsed
        if change_after_signature:
            with artifact.open("ab") as stream:
                stream.write(b"changed")
        return b"permit", b"signature"

    def verify(*args, **kwargs):
        assert elapsed - clock_at_signature < 300
        return {"nonce": "test-output"}

    def directory(path):
        path.mkdir(exist_ok=True)
        return path

    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lambda *_: None, LOCK_EX=2))
    monkeypatch.setattr(cli, "TRUST", root)
    monkeypatch.setattr(cli, "HISTORY", root/"history")
    monkeypatch.setattr(cli, "private_dir", directory)
    monkeypatch.setattr(cli, "signed_document", lambda raw,sig,purpose,trust:
                        layout if purpose == cli.LAYOUT else {"backups": {artifact.name: expected.hex()}})
    sample = dict(checkpoint="a"*64, commit="01", certificate="02", expected={}, members=[args.node], previous=None)
    monkeypatch.setattr(cli, "observer", lambda *args: nullcontext(lambda *args: sample))
    monkeypatch.setattr(cli, "retained_backups", backups)
    monkeypatch.setattr(cli.release, "distinct_authorities", lambda _: None)
    monkeypatch.setattr(cli.release, "issue", issue)
    monkeypatch.setattr(cli.release, "verify_node", verify)
    monkeypatch.setattr(cli, "retained", lambda path,raw,sig,*,departure=None: (raw,sig))
    if change_after_signature:
        with pytest.raises(ValueError, match="retained backup changed"):
            cli.issue(args)
        assert not args.output_root.exists()
    else:
        cli.issue(args)
        assert (args.output_root/"test-output"/"permit.json").read_bytes() == b"permit"
    assert reads == [360, 720] and clock_at_signature == 720

@pytest.mark.parametrize("mode", ["expired", "active", "changed", "no-departure", "already-isolated", "bad-signature"])
def test_only_expired_ordinary_permit_can_follow_departure(registry, monkeypatch, mode):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    from cryptography.exceptions import InvalidSignature
    import node_fixed_backup
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(cli, "TRUST", registry.parent)
    monkeypatch.setattr(node_fixed_backup, "secure", lambda path:path)
    for fmt, name in (("PEM","operator.pub"), ("DER","operator.spki-sha256")):
        data = key.public_key().public_bytes(getattr(serialization.Encoding, fmt),
                                             serialization.PublicFormat.SubjectPublicKeyInfo)
        (registry.parent/name).write_bytes(data if fmt=="PEM" else cli.digest(data).encode())
    now = datetime.now(timezone.utc)
    old = dict(json.loads(grant("old", 30 if mode=="active" else -1)),
               purpose=cli.release.PURPOSE, verifiedAt=(now-timedelta(minutes=2)).isoformat())
    new = dict(json.loads(grant("next")), purpose=cli.release.ISOLATED_PURPOSE, isolation={},
               verifiedAt=now.isoformat(), checkpoint="e"*64)
    if mode=="already-isolated":
        old.update(purpose=cli.release.ISOLATED_PURPOSE, isolation={})
    if mode=="changed":
        new["inventory"]="1"*64
    raw = cli.release.canonical(old)
    sig = key.sign(old["purpose"].encode()+bytes(1)+raw)
    cli.retained(registry,raw,bytes(64) if mode=="bad-signature" else sig)
    original = registry.read_bytes()
    candidate = cli.release.canonical(new)
    def reissue():
        return cli.retained(registry,candidate,b"checked-by-caller",
                            departure=None if mode=="no-departure" else "f"*64)
    if mode=="expired":
        assert reissue()[0]==candidate
    else:
        with pytest.raises((ValueError,InvalidSignature)):
            reissue()
        assert registry.read_bytes()==original


@pytest.mark.parametrize("kind", ["prepared", "staging", "staged", "switched", "missing", "changed", "unstaged", "closed"])
def test_first_release_requires_exact_departure_and_survivor_stages(monkeypatch, kind):
    from types import SimpleNamespace
    import node_renewal_survivors as dep
    active = list("abcd")
    members = list("abcde")
    bundles = {n:(b"",dict(targetChannelVersion=2,nextNodeCertificateSHA256=n*64,
                            currentNodeCertificateSHA256="0"*64),{}) for n in members}
    phase = kind if kind in ("prepared","staging","staged","switched") else "prepared"
    staged = dict(prepared=[],staging=["a"],staged=members,switched=members)[phase]
    original = dict(phase=phase,stagedNodeIds=staged)
    current = dict(phase="switched",stagedNodeIds=members if "e" in staged else active)
    if kind=="unstaged":
        current["stagedNodeIds"]=active[:-1]
    isolation = dict(mode="operator",receipt={"receiptId":"one"})
    doc = dict(purpose=dep.SWITCHED if phase=="switched" else dep.INSTALL, batchSHA256="1"*64,
               batchId="batch",remaining=[dict(nodeId=n,channelVersion=2,certificate=n*64) for n in active],
               oldCertificate="0"*64,nextCertificate="e"*64,quarantine=isolation,removedNodeId="e",
               installation=original,journalSHA256=cli.digest(cli.release.canonical(original)))
    records = {} if kind=="missing" else {"e":(doc,"2"*64,{} if kind=="closed" else None)}
    monkeypatch.setattr(dep,"history",lambda *_:records)
    monkeypatch.setattr(dep,"validate_inventory",lambda *a,**kw:set(active))
    monkeypatch.setattr(dep,"isolation",lambda *_:{} if kind=="changed" else isolation)
    def measure():
        return cli.founding_departure(SimpleNamespace(_canonical_json=cli.release.canonical),None,None,dict(tenantId="t",epoch="e"),
            current,{"batchId":"batch"},bundles,active,dict(tenant="t",epoch="e",batch="1"*64))
    if kind==phase:
        assert measure()==(doc,"2"*64)
    else:
        with pytest.raises(ValueError):
            measure()
