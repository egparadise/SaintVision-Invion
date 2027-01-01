"""Disposable signed first-install and full-issuance evidence. No persistent private keys."""
from base64 import b64encode
from datetime import timedelta
from importlib import import_module
import json
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from tests.test_founding_issuance import Fleet, R3, canonical, leaf, name, new_key, sha
import node_bootstrap_issuance as first
import node_bootstrap_exchange as exchange
import node_bootstrap_windows as windows
import node_issuance_authority as auth


def install_key(f, role, key):
    base = f.trust / "issuance"
    f.files[base / (role + ".pub")] = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    f.files[base / (role + ".spki-sha256")] = first.pin(key.public_key()).encode()


@pytest.fixture
def f(monkeypatch, tmp_path):
    f = Fleet(monkeypatch)
    monkeypatch.setattr(auth, "public_key", auth.linux_public_key)
    monkeypatch.setattr(windows, "secure", lambda path: path)
    f.trust = tmp_path
    f.plan.update(approvalMode="single-operator", approvalModeVersion=1)
    f.history([])
    f.product, f.transfer, f.owner = new_key(), new_key(), new_key()
    for role in ("product", "transfer", "bootstrap"):
        install_key(f, role, f.owner if role == "bootstrap" else getattr(f, role))
    (tmp_path / "issuance" / "spent").mkdir(parents=True)
    monkeypatch.setattr(auth, "secure", lambda p: p)
    return f


def proof(f):
    raw = canonical(f.plan)
    doc = auth.receipt(f.plan, raw, request_id=str(uuid4()), operator_person_id=str(uuid4()),
                       decided_at=f.now - timedelta(seconds=1), used_at=f.now,
                       expires=f.now + timedelta(minutes=10))
    return auth.sign_receipt(doc, f.product)


def full(f):
    raw = canonical(f.plan)
    return auth.transfer(f.plan, raw, proof(f), f.transfer, f.trust)


def issue(f, signatures, slot="CP", initial=False):
    raw = canonical(f.plan)
    f.files[f.home / "plan.json"] = raw
    f.files[f.home / "plan-signatures.json"] = signatures
    return leaf.issue_checked(f.issuer, slot, f.csrs[slot], f.chain, raw, signatures,
                              f.trust, f.now, initial_01b=initial)


def test_six_distinct_slots_and_burn_on_failure(f, monkeypatch):
    signatures = full(f)
    for slot in sorted(auth.SLOTS):
        if slot == "node3":
            with monkeypatch.context() as patch:
                patch.setattr(leaf, "issue", lambda *a, **kw: sys.exit(1))
                with pytest.raises(SystemExit):
                    issue(f, signatures, slot)
        else:
            assert issue(f, signatures, slot)
        with pytest.raises(FileExistsError):
            issue(f, signatures, slot)
    assert len(list((f.trust / "issuance" / "spent").iterdir())) == 6


@pytest.mark.parametrize("field", ["tenant", "epoch", "operation", "planSha256", "approvalModeVersion",
                                   "items", "purpose", "approvalMode"])
def test_resigned_wrong_receipt(f, field):
    doc = proof(f)["receipt"]
    doc[field] = {"items": dict(doc["items"], CP=sha(b"other")), "approvalModeVersion": 2}.get(field, str(uuid4()))
    bad = auth.sign_receipt(doc, f.product)
    bad["transferSignature"] = auth.sign(auth.TRANSFER, doc, f.transfer)
    with pytest.raises(ValueError):
        issue(f, canonical(bad))


@pytest.mark.parametrize("case", ["productSignature", "transferSignature", "unknown", "collision", "expired",
                                  "future", "changed", "bootstrap", "node-key", "ca-key", "mode-version"])
