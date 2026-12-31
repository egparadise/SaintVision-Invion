"""Exact closure and dual-custody replacement evidence, with no live host."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_contribution_history as history
import node_contribution_approval as approval
from node_contribution_approval import canonical, digest, sign
import node_overlap_authorization as overlap
import node_fixed_runtime as runtime
from test_node_contribution_enrollment import pin


class Cursor:
    def __init__(self):
        self.events = []
        self.complete = True
        self.closed = None

    def execute(self, sql, args=()):
        if "closed_node_steps" in sql:
            row = self.closed
        elif "session_user" in sql:
            row = dict(actor="installer")
        elif "membership_additions" in sql:
            row = self.complete
        elif "audit_events" in sql:
            return SimpleNamespace(fetchall=lambda: self.events)
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux receipt publication")
def test_scope_bridge_needs_both_signatures_and_server_anchor(tmp_path, monkeypatch):
    import node_created_start as created
    for module in (history, created, approval, overlap):
        monkeypatch.setattr(module, "secure", lambda path: path)
    monkeypatch.setattr(history, "TRUST", tmp_path)
    monkeypatch.setattr(history, "verify", lambda *args: approval.verify(*args, tmp_path))
    keys = [Ed25519PrivateKey.generate() for _ in range(3)]
    ids = [str(uuid4()) for _ in keys]
    pin(tmp_path, "operator", keys[0])
    (tmp_path / "operator.person-id").write_text(ids[0])
    for key, person in zip(keys[1:], ids[1:]):
        pin(tmp_path / "overlap-approvers" / person, "approver", key)
    cur = Cursor()
    def audit(cursor, actor, identity, kind, reason, detail):
        cursor.events.append(dict(detail=dict(detail, reason=reason)))
    monkeypatch.setitem(sys.modules, "provision_node_execution", SimpleNamespace(audit=audit))
    old = dict(tenant="t", epoch="e", node="n", container="a"*64, workerRoot="prior", layout="old")
    prior = (2, "c"*64, "d"*64)
    args = (cur, "t", "n", "e", prior, old["container"])
    assert history.resolve(*args) == old["container"]
    def receipt(new):
        op = str(uuid4())
        target = dict(old, container=new, workerRoot="new", layout="new")
        plan = dict(operation=op, purpose=approval.PURPOSE, previousHost=old, host=dict(target, purpose="host"),
                    layout=dict(purpose="layout"), channel=dict(version=2, certificate_sha256=prior[1]),
                    history=dict(attestation=prior[2]), start=dict(purpose="start", operation=op,
                    previous=old["container"], container=new))
        plan["previousHost"] = dict(old, purpose="host")
        return dict(proposal=plan, issuer=sign(plan, keys[0]),
                    votes=[sign(plan, key, person) for key, person in zip(keys[1:], ids[1:])])
    expected = "b"*64
    proof = receipt(expected)
    assert history.resolve(*args, publish=proof) == expected
    cur.events.clear()  # crash before transaction commit
    with pytest.raises(ValueError):
        history.resolve(*args)
    assert history.resolve(*args, publish=proof) == expected
    assert history.resolve(*args, publish=proof) == expected and len(cur.events) == 1
    assert history.resolve(*args) == expected
    with pytest.raises(ValueError):
        history.resolve(cur, "t", "other", *args[3:])
    with pytest.raises(ValueError):
        history.resolve(*args, publish=receipt("e"*64))
    cur.events *= 2
    with pytest.raises(ValueError):
        history.resolve(*args)


def test_retirement_matches_ledger_and_installed_bytes(monkeypatch):
    cur = Cursor()
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(history.x509, "load_pem_x509_certificate", lambda pem: key)
    monkeypatch.setattr(runtime, "journal_floor", lambda old: runtime.expected_floor(b'{"version":2}'))
    old = dict(node="n", tenant="t", epoch="e", container="a"*64)
    layout = b"{}"
    journal = dict(rotationId="a"*32, phase="finalized", restartRequired=False, peerSchemaVersion=4,
                   proposalDigest=digest(b"manifest"), targetChannelVersion=2,
                   targetContext=dict(host=canonical(old).decode(), layout="{}"))
    evidence = dict(journal=journal, journalRaw=canonical(journal).decode(), rotationManifest="manifest",
                    files={"control-cert.pem":"cp", "ca.pem":"ca", "node-cert.pem":"node",
                           "peer-policy-final.json":'{"version":2}'})
    monkeypatch.setattr(history, "read", lambda old, name: evidence["files"][
        "peer-policy-final.json" if name == "peer-policy.json" else name].encode())
    monkeypatch.setitem(sys.modules, "fixed_worker_leaf_rotation",
                        SimpleNamespace(verify_finalized_attestation=lambda *args: evidence))
    raw = canonical(evidence)
    step = canonical(dict(evidence=raw.decode()))
    files = {history.FIRST:canonical(dict(tenant="t", epoch="e", node="n", version=2,
             proposal=journal["proposalDigest"], result=digest(raw))), history.LEAF:canonical(journal),
             history.ARCHIVES + "/" + journal["rotationId"] + ".json":raw}
    batch = dict(batchId=journal["rotationId"], tenantId="t", recoveryEpoch="e",
                 nodes=[dict(nodeId="n", proposalDigest=journal["proposalDigest"])])
    archive = dict(schemaVersion="saintvision-lan-finalized-batch:3", batchManifest=json.dumps(batch),
                   nodeFinalizations={"n":step.decode()}, terminalJournalRaw='{"phase":"finalized"}',
                   journalRaw='{"phase":"switched"}')
    archive["controlSignature"] = key.sign(canonical(archive) + b"\n").hex()
    args = (cur, old, dict(version=2, certificate_sha256="c"), canonical(archive), files, layout)
    with pytest.raises(ValueError):
        history.closed(*args)
    cur.closed = dict(version=2, certificate="c", attestation=digest(step), phase="complete")
    assert history.closed(*args)["attestation"] == digest(step)
    for changed in (dict(phase="switched"), dict(attestation="another node"), dict(certificate="other")):
        with monkeypatch.context() as patch:
            patch.setattr(cur, "closed", dict(cur.closed, **changed))
            with pytest.raises(ValueError):
                history.closed(*args)
    cur.complete = False
    with pytest.raises(ValueError):
        history.closed(*args)
    cur.complete = True
    files[history.LEAF] += b" "
    with pytest.raises(ValueError):
        history.closed(*args)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux immutable history")
def test_interrupted_copy_preserves_original(tmp_path, monkeypatch):
    import node_created_start as created
    for module in (history, created):
        monkeypatch.setattr(module, "secure", lambda path: path)
    old, new = (tmp_path / name for name in ("old", "new"))
    old.mkdir()
    new.mkdir()
    files = {history.LEAF:b"original", history.FIRST:b"receipt", history.ARCHIVES + "/one.json":b"one"}
    history.preserve(old, files)
    record = created.record
    def interrupt(path, raw):
        record(path, raw)
        raise InterruptedError
    with monkeypatch.context() as patch:
        patch.setattr(created, "record", interrupt)
        with pytest.raises(InterruptedError):
            history.preserve(new, history.inventory(old))
    assert history.inventory(old) == files
    history.preserve(new, files)
    assert history.inventory(old) == history.inventory(new) == files
    (new / history.LEAF).write_bytes(b"other")
    with pytest.raises(ValueError):
        history.preserve(new, files)
