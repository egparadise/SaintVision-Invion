"""One permit, measured on one PC and signed on another. Real keys and the real issue steps."""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_bootstrap_windows as windows
import node_first_release_signing as signing
import node_fixed_backup as backup
import node_writer_evidence as evidence

release = signing.release
MINUTE = timedelta(minutes=1)


@pytest.fixture
def pcs(tmp_path, monkeypatch):
    """Replace only what one test machine cannot have: two hosts, their owners and ACLs, and age."""
    linux, pc5 = tmp_path / "linux", tmp_path / "pc5"
    home = pc5 / evidence.OPERATOR
    for folder in (linux, home):
        folder.mkdir(parents=True)
    key, phrase = Ed25519PrivateKey.generate(), b"a long enough phrase"
    public = key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
    pin = signing.digest(key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo))
    (home / "operator.pk8").write_bytes(key.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(phrase)))
    for folder in (home, linux):
        (folder / "operator.pub").write_bytes(public)
        (folder / "operator.spki-sha256").write_text(pin)
    monkeypatch.setattr(windows, "TRUST", pc5)
    monkeypatch.setattr(windows, "secure", lambda path, **options: path)
    monkeypatch.setattr(backup, "secure", lambda path: path)
    monkeypatch.setattr(release, "check_cutover", lambda **options: "0" * 64)
    monkeypatch.setattr(release, "age_authenticator", lambda identity: None)
    monkeypatch.setattr(evidence, "password", lambda: phrase)
    monkeypatch.setattr("builtins.input", lambda prompt: "SIGN")
    scope = dict(operation=str(uuid4()), tenant=str(uuid4()), epoch=str(uuid4()), generation=1,
                 node="nod_" + "A" * 26, batch="1" * 64)
    state = SimpleNamespace(measured="3" * 64, deadline=None)

    def directory(path):
        path.mkdir(exist_ok=True)
        return path

    def publish(path, raw):
        part = path.with_suffix(".part")
        part.write_bytes(raw)
        part.replace(path)

    def issue():
        expires = (datetime.now(timezone.utc) + 10 * MINUTE).isoformat()
        return release.issue(scope, confirmation=release.CONFIRM, recovery_identity=None, trust=linux,
            backup=dict(scope, nodes=[scope["node"]], raw=release.canonical(dict(expires=expires, backups={}))),
            checkpoint=lambda: state.measured, expected_checkpoint="3" * 64, commit=b"commit",
            restore_evidence=None, deadline=state.deadline,
            signer=signing.RemoteSigner(linux / "exchange", directory=directory, publish=publish,
                                        check=lambda path: path))

    def waiting(known=()):
        """The request that a running issue has just published."""
        limit = time.monotonic() + 20
        while time.monotonic() < limit:
            for path in (linux / "exchange").glob("*/request.json"):
                if path not in known:
                    return path
            time.sleep(0.05)
        raise AssertionError("no request was published")

    def carry(request):
        """What the relay does. Returns the operator's private folder and the digest PC4 shows."""
        folder = pc5 / "transfer" / request.parent.name
        folder.mkdir(parents=True)
        (folder / "request.json").write_bytes(request.read_bytes())
        return folder, signing.digest(request.read_bytes())

    with ThreadPoolExecutor(1) as pool:
        try:
            yield SimpleNamespace(issue=lambda: pool.submit(issue), waiting=waiting, carry=carry, publish=publish,
                                  state=state, scope=scope, linux=linux, pc5=pc5)
        finally:
            # A failed case must not leave its issue waiting for the real deadline.
            for request in (linux / "exchange").glob("*/request.json"):
                publish(request.with_name("response.json"), b"{}")


def finish(pcs, request, folder):
    pcs.publish(request.with_name("response.json"), (folder / "response.json").read_bytes())


def give_up(pcs, request, running):
    """End a waiting issue without letting its real five minutes pass."""
    pcs.publish(request.with_name("response.json"), b"{}")
    with pytest.raises(ValueError, match="unexpected signing exchange"):
        running.result(30)