def test_refuse_single(f, case):
    data = json.loads(full(f))
    if case.endswith("Signature"):
        del data[case]
    elif case == "unknown":
        install_key(f, "product", new_key())
    elif case == "collision":
        install_key(f, "transfer", f.product)
        data["transferSignature"] = auth.sign(auth.TRANSFER, data["receipt"], f.product)
    elif case == "expired":
        f.now += timedelta(minutes=10)
    elif case == "future":
        f.now -= timedelta(seconds=1)
    elif case == "changed":
        data["receipt"]["operatorPersonId"] = str(uuid4())
    elif case == "bootstrap":
        data = {"bootstrap": data["transferSignature"]}
    elif case == "node-key":
        f.plan["members"]["node1"]["spki"] = first.pin(f.product.public_key())
        data = json.loads(full(f))
    elif case == "ca-key":
        f.product = f.root
        install_key(f, "product", f.product)
        data = json.loads(full(f))
    else:
        del f.plan["approvalModeVersion"]
    with pytest.raises(ValueError):
        issue(f, canonical(data))
    assert not list((f.trust / "issuance" / "spent").iterdir())


def seed(f):
    raw = canonical(f.grant)
    for home in f.homes:
        (home / "bootstrap.spki-sha256").write_bytes(first.pin(f.owner.public_key()).encode())
        (home / "installation.json").write_bytes(raw)
        (home / "installation.sha256").write_bytes(sha(raw).encode())
        (home / "installation.sig").write_bytes(b64encode(f.owner.sign(first.DOMAIN + raw)))


@pytest.fixture
def boot(f, monkeypatch):
    monkeypatch.syspath_prepend(str(R3))
    f.ca = import_module("bootstrap_ca")
    f.homes = (f.trust / "ca", f.trust / "mirror")
    for home in f.homes:
        home.mkdir()
    f.server = f.trust / "server"
    f.server.mkdir()
    f.homes += (f.server,)
    monkeypatch.setattr(first, "location", lambda trust, tenant: trust)
    f.trust = f.homes[0]
    monkeypatch.setattr(exchange, "clock", lambda: f.now)
    for host in f.homes:
        base = host / "issuance"
        for role, key in (("bootstrap", f.owner), ("transfer", f.transfer), ("product", f.product)):
            f.files[base / (role + ".pub")] = key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            f.files[base / (role + ".spki-sha256")] = first.pin(key.public_key()).encode()

    def carry(home, packet):
        return exchange.acknowledge(f.homes[1], f.tenant, packet, f.owner)

    f.carry = carry
    monkeypatch.setattr(exchange, "exchange", carry)
    monkeypatch.setattr(first, "secure", lambda p: p)
    if sys.platform == "win32":
        monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=lambda *_: None))
    f.tenant = f.plan["tenant"]
    f.grant = dict(purpose=first.DOMAIN[:-1].decode(), planId=str(uuid4()), tenant=f.tenant,
                   epoch=f.plan["epoch"], systemIdentifier="123", database="test", inventorySha256=sha(b"inventory"),
                   backupSha256=sha(b"backup"), expires=(f.now + timedelta(days=10)).isoformat(),
                   targets=dict(root=dict(count=1, spki=first.pin(f.root.public_key())),
                                issuer=dict(count=1, spki=first.pin(f.issuer.public_key())),
                                CP=dict(count=3, spki=f.plan["control"]["spki"])))
    seed(f)
    return f


def start(f):
    root = f.ca.issue_ca(f.trust, f.tenant, f.root, f.now)
    req = x509.CertificateSigningRequestBuilder().subject_name(name("SaintVision node issuer")).sign(f.issuer, None)
    issuer = f.ca.issue_ca(f.trust, f.tenant, f.root, f.now, root=root, csr=req)
    f.chain = leaf.pem(issuer) + leaf.pem(root)
    f.plan.update(caDigest=sha(f.chain), approvalModeVersion=0, renewal=None)
    f.history([])


def initial(f):
    msg = first.CP_DOMAIN + sha(canonical(f.grant)).encode() + b"\0" + canonical(f.plan)
    return canonical(dict(bootstrap=b64encode(f.owner.sign(msg)).decode()))


