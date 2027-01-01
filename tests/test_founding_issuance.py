"""Synthetic offline founding. All keys and certificates live only in this process."""
from datetime import datetime, timedelta, timezone
from importlib import import_module
from ipaddress import IPv4Address
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

leaf = import_module("contracts.proposed.fleet5-node-ca-founding.prepare_leaf")
gate = leaf.gate
import node_overlap_authorization
import node_requester_identity

new_key = Ed25519PrivateKey.generate
canonical = gate.canonical
sha = gate.digest
R3 = gate.ROOT / "contracts/proposed/fleet5-node-ca-r3"


def name(text):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])


def ca(key, parent, now, root):
    return (x509.CertificateBuilder().subject_name(name("root" if root else "issuer"))
            .issuer_name(name("root")).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=180))
            .add_extension(x509.BasicConstraints(True, int(root)), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), True)
            .sign(parent, None))


class Fleet:
    def __init__(self, monkeypatch):
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.trust = Path("test-trust")
        self.files = {}
        monkeypatch.setattr(gate, "read", lambda p: self.files[p])

        def installed(path):
            if path not in self.files:
                return path
            return SimpleNamespace(read_bytes=lambda: self.files[path],
                                   read_text=lambda encoding: self.files[path].decode(encoding))

        for module in (node_overlap_authorization, node_requester_identity):
            monkeypatch.setattr(module, "secure", installed)
        self.requester = str(uuid4())
        self.ids = [str(uuid4()), str(uuid4())]
        self.keys = {person: new_key() for person in [self.requester, *self.ids]}
        self.root, self.issuer = new_key(), new_key()
        self.chain = (leaf.pem(ca(self.issuer, self.root, self.now, False))
                      + leaf.pem(ca(self.root, self.root, self.now, True)))
        self.csrs = {}

        def role(slot, identity):
            key = new_key()
            csr = (x509.CertificateSigningRequestBuilder().subject_name(name(identity))
                   .sign(key, None).public_bytes(serialization.Encoding.PEM))
            self.csrs[slot] = csr
            return dict(csr=sha(csr), spki=gate.spki(key.public_key()))

        members = {}
        for i in range(1, 6):
            slot = f"node{i}"
            node = "nod_" + str(i) * 26
            members[slot] = dict(id=node, endpoint=f"https://192.0.2.{i}:8443", **role(slot, node))
        self.plan = dict(purpose=gate.PURPOSE, approvalMode="independent-two", approvalModeVersion=0,
                         operation=str(uuid4()), epoch=str(uuid4()),
                         tenant=str(uuid4()), requester=self.requester, oldChain=sha(b"legacy"),
                         forbiddenSpki=sorted(gate.spki(new_key().public_key()) for _ in range(6)),
                         caDigest=sha(self.chain), signerSpki=gate.spki(new_key().public_key()),
                         control=role("CP", "control-plane"), members=members)
        self.schedule()
        self.history([])

    def schedule(self):
        self.plan["expires"] = (self.now + timedelta(hours=1)).isoformat()
        expiry = (self.now + timedelta(hours=71)).isoformat()
        self.plan["renewal"] = dict(controlExpiry=expiry, nodeExpiries=dict.fromkeys(gate.SLOTS, expiry),
                                    overlapSeconds=14400)

    def history(self, leaves):
        p = self.plan
        self.home = self.trust / "founding" / p["operation"]
        scope = {k: p[k] for k in ("tenant", "epoch", "operation")}
        self.files[self.home / "legacy.json"] = canonical(dict(
            scope, oldChain=p["oldChain"], forbiddenSpki=p["forbiddenSpki"], oldNodeIds=["nod_" + "8"*26]))
        status = "used" if leaves else "unused"
        raw = canonical(dict(scope, caDigest=p["caDigest"], controlSpki=p["control"]["spki"],
                             status=status, leaves=leaves))
        self.files[self.home / "use01b.json"] = raw
        p["use01b"] = dict(recordDigest=sha(raw), status=status, leaves=leaves)

    def install(self):
        raw = canonical(self.plan)
        for person, key in self.keys.items():
            who = "requester" if person == self.requester else "approver"
            folder = self.trust / ("requesters" if who == "requester" else "overlap-approvers") / person
            self.files[folder / (who + ".pub")] = key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            self.files[folder / (who + ".spki-sha256")] = gate.spki(key.public_key()).encode()
            self.files[folder / "custody"] = b"offline-independent"
        sig = canonical(dict(requester=self.keys[self.requester].sign(
            gate.PURPOSE.encode() + b"/request\0" + raw).hex(), approvals={
                person: self.keys[person].sign(gate.PURPOSE.encode() + b"/approve\0" + raw).hex()
                for person in self.ids}))
        self.files[self.home / "plan.json"] = raw
        self.files[self.home / "plan-signatures.json"] = sig
        return raw, sig

    def issue(self, slot="CP", *, initial=False):
        data = leaf.issue_checked(self.issuer, slot, self.csrs[slot], self.chain, *self.install(),
                                  self.trust, self.now, initial_01b=initial)
        cert, issuer = x509.load_pem_x509_certificates(data)
        cert.verify_directly_issued_by(issuer)
        assert cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(hours=72)
        return cert