def test_signed_elsewhere_gives_the_same_permit_as_a_local_key(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    signing.sign(folder, shown)
    finish(pcs, request, folder)
    raw, signature = running.result(30)
    grant = backup.signed_document(raw, signature, release.PURPOSE, pcs.linux)
    assert set(grant) == release.FIELDS and all(grant[k] == v for k, v in pcs.scope.items())
    assert datetime.fromisoformat(grant["expires"]) - datetime.fromisoformat(grant["verifiedAt"]) == release.MAX_AGE
    # The signature never travels in a readable form.
    for path in (folder / "response.json", folder / "request.json"):
        assert b64encode(signature) not in path.read_bytes() and signature.hex().encode() not in path.read_bytes()


def test_measurement_changed_while_the_operator_signed(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    pcs.state.measured = "4" * 64
    signing.sign(folder, shown)
    finish(pcs, request, folder)
    with pytest.raises(ValueError, match="stage changed before release"):
        running.result(30)


def test_a_restarted_issue_cannot_use_the_earlier_answer(pcs):
    first = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    signing.sign(folder, shown)
    give_up(pcs, request, first)
    second = pcs.issue()
    other = pcs.waiting({request})
    assert other.parent != request.parent and other.read_bytes() != request.read_bytes()
    finish(pcs, other, folder)
    with pytest.raises(ValueError, match="another request"):
        second.result(30)
    # Renaming the old answer for the new request does not help: it is bound to the old one and its lost key.
    third = pcs.issue()
    last = pcs.waiting({request, other})
    answer = json.loads((folder / "response.json").read_bytes())
    answer["requestSHA256"] = signing.digest(last.read_bytes())
    pcs.publish(last.with_name("response.json"), release.canonical(answer))
    with pytest.raises(ValueError, match="[Dd]ecrypt|Encryption"):
        third.result(30)


def test_operator_signs_a_request_once(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    signing.sign(folder, shown)
    (folder / "response.json").unlink()
    with pytest.raises(ValueError, match="already signed"):
        signing.sign(folder, shown)
    assert not (folder / "response.json").exists()
    give_up(pcs, request, running)


def test_interrupted_signature_leaves_the_request_spent(pcs, monkeypatch):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    with monkeypatch.context() as patch:
        write = evidence.exclusive
        def stop(path, data):
            if path.name == "response.json":
                raise OSError("power lost")
            write(path, data)
        patch.setattr(evidence, "exclusive", stop)
        with pytest.raises(OSError):
            signing.sign(folder, shown)
    with pytest.raises(ValueError, match="already signed"):
        signing.sign(folder, shown)
    give_up(pcs, request, running)


def test_wrong_passphrase_or_refusal_does_not_spend_the_request(pcs, monkeypatch):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    with monkeypatch.context() as patch:
        patch.setattr(evidence, "password", lambda: b"wrong")
        with pytest.raises(ValueError):
            signing.sign(folder, shown)
    with monkeypatch.context() as patch:
        patch.setattr("builtins.input", lambda prompt: "yes")
        with pytest.raises(ValueError, match="not confirmed"):
            signing.sign(folder, shown)
    assert not (folder / "response.json").exists()
    signing.sign(folder, shown)
    finish(pcs, request, folder)
    assert running.result(30)


def test_changed_request_is_not_signed(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    path, original = folder / "request.json", json.loads((folder / "request.json").read_bytes())
    mine = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key().public_bytes(
        ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo).decode()
    grant = json.loads(original["grant"])

    def rewritten(**fields):
        return dict(original, grant=release.canonical(dict(grant, **fields)).decode())

    # A relay that swaps the reply key or the target is caught by the digest PC4 showed.
    for changed in (dict(original, replyKey=mine), rewritten(node="nod_" + "B" * 26)):
        path.write_bytes(release.canonical(changed))
        with pytest.raises(ValueError, match="digest"):
            signing.sign(folder, shown)
    # Even with a matching digest, only a complete and current permit is signed.
    now = datetime.now(timezone.utc)
    for changed, reason in (
            (rewritten(expires=(now - MINUTE).isoformat()), "release time"),
            (rewritten(verifiedAt=(now - 5 * MINUTE).isoformat(), expires=(now + MINUTE).isoformat()), "release time"),
            (rewritten(verifiedAt=(now + MINUTE).isoformat()), "release time"),
            (rewritten(extra=1), "binding"), (rewritten(nonce="1"), "badly formed|evidence"),
            (rewritten(purpose="saintvision/node-first-fixed-finalization-release/v3"), "purpose"),
            (dict(original, grant=original["grant"] + " "), "noncanonical"),
            (dict(original, extra=1), "exchange"), (dict(original, purpose=signing.RESPONSE), "exchange")):
        raw = release.canonical(changed)
        path.write_bytes(raw)
        with pytest.raises(ValueError, match=reason):
            signing.sign(folder, signing.digest(raw))
    assert not (folder / "response.json").exists() and not list(pcs.pc5.glob("first-release-signed/*"))
    give_up(pcs, request, running)


def test_partly_copied_answer_is_not_judged_early(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    folder, shown = pcs.carry(request)
    signing.sign(folder, shown)
    whole = (folder / "response.json").read_bytes()
    request.with_name("response.json").write_bytes(whole[:40])
    time.sleep(1.2)
    assert not running.done()
    finish(pcs, request, folder)
    assert running.result(30)


def test_forged_answer_is_refused(pcs):
    running = pcs.issue()
    request = pcs.waiting()
    raw = request.read_bytes()
    reply = ser.load_pem_public_key(json.loads(raw)["replyKey"].encode())
    pcs.publish(request.with_name("response.json"), release.canonical(dict(
        purpose=signing.RESPONSE, requestSHA256=signing.digest(raw),
        sealedSignature=b64encode(reply.encrypt(b"\0" * 64, signing.seal(raw))).decode())))
    from cryptography.exceptions import InvalidSignature
    with pytest.raises(InvalidSignature):
        running.result(30)


def test_no_signature_before_the_deadline(pcs):
    pcs.state.deadline = datetime.now(timezone.utc) + timedelta(seconds=3)
    running = pcs.issue()
    request = pcs.waiting()
    with pytest.raises(signing.SignatureTimeout):
        running.result(30)
    folder, shown = pcs.carry(request)
    with pytest.raises(ValueError, match="release time"):
        signing.sign(folder, shown)
