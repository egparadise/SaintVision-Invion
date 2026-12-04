"""Verify the consumer-visible bytes of a published OIDC bundle on disposable files."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from cryptography.hazmat.primitives.asymmetric import ec

from tests.core.test_intranet_e2e_smoke import SIGNING_KEY, serve_tls
from tools import lan_pki


SCRIPT = Path(__file__).resolve().parents[2] / "deploy/intranet/reissue-oidc-trust-bundle.sh"
BASH = (Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin/bash.exe"
        if os.name == "nt" else shutil.which("bash"))
pytestmark = pytest.mark.skipif(not BASH or not Path(BASH).exists(), reason="requires POSIX bash")


def run_reader(path, mode=None, command=None, **settings):
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("SV_")},
        "NO_PROXY": "localhost,127.0.0.1",
        "SV_PYTHON": Path(sys.executable).as_posix(),
        "SV_OIDC_ISSUER": "https://issuer.invalid",
        "SV_OIDC_BUNDLE": path.as_posix(),
        **settings,
        "PATH": str(Path(BASH).parent) + os.pathsep + os.environ["PATH"],
    }
    if command is not None:
        env["SV_OIDC_READER_SHA256_CMD"] = command
    args = [BASH, SCRIPT.as_posix()]
    if mode is not None:
        args.append(mode)
    return subprocess.run(args, env=env, text=True,
                          capture_output=True, timeout=30)


@pytest.mark.parametrize(("reader", "expected_status"), [
    ('sha256sum "$SV_OIDC_BUNDLE"', 0),
    ('sha256sum "$SV_OIDC_BUNDLE"; exit 23', 4),
    ('sha256sum "$SV_OIDC_BUNDLE"; printf second | sha256sum', 4),
])
def test_verify_checks_reader_status_and_digest(tmp_path, reader, expected_status):
    bundle = tmp_path / "bundle"
    bundle.write_bytes(b"fixture")
    result = run_reader(bundle, "--verify", reader)
    assert result.returncode == expected_status, result.stderr
    assert ("verified:" in result.stdout) == (expected_status == 0)


def test_recovery_requires_reader_confirmation_before_removing_journal(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.write_bytes(b"partial")
    previous = b"old fixture"
    (tmp_path / "bundle.prev").write_bytes(previous)
    journal = tmp_path / "bundle.publish"
    journal.write_text(
        f"prev {hashlib.sha256(previous).hexdigest()}\n"
        f"next {hashlib.sha256(b'new fixture').hexdigest()}\n",
        encoding="ascii",
    )
    reader = 'sha256sum "$SV_OIDC_BUNDLE"'
    refused = run_reader(bundle, "--recover", reader + "; exit 23")
    assert refused.returncode == 3, refused.stderr
    assert journal.exists()
    assert bundle.read_bytes() == previous
    recovered = run_reader(bundle, "--recover", reader)
    assert recovered.returncode == 0, recovered.stderr
    assert not journal.exists()
    assert bundle.read_bytes() == previous


@pytest.fixture
def publication(tmp_path):
    ca_key, ca = lan_pki.ca_pair()
    key = ec.generate_private_key(ec.SECP256R1())
    cert = lan_pki.issue(ca_key, ca, key.public_key(), "urn:test:jwks", address="127.0.0.1")
    ca_path, cert_path, key_path = (tmp_path / name for name in ("ca.pem", "cert.pem", "key.pem"))
    ca_path.write_bytes(lan_pki.pem(ca))
    cert_path.write_bytes(lan_pki.pem(cert))
    key_path.write_bytes(lan_pki.private_pem(key))
    jwks = {"keys": [{**SIGNING_KEY, "kid": "new-signing-key"}]}
    routes = {"/realms/test/protocol/openid-connect/certs": (200, "application/json", jwks)}
    server = serve_tls(routes, cert_path, key_path)
    try:
        issuer = f"https://127.0.0.1:{server.server_port}/realms/test"
        bundle = tmp_path / "bundle"
        previous = {"issuer": issuer, "expiresAt": int(time.time()) + 3600, "keys": [SIGNING_KEY]}
        bundle.write_text(json.dumps(previous), encoding="utf-8")
        reader = tmp_path / "consumer-view"
        os.link(bundle, reader)
        yield bundle, reader, {
            "SV_OIDC_ISSUER": issuer,
            "SSL_CERT_FILE": ca_path.as_posix(),
            "READER_VIEW": reader.as_posix(),
        }
    finally:
        server.shutdown()
        server.server_close()


READ_PINNED = 'sha256sum "$READER_VIEW"'


def test_publish_requires_reader_before_creating_files(tmp_path):
    bundle = tmp_path / "bundle"
    refused = run_reader(bundle)
    assert refused.returncode != 0
    assert "SV_OIDC_READER_SHA256_CMD" in refused.stderr
    assert list(tmp_path.iterdir()) == []


def test_publish_preserves_inode_and_updates_pinned_reader(publication):
    bundle, reader, settings = publication
    old = bundle.read_bytes()
    inode = bundle.stat().st_ino
    done = run_reader(bundle, command=READ_PINNED, **settings)
    assert done.returncode == 0, done.stderr
    assert bundle.stat().st_ino == inode and bundle.samefile(reader)
    assert reader.read_bytes() == bundle.read_bytes() != old
    assert json.loads(reader.read_bytes())["keys"][0]["kid"] == "new-signing-key"
    assert Path(f"{bundle}.prev").read_bytes() == old
    assert not Path(f"{bundle}.publish").exists()


def test_publish_with_missing_host_path_requires_remount(publication):
    bundle, reader, settings = publication
    old = reader.read_bytes()
    bundle.unlink()
    refused = run_reader(bundle, command=READ_PINNED, **settings)
    assert refused.returncode == 4 and "REMOUNT_REQUIRED" in refused.stderr
    assert reader.read_bytes() == old
    assert json.loads(bundle.read_bytes())["keys"][0]["kid"] == "new-signing-key"
    assert not bundle.samefile(reader)
    assert run_reader(bundle, "--verify", READ_PINNED, **settings).returncode == 4
    reader.unlink()
    os.link(bundle, reader)
    assert run_reader(bundle, "--verify", READ_PINNED, **settings).returncode == 0


def test_publish_rolls_back_when_matching_reader_exits_23(publication):
    bundle, reader, settings = publication
    old = reader.read_bytes()
    journal = Path(f"{bundle}.publish")
    log = bundle.with_name("reader-digests")
    refused = run_reader(
        bundle,
        command=READ_PINNED + ' | tee -a "$DIGEST_LOG"; exit 23',
        DIGEST_LOG=log.as_posix(),
        **settings,
    )
    assert refused.returncode == 1 and "not verified" in refused.stderr
    assert bundle.samefile(reader) and bundle.read_bytes() == reader.read_bytes() == old
    assert Path(f"{bundle}.prev").read_bytes() == old
    recorded = dict(line.split() for line in journal.read_text().splitlines())
    observed = [line.split()[0] for line in log.read_text().splitlines()]
    assert recorded["next"] != recorded["prev"]
    assert observed == [recorded["next"], hashlib.sha256(old).hexdigest()]
    assert run_reader(bundle, "--recover", READ_PINNED, **settings).returncode == 0
    assert not journal.exists()