@pytest.fixture
def fleet(monkeypatch):
    return Fleet(monkeypatch)


def test_initial_control_then_same_authority_after_expiry(fleet):
    f = fleet
    f.plan["renewal"] = None
    initial = f.issue(initial=True)
    with pytest.raises(ValueError):
        f.issue("node1", initial=True)
    with pytest.raises(ValueError):
        gate.verify_founding(*f.install(), f.trust, f.now)
    original = {p: data for p, data in f.files.items() if p.parent == f.home}
    assert len(original) == 4
    f.plan["operation"] = str(uuid4())
    f.now += timedelta(hours=72)
    assert initial.not_valid_after_utc < f.now
    f.schedule()
    f.history([leaf.fingerprint(initial)])
    with pytest.raises(ValueError):
        f.issue(initial=True)
    control = f.issue()
    assert gate.spki(initial.public_key()) == gate.spki(control.public_key())
    assert leaf.fingerprint(initial) != leaf.fingerprint(control)
    assert ExtendedKeyUsageOID.CLIENT_AUTH in control.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    for slot, member in f.plan["members"].items():
        cert = f.issue(slot)
        assert cert.not_valid_after_utc == gate.utc(f.plan["renewal"]["nodeExpiries"][slot])
        assert gate.spki(cert.public_key()) == member["spki"]
        assert ExtendedKeyUsageOID.SERVER_AUTH in cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert san.get_values_for_type(x509.IPAddress) == [IPv4Address("192.0.2." + slot[-1])]
        assert san.get_values_for_type(x509.UniformResourceIdentifier) == [
            f"spiffe://saintvision.ai/tenant/{f.plan['tenant']}/node/{member['id']}/epoch/{f.plan['epoch']}"]
    assert gate.verify_founding(*f.install(), f.trust, f.now) == f.plan
    assert all(p.parent != f.home and f.files[p] == data for p, data in original.items())


def test_plans_are_not_interchangeable(fleet, monkeypatch):
    monkeypatch.syspath_prepend(str(R3))
    old = import_module("prepare_leaf")
    raw, _ = fleet.install()
    with pytest.raises(ValueError, match="Reviewed R3"):
        old.prepare(SimpleNamespace(plan=SimpleNamespace(read_bytes=lambda: raw), approved_plan_sha256=sha(raw)))
    fleet.plan = json.loads((R3 / "plan.json").read_bytes())
    fleet.plan.update(state="APPROVED", activation="AUTHORIZED")
    with pytest.raises(ValueError, match="founding document"):
        gate.verify_founding(*fleet.install(), fleet.trust, fleet.now)


@pytest.mark.parametrize("change", [
    "four", "six", "duplicate-id", "duplicate-host", "duplicate-csr", "duplicate-spki", "old-id",
    "old-control", "old-node", "old-signer", "old-ca", "old-issuer", "old-root", "omitted-history",
    "wrong-tenant", "wrong-epoch", "wrong-csr", "wrong-spki", "wrong-chain", "wrong-key", "expired",
    "one-vote", "same-person", "same-key", "self-vote", "self-key", "no-window", "too-long",
    "wrong-use", "missing-ledger", "wrong-use-key", "wrong-use-ca", "wrong-purpose",
])
def test_refuse_before_signing(fleet, monkeypatch, change):
    f, p = fleet, fleet.plan
    members = p["members"]
    a, b = members["node1"], members["node2"]
    if change == "four":
        del members["node5"]
    elif change == "six":
        members["node6"] = dict(a)
    elif change.startswith("duplicate-"):
        key = change.split("-")[1]
        if key == "host":
            b["endpoint"] = a["endpoint"].replace("8443", "4443")
        else:
            b[key] = a[key]
    elif change == "old-id":
        a["id"] = "nod_" + "8"*26
    elif change in ("old-control", "old-node", "old-signer", "old-issuer", "old-root"):
        p["forbiddenSpki"][0] = {"old-control": p["control"]["spki"], "old-node": b["spki"],
                                "old-signer": p["signerSpki"], "old-issuer": gate.spki(f.issuer.public_key()),
                                "old-root": gate.spki(f.root.public_key())}[change]
        f.history([])
    elif change == "old-ca":
        p["oldChain"] = p["caDigest"]
        f.history([])
    elif change == "omitted-history":
        p["forbiddenSpki"].pop()
    elif change in ("wrong-tenant", "wrong-epoch"):
        p[change[6:]] = str(uuid4())
    elif change == "wrong-csr":
        f.csrs["CP"] = f.csrs["node1"]
    elif change == "wrong-spki":
        p["control"]["spki"] = gate.spki(new_key().public_key())
        f.history([])
    elif change == "wrong-chain":
        f.chain += b"\n"
    elif change == "wrong-key":
        f.issuer = new_key()
    elif change == "expired":
        f.now += timedelta(hours=1)
    elif change == "one-vote":
        f.ids.pop()
    elif change == "same-person":
        f.ids[1] = f.ids[0]
    elif change == "same-key":
        f.keys[f.ids[1]] = f.keys[f.ids[0]]
    elif change == "self-vote":
        f.ids[0] = f.requester
    elif change == "self-key":
        f.keys[f.ids[0]] = f.keys[f.requester]
    elif change == "no-window":
        p["renewal"]["nodeExpiries"]["node5"] = (f.now + timedelta(hours=12)).isoformat()
    elif change == "too-long":
        p["renewal"]["controlExpiry"] = (f.now + timedelta(hours=72)).isoformat()
    elif change == "wrong-use":
        p["use01b"]["leaves"] = [sha(b"omitted")]
    elif change == "missing-ledger":
        del f.files[f.home / "use01b.json"]
    elif change in ("wrong-use-key", "wrong-use-ca"):
        f.history([sha(b"previous")])
        if change == "wrong-use-key":
            p["control"]["spki"] = gate.spki(new_key().public_key())
        else:
            p["caDigest"] = sha(b"other")
    elif change == "wrong-purpose":
        p["purpose"] = "saintvision/node-fleet-founding/v1"
    monkeypatch.setattr(leaf, "issue", lambda *args, **kwargs: pytest.fail("unexpected issuance"))
    with pytest.raises(ValueError):
        f.issue()


