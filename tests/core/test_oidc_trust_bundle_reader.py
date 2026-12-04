"""Verify the consumer-visible bytes of a published OIDC bundle on disposable files."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "deploy/intranet/reissue-oidc-trust-bundle.sh"
BASH = (Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin/bash.exe"
        if os.name == "nt" else shutil.which("bash"))
pytestmark = pytest.mark.skipif(not BASH or not Path(BASH).exists(), reason="requires POSIX bash")


def run_reader(path, mode, command):
    env = {
        **os.environ,
        "SV_OIDC_ISSUER": "https://issuer.invalid",
        "SV_OIDC_BUNDLE": path.as_posix(),
        "SV_OIDC_READER_SHA256_CMD": command,
        "PATH": str(Path(BASH).parent) + os.pathsep + os.environ["PATH"],
    }
    return subprocess.run([BASH, SCRIPT.as_posix(), mode], env=env, text=True,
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
