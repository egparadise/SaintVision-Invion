"""Optional co-installation with the split first-release signer."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import first_release_relay as relay
from renewal_relay import canonical


def test_separate_custodian_and_signer(monkeypatch, tmp_path):
    signing = pytest.importorskip("node_first_release_signing")
    now = datetime.now(timezone.utc)
    grant = dict(purpose=signing.release.PURPOSE, operation=str(uuid4()), tenant=str(uuid4()), epoch=str(uuid4()),
                 node="nod_" + "0" * 26, generation=1, batch="a" * 64, nonce=str(uuid4()),
                 verifiedAt=now.isoformat(), expires=(now + timedelta(minutes=3)).isoformat(),
                 inventory="b" * 64, checkpoint="c" * 64, controlCommit="d" * 64, restoreEvidence=None)
    pem = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    doc = dict(purpose=signing.REQUEST, grant=canonical(grant).decode("ascii"), replyKey=pem)
    raw = canonical(doc)
    expected = relay.digest(raw)
    assert relay.checked(raw, expected) == grant
    with pytest.raises(ValueError):
        relay.checked(raw, "e" * 64)
    extra = canonical(dict(doc, replyKey=pem + "other"))
    with pytest.raises(ValueError):
        relay.checked(extra, relay.digest(extra))

    answer = canonical(dict(purpose=signing.RESPONSE, requestSHA256=expected,
                            sealedSignature=b64encode(bytes(384)).decode("ascii")))
    (tmp_path / "relay.json").write_bytes(canonical(dict(hosts=dict(node4={}))))
    monkeypatch.setattr(relay, "protected", lambda path: path)
    monkeypatch.setattr(relay, "ssh", lambda site: ["ssh", "sudo", "-n", "unused"])
    calls = []
    def invoke(cmd, **options):
        assert cmd[:-2] == ["ssh", "sudo", "-n", relay.ENTRY] and cmd[-1] == expected
        calls.append(cmd[-2])
        if cmd[-2] == "fetch":
            return relay.subprocess.CompletedProcess(cmd, 0, raw)
        assert options["input"] == answer
    monkeypatch.setattr(relay.subprocess, "run", invoke)
    folder = tmp_path / ("first-" + expected)
    def separate_signer(_):
        assert (folder / "request.json").read_bytes() == raw
        (folder / "response.json").write_bytes(answer)
    monkeypatch.setattr(relay.time, "sleep", separate_signer)
    relay.transfer(tmp_path, expected)
    relay.transfer(tmp_path, expected)
    assert calls == ["fetch", "return", "fetch", "return"]