@pytest.mark.parametrize("mutation", ["missing-mode", "one-person-mode", "missing-request", "changed-plan",
                                      "duplicate-json", "replaced-authority", "stale-use", "changed-vote"])
def test_installed_approval_cannot_be_replayed(fleet, mutation):
    f = fleet
    if mutation == "missing-mode":
        del f.plan["approvalMode"]
    if mutation == "one-person-mode":
        f.plan["approvalMode"] = "single"
    raw, signatures = f.install()
    if mutation == "missing-request":
        signatures = canonical({"approvals": json.loads(signatures)["approvals"]})
    if mutation == "changed-plan":
        raw = canonical(dict(f.plan, signerSpki=sha(b"changed")))
    if mutation == "duplicate-json":
        raw = b'{"purpose":"other",' + raw[1:]
    if mutation == "changed-vote":
        proof = json.loads(signatures)
        proof["approvals"][f.ids[0]] = proof["approvals"][f.ids[1]]
        signatures = canonical(proof)
    f.files[f.home / "plan.json"] = raw
    f.files[f.home / "plan-signatures.json"] = signatures
    if mutation == "replaced-authority":
        f.plan["expires"] = (f.now + timedelta(minutes=15)).isoformat()
        f.install()
    if mutation == "stale-use":
        f.history([sha(b"recorded after signature")])
    with pytest.raises(ValueError):
        gate.verify_founding(raw, signatures, f.trust, f.now)


def test_cannot_republish_a_used_control_leaf(fleet, monkeypatch):
    f = fleet
    prior = f.issue()
    f.history([leaf.fingerprint(prior)])
    monkeypatch.setattr(leaf, "issue", lambda *a, **kw: prior)
    with pytest.raises(ValueError, match="reused or overlong"):
        f.issue()


def test_new_operation_requires_new_evidence_after_expiry(fleet):
    f = fleet
    raw, signatures = f.install()
    f.now += timedelta(hours=73)
    with pytest.raises(ValueError, match="expired"):
        gate.verify_founding(raw, signatures, f.trust, f.now)
    f.plan["operation"] = str(uuid4())
    f.schedule()
    with pytest.raises(ValueError):
        f.issue()
    f.history([])
    assert f.issue().not_valid_after_utc == gate.utc(f.plan["renewal"]["controlExpiry"])


def test_all_five_reservations_even_for_initial_cp(fleet):
    f = fleet
    f.plan["renewal"] = None
    del f.plan["members"]["node4"]
    with pytest.raises(ValueError, match="five reservations"):
        f.issue(initial=True)


def test_cli_rechecks_the_ledger_after_key_prompt(fleet, monkeypatch, tmp_path):
    f = fleet
    f.install()
    monkeypatch.setattr(leaf, "TRUST", f.trust)
    monkeypatch.setattr(leaf, "secure", lambda path: path)
    f.files[Path("control.csr")] = f.csrs["CP"]
    f.files[Path("chain.pem")] = f.chain
    # Even the encrypted test key stays in memory.
    password = str(uuid4())
    f.files[Path("issuer.key")] = f.issuer.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password.encode()))

    def prompt(_):
        f.history([sha(b"new record")])
        return password

    import sys
    output = tmp_path / "should-not-exist"
    monkeypatch.setattr(leaf.getpass, "getpass", prompt)
    monkeypatch.setattr(sys, "argv", ["prepare_leaf.py", "CP", "--operation", f.plan["operation"],
                                     "--csr", "control.csr", "--chain", "chain.pem",
                                     "--issuer-key", "issuer.key", "--output", str(output)])
    monkeypatch.setattr(leaf, "issue", lambda *a, **kw: pytest.fail("stale issuance"))
    with pytest.raises(SystemExit, match="Founding issuance refused .ValueError"):
        leaf.main()
    assert not output.exists()
