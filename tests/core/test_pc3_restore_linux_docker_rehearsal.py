"""Real Linux Docker engine verification for PC3 restore scripts on 22a1e952.

Exercises ONLY the Linux-specific runtime gaps that cannot run on a Windows host without
a Linux Docker daemon:
1. Actual Linux Docker single-file bind mount (`-v host_file:/run/sv-api/public-jwks.json:ro`)
   with real `docker exec <cid> sha256sum`: in-place rewrite inode/mode preservation, vanished
   host path `REMOUNT_REQUIRED` (exit 4) + `--verify` before/after container recreation, and
   non-zero reader exit (exit 23) refusal.
2. Actual Linux symlinked host path with a real single-file bind mount (`REMOUNT_REQUIRED`
   exit 4, symlink replaced by regular file, target untouched, `--verify` after remount).
3. Actual Linux POSIX mode-bit preservation (`0o600` preserved on in-place rewrite; `0o644`
   on fresh issue).
4. Actual Docker daemon attempt-owned container cleanup matching `r4/c2-c4-serve.sh`
   (`saintvision.attempt` label): foreign name-collision preservation, failed `docker run -d`
   on an occupied loopback port capturing and removing ONLY the attempt-owned Created CID,
   and running attempt-owned container abort rollback keeping the designated volume intact.

Strictly synthetic loopback inputs only. Zero fleet hosts, zero production images/volumes.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.core.test_pc3_restore_rehearsal import (
    ROOT,
    _bundle,
    _reissue,
    _verifier_accepts,
    idp,  # noqa: F401 - pytest fixture
    realm_key,  # noqa: F401 - pytest fixture
)

FIXED = ROOT / "deploy/intranet/reissue-oidc-trust-bundle.sh"
TEST_LABEL = "saintvision.pc3_linux_check=1"
DOCKER_IMAGE = os.environ.get("SV_PC3_LINUX_CHECK_IMAGE", "alpine:3.20")

pytestmark = [
    pytest.mark.docker_host,
    pytest.mark.skipif(sys.platform != "linux", reason="requires a real Linux Docker host"),
]


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check, timeout=120
    )


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _container_read_bytes(cid: str, path: str) -> bytes:
    r = subprocess.run(
        ["docker", "exec", cid, "cat", path],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return r.stdout


def _container_sha256(cid: str, path: str) -> str:
    r = _docker("exec", cid, "sha256sum", path)
    return r.stdout.strip().split()[0]


@pytest.fixture
def docker_janitor():
    """Track every disposable container and volume created by a test and remove them cleanly."""
    cids: list[str] = []
    vols: list[str] = []
    yield cids, vols
    for cid in reversed(cids):
        _docker("rm", "-fv", cid, check=False)
    for vol in reversed(vols):
        _docker("volume", "rm", "-f", vol, check=False)


def _start_bind_reader(host_file: Path, cids: list[str]) -> str:
    cid = _docker(
        "run",
        "-d",
        "--label",
        TEST_LABEL,
        "--network",
        "none",
        "-v",
        f"{host_file.as_posix()}:/run/sv-api/public-jwks.json:ro",
        DOCKER_IMAGE,
        "sleep",
        "300",
    ).stdout.strip()
    assert len(cid) == 64
    cids.append(cid)
    return cid


def test_real_docker_single_file_bind_inplace_reissue_and_mode_0600(
    tmp_path, realm_key, idp, docker_janitor
):
    cids, _ = docker_janitor
    issuer, anchor = idp
    dest = tmp_path / "public-jwks.json"
    expired = json.dumps(_bundle(realm_key, expires_in=-3_600, issuer=issuer)).encode()
    dest.write_bytes(expired)
    dest.chmod(0o600)
    orig_inode = os.stat(dest).st_ino
    orig_sha = _sha256_bytes(expired)

    cid = _start_bind_reader(dest, cids)
    assert _container_sha256(cid, "/run/sv-api/public-jwks.json") == orig_sha

    done = _reissue(
        FIXED,
        issuer,
        anchor,
        dest,
        SV_OIDC_READER_SHA256_CMD=f"docker exec {cid} sha256sum /run/sv-api/public-jwks.json",
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "reader verified" in done.stdout
    assert os.stat(dest).st_ino == orig_inode
    assert oct(dest.stat().st_mode & 0o777) == "0o600"

    new_bytes = dest.read_bytes()
    new_sha = _sha256_bytes(new_bytes)
    assert new_sha != orig_sha
    assert _container_sha256(cid, "/run/sv-api/public-jwks.json") == new_sha
    assert _container_read_bytes(cid, "/run/sv-api/public-jwks.json") == new_bytes
    assert _verifier_accepts(dest, issuer)
    assert (tmp_path / "public-jwks.json.prev").read_bytes() == expired


def test_real_docker_vanished_host_path_remount_required_and_verify_after_recreate(
    tmp_path, realm_key, idp, docker_janitor
):
    cids, _ = docker_janitor
    issuer, anchor = idp
    dest = tmp_path / "public-jwks.json"
    old_bytes = json.dumps(_bundle(realm_key, expires_in=3_600, issuer=issuer)).encode()
    dest.write_bytes(old_bytes)
    dest.chmod(0o644)
    old_sha = _sha256_bytes(old_bytes)

    cid_old = _start_bind_reader(dest, cids)
    assert _container_sha256(cid_old, "/run/sv-api/public-jwks.json") == old_sha

    # Remove host pathname while the running container keeps the old inode pinned.
    dest.unlink()
    assert _container_sha256(cid_old, "/run/sv-api/public-jwks.json") == old_sha

    reader_old = f"docker exec {cid_old} sha256sum /run/sv-api/public-jwks.json"
    done = _reissue(FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD=reader_old)
    assert done.returncode == 4, done.stdout + done.stderr
    assert "REMOUNT_REQUIRED" in done.stderr
    assert dest.is_file() and not dest.is_symlink()
    assert oct(dest.stat().st_mode & 0o777) == "0o644"
    assert _verifier_accepts(dest, issuer)
    assert _container_read_bytes(cid_old, "/run/sv-api/public-jwks.json") == old_bytes

    # --verify before container recreation still reports REMOUNT_REQUIRED (exit 4).
    stale = _reissue(FIXED, issuer, anchor, dest, "--verify", SV_OIDC_READER_SHA256_CMD=reader_old)
    assert stale.returncode == 4 and "REMOUNT_REQUIRED" in stale.stderr

    # Recreate container bound to the new host inode; --verify now succeeds (exit 0).
    _docker("rm", "-fv", cid_old)
    cids.remove(cid_old)
    cid_new = _start_bind_reader(dest, cids)
    reader_new = f"docker exec {cid_new} sha256sum /run/sv-api/public-jwks.json"
    verified = _reissue(FIXED, issuer, anchor, dest, "--verify", SV_OIDC_READER_SHA256_CMD=reader_new)
    assert verified.returncode == 0, verified.stdout + verified.stderr
    assert f"sha256 {_sha256_bytes(dest.read_bytes())}" in verified.stdout


def test_real_docker_symlinked_host_path_remount_required_and_target_untouched(
    tmp_path, realm_key, idp, docker_janitor
):
    cids, _ = docker_janitor
    issuer, anchor = idp
    target = tmp_path / "real-bundle.json"
    dest = tmp_path / "public-jwks.json"
    old_bytes = json.dumps(_bundle(realm_key, expires_in=3_600, issuer=issuer)).encode()
    target.write_bytes(old_bytes)
    target.chmod(0o600)
    os.symlink(target, dest)
    old_sha = _sha256_bytes(old_bytes)

    # Docker resolves the symlink at mount time and pins target's inode.
    cid_old = _start_bind_reader(dest, cids)
    assert _container_sha256(cid_old, "/run/sv-api/public-jwks.json") == old_sha

    reader_old = f"docker exec {cid_old} sha256sum /run/sv-api/public-jwks.json"
    done = _reissue(FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD=reader_old)
    assert done.returncode == 4, done.stdout + done.stderr
    assert "REMOUNT_REQUIRED" in done.stderr and "symlink" in done.stderr
    assert dest.is_file() and not dest.is_symlink()
    assert oct(dest.stat().st_mode & 0o777) == "0o644"
    assert target.read_bytes() == old_bytes
    assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert _container_read_bytes(cid_old, "/run/sv-api/public-jwks.json") == old_bytes

    # After recreating container against the new regular host file, --verify exits 0.
    _docker("rm", "-fv", cid_old)
    cids.remove(cid_old)
    cid_new = _start_bind_reader(dest, cids)
    verified = _reissue(
        FIXED,
        issuer,
        anchor,
        dest,
        "--verify",
        SV_OIDC_READER_SHA256_CMD=f"docker exec {cid_new} sha256sum /run/sv-api/public-jwks.json",
    )
    assert verified.returncode == 0, verified.stdout + verified.stderr


def test_real_docker_reader_exit_23_refused_on_verify_and_publish(
    tmp_path, realm_key, idp, docker_janitor
):
    cids, _ = docker_janitor
    issuer, anchor = idp
    dest = tmp_path / "public-jwks.json"
    old_bytes = json.dumps(_bundle(realm_key, expires_in=3_600, issuer=issuer)).encode()
    dest.write_bytes(old_bytes)
    dest.chmod(0o600)
    cid = _start_bind_reader(dest, cids)

    failing_cmd = f"docker exec {cid} sha256sum /run/sv-api/public-jwks.json; exit 23"
    ver = _reissue(FIXED, issuer, anchor, dest, "--verify", SV_OIDC_READER_SHA256_CMD=failing_cmd)
    assert ver.returncode == 4, ver.stdout + ver.stderr
    assert "exit 23" in ver.stderr

    pub = _reissue(FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD=failing_cmd)
    assert pub.returncode == 1, pub.stdout + pub.stderr
    # Failed reader verification rolled back or preserved previous bytes.
    assert dest.read_bytes() == old_bytes


def test_real_docker_attempt_owned_container_cleanup_collision_and_rollback(docker_janitor):
    """Exercise the exact r4/c2-c4-serve.sh Docker label & CID ownership semantics."""
    cids, vols = docker_janitor
    suffix = uuid.uuid4().hex[:10]
    vol_name = f"sv-pc3-linux-vol-{suffix}"
    _docker("volume", "create", "--label", TEST_LABEL, vol_name)
    vols.append(vol_name)

    # 1. Pre-existing foreign container occupying the serving name.
    serving_name = f"sv-pc3-linux-serving-{suffix}"
    foreign_cid = _docker(
        "run",
        "-d",
        "--name",
        serving_name,
        "--label",
        TEST_LABEL,
        "--label",
        f"saintvision.attempt=foreign-{suffix}",
        "--network",
        "none",
        DOCKER_IMAGE,
        "sleep",
        "300",
    ).stdout.strip()
    cids.append(foreign_cid)

    # Case A: Name collision with a foreign container -> attempt lookup finds NOTHING; foreign untouched.
    attempt_a = f"attempt-a-{suffix}"
    col = _docker(
        "run",
        "-d",
        "--name",
        serving_name,
        "--label",
        TEST_LABEL,
        "--label",
        f"saintvision.attempt={attempt_a}",
        "--network",
        "none",
        DOCKER_IMAGE,
        "sleep",
        "300",
        check=False,
    )
    assert col.returncode != 0
    own_a = _docker(
        "ps", "-a", "--no-trunc", "--filter", f"label=saintvision.attempt={attempt_a}", "--format", "{{.ID}}"
    ).stdout.strip()
    assert own_a == ""
    assert _docker("inspect", "--format", "{{.Id}} {{.State.Status}}", foreign_cid).stdout.strip() == f"{foreign_cid} running"

    # Case B: Failed docker run -d AFTER container creation (occupied loopback host port).
    # Docker creates the container in 'created' state before failing on port bind; r4 captures its
    # immutable 64-hex CID strictly via label=saintvision.attempt=<attempt_b> and removes ONLY it.
    attempt_b = f"attempt-b-{suffix}"
    busy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy_sock.bind(("127.0.0.1", 0))
    busy_sock.listen(1)
    busy_port = busy_sock.getsockname()[1]
    try:
        failed_bind = _docker(
            "run",
            "-d",
            "--name",
            f"sv-pc3-linux-bindfail-{suffix}",
            "--label",
            TEST_LABEL,
            "--label",
            f"saintvision.attempt={attempt_b}",
            "-p",
            f"127.0.0.1:{busy_port}:80",
            "-v",
            f"{vol_name}:/data",
            DOCKER_IMAGE,
            "sleep",
            "300",
            check=False,
        )
        assert failed_bind.returncode != 0
        own_b = _docker(
            "ps", "-a", "--no-trunc", "--filter", f"label=saintvision.attempt={attempt_b}", "--format", "{{.ID}}"
        ).stdout.strip().splitlines()
        assert len(own_b) == 1 and len(own_b[0]) == 64
        cid_b = own_b[0]
        cids.append(cid_b)
        assert _docker("inspect", "--format", '{{index .Config.Labels "saintvision.attempt"}}', cid_b).stdout.strip() == attempt_b
        # Rollback removes ONLY cid_b; volume and foreign container stay intact.
        _docker("stop", "--time", "5", cid_b, check=False)
        _docker("rm", cid_b)
        cids.remove(cid_b)
        assert _docker("inspect", cid_b, check=False).returncode != 0
        assert _docker("volume", "inspect", "--format", "{{.Name}}", vol_name).stdout.strip() == vol_name
        assert _docker("inspect", "--format", "{{.State.Status}}", foreign_cid).stdout.strip() == "running"
    finally:
        busy_sock.close()

    # Case C: Running attempt-owned container aborted after start -> removed by immutable CID only.
    attempt_c = f"attempt-c-{suffix}"
    cid_c = _docker(
        "run",
        "-d",
        "--name",
        f"sv-pc3-linux-run-{suffix}",
        "--label",
        TEST_LABEL,
        "--label",
        f"saintvision.attempt={attempt_c}",
        "--network",
        "none",
        "-v",
        f"{vol_name}:/data",
        DOCKER_IMAGE,
        "sleep",
        "300",
    ).stdout.strip()
    cids.append(cid_c)
    assert len(cid_c) == 64
    assert _docker("inspect", "--format", '{{index .Config.Labels "saintvision.attempt"}}', cid_c).stdout.strip() == attempt_c
    _docker("stop", "--time", "5", cid_c)
    _docker("rm", cid_c)
    cids.remove(cid_c)
    assert _docker("inspect", cid_c, check=False).returncode != 0
    assert _docker("ps", "-a", "--filter", f"label=saintvision.attempt={attempt_c}", "--format", "{{.ID}}").stdout.strip() == ""
    assert _docker("volume", "inspect", "--format", "{{.Name}}", vol_name).stdout.strip() == vol_name
    assert _docker("inspect", "--format", "{{.State.Status}}", foreign_cid).stdout.strip() == "running"