def test_bootstrap_maximum_and_no_node(boot):
    f = boot
    product = full(f)
    start(f)
    with pytest.raises(ValueError):
        issue(f, product, initial=True)
    with pytest.raises(ValueError):
        issue(f, initial(f), "node1", True)
    leaves = []
    for _ in range(3):
        data = issue(f, initial(f), initial=True)
        leaves.append(leaf.fingerprint(x509.load_pem_x509_certificates(data)[0]))
        f.now += timedelta(hours=72)
        f.plan["operation"] = str(uuid4())
        f.schedule()
        f.plan["renewal"] = None
        f.history(leaves)
    with pytest.raises(ValueError, match="exhausted"):
        issue(f, initial(f), initial=True)
    assert len(set(leaves)) == 3


@pytest.mark.parametrize("case", ["lost", "mismatch", "plan", "expired", "role", "count", "target",
                                  "another-key", "aborted", "duplicate"])
def test_bootstrap_reject(boot, case):
    f = boot
    if case in ("lost", "mismatch", "plan", "duplicate"):
        start(f)
        if case == "lost":
            (f.homes[1] / "0.packet").unlink()
        elif case == "mismatch":
            (f.homes[1] / "0.packet").write_bytes(b"changed")
        elif case == "plan":
            f.grant["planId"] = str(uuid4())
            seed(f)
    elif case == "expired":
        f.now += timedelta(days=10)
    elif case == "aborted":
        with pytest.raises(SystemExit):
            first.issue_once(f.trust, f.tenant, "root", f.root.public_key(), f.now, lambda: sys.exit(1))
    elif case == "another-key":
        f.root = new_key()
    else:
        targets = f.grant["targets"]
        if case == "role":
            targets["CP"]["spki"] = first.pin(f.owner.public_key())
        elif case == "count":
            targets["CP"]["count"] = 4
        else:
            targets["node1"] = targets["CP"]
        seed(f)
    with pytest.raises(ValueError):
        if case in ("lost", "mismatch"):
            issue(f, initial(f), initial=True)
        else:
            f.ca.issue_ca(f.trust, f.tenant, f.root, f.now)


def deliver(f):
    raw = exchange.seal(f.trust, f.tenant, f.issuer)
    (f.server / "closure.json").write_bytes(raw)
    return raw


class Database:
    def __init__(self, now, epoch):
        self.epoch = epoch
        self.autocommit = False
        self.epoch_locks = 0
        self.now = now
        self.writes = []
        self.identity = ("123", "test")
        self.available = False

    def execute(self, statement, params=None):
        if "pg_control_system()" in statement:
            return SimpleNamespace(fetchone=lambda: self.identity)
        if "inv.control_epoch" in statement:
            assert "WHERE singleton FOR SHARE" in statement
            self.epoch_locks += 1
            return SimpleNamespace(fetchone=lambda: (self.epoch,) if self.epoch else None)
        assert "inv.record_bootstrap_closure" in statement
        self.writes.append(params)
        if not self.available:
            raise ConnectionError
        return SimpleNamespace(fetchone=lambda: (self.now,))


