"""Issuer persistence, transcript framing and cross-target refusals with synthetic inputs."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "tools"))
import node_first_release_cli as cli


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
