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
import node_issuance_authority as auth


def install_key(f, role, key):
    base = f.trust / "issuance"
    f.files[base / (role + ".pub")] = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    f.files[base / (role + ".spki-sha256")] = first.pin(key.public_key()).encode()


@pytest.fixture
def f(monkeypatch, tmp_path):
    f = Fleet(monkeypatch)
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
    monkeypatch.setattr(first, "locations", lambda trust, tenant: f.homes)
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
            (f.homes[1] / "root-1").unlink()
        elif case == "mismatch":
            (f.homes[1] / "root-1").write_bytes(b"changed")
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
        f.ca.issue_ca(f.trust, f.tenant, f.root, f.now)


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
        auth.close_bootstrap(db, f.tenant, "owner", f.trust)
    data = issue(f, initial(f), initial=True)
    f.history([leaf.fingerprint(x509.load_pem_x509_certificates(data)[0])])
    db.identity = ("456", "test")
    with pytest.raises(ValueError, match="database"):
        auth.close_bootstrap(db, f.tenant, "owner", f.trust)
    assert not db.writes
    db.identity = ("123", "test")
    with pytest.raises(ConnectionError):
        auth.close_bootstrap(db, f.tenant, "owner", f.trust)
    assert (f.homes[0] / "closed").read_bytes() == (f.homes[1] / "closed").read_bytes()
    with pytest.raises(ValueError, match="closed"):
        issue(f, initial(f), initial=True)
    db.available = True
    result = auth.close_bootstrap(db, f.tenant, "owner", f.trust)
    assert db.writes[0] == db.writes[1]
    assert result["planSha256"] == sha(canonical(f.grant))
    assert db.epoch_locks == 1
    db.writes.clear()
    db.epoch = str(uuid4())  # Restoring a database cannot reopen a sealed installation.
    with pytest.raises(ValueError, match="closed"):
        issue(f, initial(f), initial=True)
    assert auth.close_bootstrap(db, f.tenant, "owner", f.trust) == result
    assert db.epoch_locks == 1
    assert len(db.writes) == 1


def test_changed_certificate_on_both_copies(boot):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)
    for home in f.homes:
        (home / "CP-1.der").write_bytes((home / "root-1.der").read_bytes())
    with pytest.raises(ValueError, match="key differs"):
        auth.close_bootstrap(Database(f.now, f.grant["epoch"]), f.tenant, "owner", f.trust)


def test_key_files_require_terminal_and_encryption(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(ValueError, match="interactive"):
        auth.unlock(tmp_path / "absent")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(auth, "secure", lambda p: p)
    file = SimpleNamespace(is_file=lambda: True, stat=lambda: SimpleNamespace(st_mode=0o600),
                           read_bytes=lambda: b"not encrypted")
    with pytest.raises(ValueError, match="PKCS8"):
        auth.unlock(file)


def test_signing_paths_and_full_after_temporary(boot, monkeypatch):
    f = boot
    sign = import_module("contracts.proposed.fleet5-node-ca-founding.sign_issuance")
    monkeypatch.setattr(sign, "TRUST", f.trust)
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
    for slot in auth.SLOTS:
        assert issue(f, signatures, slot)


def test_interrupted_temporary_counts_and_missing_mirror(boot, monkeypatch):
    f = boot
    start(f)
    with monkeypatch.context() as patch:
        patch.setattr(leaf, "issue", lambda *a, **kw: sys.exit(1))
        with pytest.raises(SystemExit):
            issue(f, initial(f), initial=True)
    assert issue(f, initial(f), initial=True)
    assert all((h / "CP-2.der").is_file() and not (h / "CP-1.der").exists() for h in f.homes)
    (f.homes[1] / "installation.sig").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        issue(f, initial(f), initial=True)


@pytest.mark.parametrize("case", ["different", "missing", "autocommit"])
def test_first_close_requires_current_locked_epoch(boot, case):
    f = boot
    start(f)
    issue(f, initial(f), initial=True)
    db = Database(f.now, f.grant["epoch"])
    db.available = True
    if case == "autocommit":
        db.autocommit = True
        db.info = SimpleNamespace(transaction_status=SimpleNamespace(name="IDLE"))
    else:
        db.epoch = str(uuid4()) if case == "different" else None
    with pytest.raises(ValueError, match="epoch|transaction"):
        auth.close_bootstrap(db, f.tenant, "owner", f.trust)
    assert not db.writes
    assert all(not (home / "closed").exists() for home in f.homes)