def test_close_and_retry_after_failed_db_commit_or_restore(boot):
    f = boot
    db = Database(f.now, f.grant["epoch"])
    start(f)
    with pytest.raises(ValueError, match="actual"):
        exchange.seal(f.trust, f.tenant, f.issuer)
    data = issue(f, initial(f), initial=True)
    f.history([leaf.fingerprint(x509.load_pem_x509_certificates(data)[0])])
    deliver(f)
    db.identity = ("456", "test")
    with pytest.raises(ValueError, match="database"):
        auth.close_bootstrap(db, f.tenant, "owner", f.server)
    assert not db.writes
    db.identity = ("123", "test")
    with pytest.raises(ConnectionError):
        auth.close_bootstrap(db, f.tenant, "owner", f.server)
    assert (f.homes[0] / "closure.json").read_bytes() == (f.server / "closure.json").read_bytes()
    with pytest.raises(ValueError, match="closed"):
        issue(f, initial(f), initial=True)
    db.available = True
    result = auth.close_bootstrap(db, f.tenant, "owner", f.server)
    assert db.writes[0] == db.writes[1]
    assert result["planSha256"] == sha(canonical(f.grant))
    assert db.epoch_locks == 2
    db.writes.clear()
    db.epoch = str(uuid4())  # Restoring a database cannot reopen a sealed installation.
    with pytest.raises(ValueError, match="closed"):
        issue(f, initial(f), initial=True)
    with pytest.raises(ValueError, match="epoch"):
        auth.close_bootstrap(db, f.tenant, "owner", f.server)
    assert db.epoch_locks == 3 and not db.writes
    db.epoch = f.grant["epoch"]
    assert auth.close_bootstrap(db, f.tenant, "owner", f.server) == result
    assert len(db.writes) == 1


def test_changed_certificate_on_both_copies(boot):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)
    deliver(f)
    path = f.server / "closure.json"
    doc = json.loads(path.read_bytes())
    history = doc["body"]["history"]
    history[2]["result"] = history[0]["result"]
    path.write_bytes(canonical(doc))
    with pytest.raises(ValueError, match="key differs"):
        auth.close_bootstrap(Database(f.now, f.grant["epoch"]), f.tenant, "owner", f.server)


def test_key_files_require_terminal_and_encryption(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(ValueError, match="interactive"):
        auth.unlock(tmp_path / "absent")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(auth, "secure", lambda p: p)
    monkeypatch.setattr(windows, "secure", lambda path: path)
    file = SimpleNamespace(is_file=lambda: True, stat=lambda: SimpleNamespace(st_mode=0o600),
                           read_bytes=lambda: b"not encrypted")
    with pytest.raises(ValueError, match="PKCS8"):
        auth.unlock(file)


def test_signing_paths_and_full_after_temporary(boot, monkeypatch):
    f = boot
    sign = import_module("contracts.proposed.fleet5-node-ca-founding.sign_issuance")
    monkeypatch.setattr(sign, "TRUST", f.trust)
    monkeypatch.setattr(sign, "read_input", f.files.__getitem__)
    monkeypatch.setattr(sign, "unlock", lambda key: key)
    f.files["grant"] = canonical(f.grant)
    args = SimpleNamespace(plan="grant", proof=None, installation=None, key=f.owner,
                           reviewed_sha256=sha(f.files["grant"]), action="installation")
    assert sign.sign(args) == (f.homes[0] / "installation.sig").read_bytes()
    start(f)
    f.files["plan"] = canonical(f.plan)
    args.action, args.plan, args.installation = "control", "plan", "grant"
    with pytest.raises(ValueError, match="reviewed"):
        sign.sign(args)
    args.reviewed_sha256 = sha(f.files["plan"])
    data = issue(f, sign.sign(args), initial=True)
    previous = f.home
    f.plan.update(operation=str(uuid4()), approvalModeVersion=1)
    f.schedule()
    f.history([leaf.fingerprint(x509.load_pem_x509_certificates(data)[0])])
    assert f.home != previous
    f.files["plan"] = canonical(f.plan)
    f.files["proof"] = canonical(proof(f))
    args.action, args.key, args.proof, args.installation = "transfer", f.transfer, "proof", None
    args.reviewed_sha256 = sha(f.files["plan"])
    signatures = sign.sign(args)
    (f.trust / "issuance" / "spent").mkdir(parents=True)
    for slot in auth.SLOTS:
        assert issue(f, signatures, slot)


def test_interrupted_temporary_counts_and_missing_mirror(boot, monkeypatch):
    f = boot
    start(f)
    with monkeypatch.context() as patch:
        patch.setattr(leaf, "issue", lambda *a, **kw: sys.exit(1))
        with pytest.raises(SystemExit):
            issue(f, initial(f), initial=True)
    f.plan["operation"] = str(uuid4())
    f.history([])
    assert issue(f, initial(f), initial=True)
    assert json.loads((f.trust / "2.result").read_bytes())["result"] == "spent"
    assert (f.trust / "3.result").is_file()
    f.plan["operation"] = str(uuid4())
    f.history([sha(exchange.b64decode(json.loads((f.trust / "3.result").read_bytes())["result"]))])
    (f.homes[1] / "installation.sig").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        issue(f, initial(f), initial=True)


@pytest.mark.parametrize("case", ["different", "missing", "autocommit"])
def test_first_close_requires_current_locked_epoch(boot, case):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)
    deliver(f)
    db = Database(f.now, f.grant["epoch"])
    db.available = True
    if case == "autocommit":
        db.autocommit = True
        db.info = SimpleNamespace(transaction_status=SimpleNamespace(name="IDLE"))
    else:
        db.epoch = str(uuid4()) if case == "different" else None
    with pytest.raises(ValueError, match="epoch|transaction"):
        auth.close_bootstrap(db, f.tenant, "owner", f.server)
    assert not db.writes
    assert (f.server / "closure.json").is_file()


