"""One changed input per relocation refusal; checkpoints are independently trusted."""
import json
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_fixed_backup
import node_fixed_relocation as relocation


@pytest.fixture
def rebind(tmp_path, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    pub = signer.public_key()
    fmt = serialization.PublicFormat.SubjectPublicKeyInfo
    (tmp_path / "operator.pub").write_bytes(pub.public_bytes(serialization.Encoding.PEM, fmt))
    (tmp_path / "operator.spki-sha256").write_text(relocation.digest(pub.public_bytes(serialization.Encoding.DER, fmt)))
    monkeypatch.setattr(node_fixed_backup, "secure", lambda path: path)
    original = dict(source="/synthetic/old/state", device=11, inode=100, journal="a"*64)
    restored = dict(original, source="/synthetic/restored/state", device=22, inode=200)
    monkeypatch.setattr(relocation, "snapshot", lambda directory: dict(restored))
    scope = dict(node="nod_" + "B"*26, tenant=str(uuid4()), epoch=str(uuid4()))
    doc = {**scope, "from": dict(original), "to": dict(restored), "purpose": relocation.PURPOSE,
           "previous": "c"*64, "generation": 2,
           "expires": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}
    def verify(domain=relocation.PURPOSE, *, checkpoint=original):
        raw = json.dumps(doc).encode()
        return relocation.verify_relocation(raw=raw, signature=signer.sign(domain.encode()+b"\0"+raw),
                                            previous="c"*64, generation=1, checkpoint=checkpoint,
                                            directory=tmp_path, trust=tmp_path, **scope)
    return doc, restored, verify


def test_restored_source_requires_exact_signed_checkpoint(rebind):
    _, restored, verify = rebind
    assert verify() == restored


@pytest.mark.parametrize("field,value,error", [
    ("generation", 1, "generation"), ("previous", "0"*64, "predecessor"),
    ("node", "nod_" + "C"*26, "identity"), pytest.param("epoch", str(uuid4()), "identity", id="epoch-other"),
    ("expires", "2020-01-01T00:00:00Z", "expired")])
def test_refuse_changed_relocation(rebind, field, value, error):
    doc, _, verify = rebind
    doc[field] = value
    with pytest.raises(ValueError, match=error):
        verify()


@pytest.mark.parametrize("marked", [("from",), ("to",), ("from", "to")])
def test_marker_relocation_is_explicitly_unsupported(rebind, marked):
    doc, restored, verify = rebind
    for side in marked:
        entry = doc[side]
        entry.pop("device")
        base = entry.pop("inode")
        entry["objects"] = [dict(inode=base+i, markerInode=base+i+10,
                                 markerSha256=f"{base+i:064x}") for i in range(3)]
    restored.clear()
    restored.update(doc["to"])
    with pytest.raises(ValueError, match="founding marker relocation is unsupported"):
        verify(checkpoint=dict(doc["from"]))


def test_changed_journal_cannot_be_reauthorized_as_same_state(rebind):
    doc, restored, verify = rebind
    restored["journal"] = doc["to"]["journal"] = "b"*64
    with pytest.raises(ValueError, match="restored journal"):
        verify()


def test_unsigned_inode_change_rejected(rebind):
    _, restored, verify = rebind
    restored["inode"] += 1
    with pytest.raises(ValueError, match="source differs"):
        verify()


def test_backup_authorization_cannot_rebind_inode(rebind):
    _, _, verify = rebind
    with pytest.raises(InvalidSignature):
        verify(domain=node_fixed_backup.PURPOSE)


@pytest.mark.skipif(sys.platform != "linux", reason="uses Linux descriptor-relative journal checks")
@pytest.mark.parametrize("case", ["rename", "rename-before-open", "killed", "changed", "removed", "unrelated", "bad-bytes", "two-files", "bad-final", "wrong-name", "prior-pending", "wrong-prior"])
def test_created_journal_publication_boundary(tmp_path, monkeypatch, case):
    import multiprocessing
    import os

    journal = tmp_path / "journal"
    journal.mkdir(mode=0o700)
    floor = journal / ".peer-policy"
    job = journal / "job.json"
    def write(path, raw):
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())

    write(journal / "identity.json", b"synthetic")
    write(job, b"job")
    write(floor, b"old")
    owner = os.getuid()
    original = relocation.snapshot(tmp_path, owner)
    expected = relocation.snapshot(tmp_path, owner, startup=True)
    incoming = b'{"Version":2,"Hash":"synthetic"}'
    staging = journal / ".peer-policy-123"
    ctx = multiprocessing.get_context("fork")
    begin, before, release, after, finish = [ctx.Event() for _ in range(5)]

    def publish():
        if not begin.wait(10):
            return
        write(staging, b"changed" if case == "bad-bytes" else incoming)
        before.set()
        if release.wait(10):
            os.replace(staging, floor)
            after.set()
            finish.wait(10)

    worker = ctx.Process(target=publish)
    worker.start()
    try:
        if case not in {"prior-pending", "wrong-prior"}:
            begin.set()
            assert before.wait(5)
        if case == "wrong-prior":
            floor.write_bytes(b"forged")
        if case == "killed":
            worker.kill()
            worker.join(5)
        elif case == "wrong-name":
            staging.rename(journal / ".peer-policy-01")
        elif case == "bad-final":
            staging.rename(floor)
            floor.write_bytes(b"wrong")
        elif case == "changed":
            job.write_bytes(b"changed")
        elif case == "removed":
            job.unlink()
        elif case == "unrelated":
            write(journal / "unexpected", b"")
        elif case == "two-files":
            write(journal / ".peer-policy-456", incoming)
        if case == "rename-before-open":
            real_open = os.open
            def pause_before_open(path, *args, **kwargs):
                if path == staging.name and not release.is_set():
                    release.set()
                    assert after.wait(5)
                return real_open(path, *args, **kwargs)
            monkeypatch.setattr(relocation.os, "open", pause_before_open)
        real_snapshot = relocation.snapshot
        scans = []
        def scan(*args, **kwargs):
            result = real_snapshot(*args, **kwargs)
            staged = kwargs["publication"].get("seen") is not None
            scans.append(staged)
            if case == "prior-pending" and len(scans) == 1:
                begin.set()
                assert before.wait(5)
                release.set()
                assert after.wait(5)
            if case == "rename" and staged:
                release.set()
                assert after.wait(5)
            return result
        monkeypatch.setattr(relocation, "snapshot", scan)
        if case in {"rename", "rename-before-open", "prior-pending"}:
            relocation.preserved_after_start(tmp_path, expected, incoming, owner=owner, original=original)
            assert scans == {"rename":[True,False,False], "rename-before-open":[False,False],
                             "prior-pending":[False,False,False]}[case]
            assert floor.read_bytes() == incoming and job.read_bytes() == b"job"
        else:
            with pytest.raises(ValueError):
                relocation.preserved_after_start(tmp_path, expected, incoming, owner=owner, original=original)
            if case == "wrong-prior":
                assert floor.read_bytes() == b"forged" and not staging.exists()
            elif case == "bad-final":
                assert floor.read_bytes() == b"wrong"
            elif case == "wrong-name":
                assert (journal / ".peer-policy-01").exists()
            else:
                assert staging.exists() and floor.read_bytes() == b"old"
    finally:
        finish.set()
        if worker.is_alive():
            worker.kill()
        worker.join(5)