@pytest.mark.parametrize("field", ["tenant", "epoch", "operation", "slot", "number", "previous",
                                   "spki", "expires", "nonce", "planSha256"])
def test_confirmation_binds_every_field(boot, monkeypatch, field):
    f = boot

    def substitute(home, packet):
        changed = dict(packet["request"], **{field: str(uuid4())})
        return auth.sign(exchange.ACK, changed, f.owner)

    monkeypatch.setattr(exchange, "exchange", substitute)
    with pytest.raises(ValueError, match="signature"):
        start(f)
    assert not (f.trust / "0.used").exists()


def test_retransmit_and_reject_old_witness(boot, monkeypatch):
    f = boot
    start(f)
    packet = json.loads((f.homes[1] / "1.packet").read_bytes())
    reply = (f.homes[1] / "1.ack").read_text()
    assert f.carry(f.trust, packet) == reply
    packet["request"]["nonce"] = sha(b"different")
    with pytest.raises(ValueError, match="pending"):
        f.carry(f.trust, packet)
    monkeypatch.setattr(exchange, "exchange", lambda *_: reply)
    with pytest.raises(ValueError, match="signature"):
        issue(f, initial(f), initial=True)
    with pytest.raises(ValueError, match="unresolved"):
        issue(f, initial(f), initial=True)


@pytest.mark.parametrize("lost", ["0.request", "0.ack", "0.used", "0.result"])
def test_linux_record_loss_stops_next_reservation(boot, lost):
    start(boot)
    (boot.trust / lost).unlink()
    with pytest.raises(ValueError, match="lost"):
        issue(boot, initial(boot), initial=True)


def test_interrupted_close_only_resumes_same_close(boot, monkeypatch):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)

    def disconnect(home, packet):
        f.carry(home, packet)
        raise SystemExit(1)

    with monkeypatch.context() as patch:
        patch.setattr(exchange, "exchange", disconnect)
        with pytest.raises(SystemExit):
            deliver(f)
    before = (f.homes[1] / "3.ack").read_bytes()
    with pytest.raises(ValueError, match="closed"):
        issue(f, initial(f), initial=True)
    raw = deliver(f)
    assert deliver(f) == raw
    assert (f.homes[1] / "3.ack").read_bytes() == before
    assert exchange.verify_closure(f.server, f.tenant)[1] == sha(raw)
    with pytest.raises(ValueError):
        f.carry(f.trust, json.loads((f.homes[1] / "2.packet").read_bytes()))


@pytest.mark.parametrize("side", ["issuer", "witness"])
def test_termination_requires_both_confirmations(boot, side):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)
    obj = json.loads(deliver(f))
    if side == "witness":
        obj["body"]["ack"] = obj["signature"]
        obj["signature"] = auth.sign(exchange.SEAL, obj["body"], f.issuer)
    else:
        obj["signature"] = obj["body"]["ack"]
    (f.server / "closure.json").write_bytes(canonical(obj))
    from cryptography.exceptions import InvalidSignature
    with pytest.raises((ValueError, InvalidSignature)):
        exchange.verify_closure(f.server, f.tenant)


def test_abrupt_exit_after_use_is_not_a_missing_certificate_retry(boot, monkeypatch):
    f = boot
    start(f)
    original = exchange.append

    def crash(path, data):
        original(path, data)
        if path.name == "2.used":
            raise SystemExit(1)

    monkeypatch.setattr(exchange, "append", crash)
    with pytest.raises(SystemExit):
        issue(f, initial(f), initial=True)
    with pytest.raises(ValueError, match="unresolved"):
        issue(f, initial(f), initial=True)
    with pytest.raises(ValueError, match="unresolved"):
        deliver(f)


@pytest.mark.skipif(sys.platform != "win32", reason="native NTFS owner and DACL test")
def test_pc5_real_acl_rejects_another_reader(monkeypatch):
    import os
    from pathlib import Path
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
        folder = Path(directory)
        monkeypatch.setattr(windows, "TRUST", folder)
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = r"""
$me=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true,$false)
$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($me,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
[IO.Directory]::SetAccessControl($env:SV_CHECK_PATH,$acl)

"""
        env = dict(os.environ, SV_CHECK_PATH=directory)
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference='Stop'\n" + script], env=env, check=True)
        assert windows.secure(folder) == folder
        path = folder / "public"
        auth.append(path, b"public")
        assert windows.secure(path) == path
        subprocess.run(["icacls.exe", str(path), "/grant", "*S-1-1-0:R"], capture_output=True, check=True)
        with pytest.raises(ValueError, match="ACL"):
            windows.secure(path)


def test_control_grant_changed_while_waiting(boot, monkeypatch):
    f = boot
    start(f)

    def changed(home, packet):
        answer = f.carry(home, packet)
        f.files[f.home / "plan.json"] = b"{}"
        return answer

    monkeypatch.setattr(exchange, "exchange", changed)
    monkeypatch.setattr(leaf, "issue", lambda *a, **kw: pytest.fail("stale grant"))
    with pytest.raises(ValueError, match="installed"):
        issue(f, initial(f), initial=True)


def test_witness_ack_loss_is_not_recreated(boot):
    f = boot
    start(f)
    packet = json.loads((f.homes[1] / "1.packet").read_bytes())
    (f.homes[1] / "1.ack").unlink()
    with pytest.raises(ValueError, match="lost"):
        f.carry(f.trust, packet)


def test_witness_timeout_before_signing(boot, monkeypatch):
    f = boot

    def delayed(home, packet):
        answer = f.carry(home, packet)
        f.now += timedelta(days=11)
        return answer

    monkeypatch.setattr(exchange, "exchange", delayed)
    with pytest.raises(ValueError, match="expired"):
        start(f)
    assert not (f.trust / "0.used").exists()


@pytest.mark.parametrize("name", ["0.request", "0.ack", "1.used", "1.result", "2.request", "2.ack"])
@pytest.mark.parametrize("action", ["delete", "replace"])
def test_issuance_rechecks_every_record_after_consent(boot, monkeypatch, name, action):
    f = boot
    start(f)
    original = exchange.consent
    calls = []

    def after_consent(*args):
        answer = original(*args)
        path = f.trust / name
        if action == "delete":
            path.unlink()
        else:
            path.write_bytes(canonical({"result": "spent"}))
        return answer

    monkeypatch.setattr(exchange, "consent", after_consent)
    monkeypatch.setattr(leaf, "issue", lambda *a, **kw: calls.append(True))
    with pytest.raises((ValueError, FileNotFoundError)):
        issue(f, initial(f), initial=True)
    assert calls == []
    assert not (f.trust / "2.used").exists()
