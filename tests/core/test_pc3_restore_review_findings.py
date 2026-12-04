"""Regressions for the independent review of 6ac79a4b (``.work/pc3-independent-task_8bfa044b8a03``).

Each finding is first reproduced on the reviewed code (6ac79a4b's reissue script, r2's
C2-C4) and then shown fixed (the reissue script at this commit, r3's C2-C4). Synthetic
fixtures only: hard links stand in for the pinned single-file bind, ``fakeops.py`` for
Docker/PostgreSQL, a loopback issuer with throwaway TLS material for the IdP.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.core.test_pc3_restore_rehearsal import (  # noqa: F401  (fixtures)
    BASE,
    BASH,
    EPOCH,
    MANIFEST,
    REHEARSAL,
    RETAINED,
    ROOT,
    SERVING,
    TENANT,
    Ops,
    _assert_rolled_back,
    _bundle,
    _c1,
    _new_volume,
    _reissue,
    _serve,
    _verifier_accepts,
    designation_for,
    idp,
    ops,
    realm_key,
    write_designation,
)

pytestmark = pytest.mark.skipif(BASH is None, reason="needs a POSIX bash (Git Bash on Windows)")
FIXED = ROOT / "deploy" / "intranet" / "reissue-oidc-trust-bundle.sh"
FOREIGN_EPOCH = "00000000-0000-4000-8000-000000000001"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _reviewed_reissue() -> Path:
    blob = subprocess.run(
        ["git", "-C", str(ROOT), "show", "6ac79a4b:deploy/intranet/reissue-oidc-trust-bundle.sh"],
        capture_output=True,
        check=True,
    ).stdout
    copy = ROOT / "deploy" / "intranet" / f".reissue-6ac79a4b-{os.getpid()}.sh"
    copy.write_bytes(blob)
    return copy


def _cat_fault(tmp_path: Path, fault: str) -> str:
    """A ``cat`` that writes 8 bytes of the staged bundle and then faults (review's injection)."""
    shims = tmp_path / "shims"
    shims.mkdir(exist_ok=True)
    shim = shims / "cat"
    shim.write_text(
        '#!/bin/sh\ncase "$1" in *.new.*) /usr/bin/head -c 8 "$1"; '
        + fault
        + '; exit 1;; esac\nexec /usr/bin/cat "$@"\n',
        newline="\n",
    )
    shim.chmod(0o755)
    return str(shims)


@pytest.fixture
def published(tmp_path, realm_key, idp):
    """A live bundle (valid for 1 h), its pinned reader view, and the issuer."""
    issuer, anchor = idp
    dest = tmp_path / "config" / "public-jwks.json"
    dest.parent.mkdir()
    old = json.dumps(_bundle(realm_key, expires_in=3_600, issuer=issuer)).encode()
    dest.write_bytes(old)
    view = tmp_path / "pinned-view.json"
    os.link(dest, view)
    return issuer, anchor, dest, view, old


def _journal(dest: Path) -> Path:
    return dest.with_name(dest.name + ".publish")


# --- Finding 1: interrupted in-place trust publication -------------------------------------------


def test_f1_reviewed_script_leaves_the_pinned_reader_torn_after_an_interrupted_write(
    tmp_path, published
):
    issuer, anchor, dest, view, old = published
    script = _reviewed_reissue()
    try:
        done = _reissue(
            script, issuer, anchor, dest, prepend=_cat_fault(tmp_path, 'kill -TERM "$PPID"')
        )
    finally:
        script.unlink()
    assert done.returncode != 0
    assert len(view.read_bytes()) == 8  # the defect: the reader is left with a torn bundle


@pytest.mark.parametrize("fault", ["true", 'kill -TERM "$PPID"', 'kill -INT "$PPID"'])
def test_f1_failed_or_interrupted_write_restores_and_verifies_the_reader(
    tmp_path, published, fault
):
    issuer, anchor, dest, view, old = published
    inode = os.stat(dest).st_ino
    done = _reissue(FIXED, issuer, anchor, dest, prepend=_cat_fault(tmp_path, fault), reader=view)
    assert done.returncode != 0 and "previous bundle restored and verified" in done.stderr
    assert view.read_bytes() == old and os.stat(dest).st_ino == inode
    assert _verifier_accepts(view, issuer)
    assert not _journal(dest).exists() and dest.with_name(dest.name + ".prev").read_bytes() == old
    assert not list(dest.parent.glob("public-jwks.json.new.*"))


def test_f1_killed_publisher_is_repaired_at_the_next_start(tmp_path, published):
    """SIGKILL cannot be trapped: the journal survives and the next start settles it."""
    issuer, anchor, dest, view, old = published
    killed = _reissue(
        FIXED, issuer, anchor, dest, prepend=_cat_fault(tmp_path, 'kill -KILL "$PPID"'), reader=view
    )
    assert killed.returncode != 0
    assert _journal(dest).exists() and len(view.read_bytes()) == 8
    assert not _verifier_accepts(view, issuer)  # a torn bundle fails closed, never half-trusted
    recovered = _reissue(FIXED, issuer, anchor, dest, "--recover", reader=view)
    assert recovered.returncode == 0, recovered.stderr
    assert "rolled back to the previous bundle" in recovered.stdout
    assert view.read_bytes() == old and not _journal(dest).exists()
    assert _verifier_accepts(view, issuer)


def test_f1_every_run_recovers_before_publishing(tmp_path, published):
    issuer, anchor, dest, view, old = published
    _reissue(
        FIXED, issuer, anchor, dest, prepend=_cat_fault(tmp_path, 'kill -KILL "$PPID"'), reader=view
    )
    assert _journal(dest).exists()
    done = _reissue(
        FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD=f"sha256sum '{view.as_posix()}'"
    )
    assert done.returncode == 0, done.stderr
    assert "recovered:" in done.stdout and "reader verified" in done.stdout
    assert view.read_bytes() != old and _verifier_accepts(view, issuer)
    assert not _journal(dest).exists()


def test_f1_a_completed_publish_is_settled_forward(tmp_path, published):
    issuer, anchor, dest, view, old = published
    prev = dest.with_name(dest.name + ".prev")
    prev.write_bytes(b'{"older": true}\n')
    _journal(dest).write_text(f"prev {_sha(prev)}\nnext {_sha(dest)}\n", newline="\n")
    done = _reissue(FIXED, issuer, anchor, dest, "--recover", reader=view)
    assert done.returncode == 0 and "had completed" in done.stdout
    assert view.read_bytes() == old and not _journal(dest).exists()


@pytest.mark.parametrize("prev_bytes", [None, b"not the recorded previous bundle"])
def test_f1_an_unprovable_previous_bundle_keeps_the_journal_and_writes_nothing(
    tmp_path, published, prev_bytes
):
    issuer, anchor, dest, view, old = published
    torn = old[:8]
    dest.write_bytes(torn)
    prev = dest.with_name(dest.name + ".prev")
    if prev_bytes is not None:
        prev.write_bytes(prev_bytes)
    _journal(dest).write_text(
        f"prev {hashlib.sha256(old).hexdigest()}\nnext {'0' * 64}\n", newline="\n"
    )
    done = _reissue(FIXED, issuer, anchor, dest, reader=view)
    assert done.returncode == 3 and "cannot be settled" in done.stderr
    assert view.read_bytes() == torn and _journal(dest).exists()


def test_f1_a_reader_that_does_not_see_the_new_bundle_fails_the_publish(tmp_path, published):
    issuer, anchor, dest, view, old = published
    stale = tmp_path / "stale-reader.json"  # a reader on a different inode (for example a copy)
    stale.write_bytes(old)
    done = _reissue(
        FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD=f"sha256sum '{stale.as_posix()}'"
    )
    assert done.returncode == 1 and "not verified" in done.stderr
    assert dest.read_bytes() == old and view.read_bytes() == old
    assert not _journal(dest).exists()


# --- Finding 2: the C4 receipt is bound to the designated epoch, tenant and schema ---------------


def test_f2_reviewed_r2_accepts_a_foreign_epoch_receipt(ops):
    assert _c1(ops).returncode == 0
    ops.state["epoch"] = FOREIGN_EPOCH
    done = _serve(ops, "r2", RETAINED)
    assert done.returncode == 0 and "C2_C4_DONE" in done.stdout  # the defect


@pytest.mark.parametrize(
    "rows, reason",
    [
        ({"epochRows": [FOREIGN_EPOCH]}, "C4_EPOCH_MISMATCH"),
        ({"epochRows": []}, "C4_EPOCH_MISMATCH"),
        ({"epochRows": [EPOCH, EPOCH]}, "C4_EPOCH_MISMATCH"),
        ({"epochRows": [EPOCH, FOREIGN_EPOCH]}, "C4_EPOCH_MISMATCH"),
        ({"tenantRows": []}, "C4_TENANT_MISMATCH"),
        ({"tenantRows": [TENANT, TENANT]}, "C4_TENANT_MISMATCH"),
        ({"tenantRows": [FOREIGN_EPOCH]}, "C4_TENANT_MISMATCH"),
        ({"alembicRows": ["0041"]}, "C4_SCHEMA_MISMATCH"),
        ({"alembicRows": []}, "C4_SCHEMA_MISMATCH"),
        ({"alembicRows": ["0042", "0043"]}, "C4_SCHEMA_MISMATCH"),
    ],
)
def test_f2_missing_duplicate_or_conflicting_identity_rows_abort_and_roll_back(ops, rows, reason):
    assert _c1(ops).returncode == 0
    ops.state.update(rows)
    done = _serve(ops, "r4", _new_volume(ops))
    _assert_rolled_back(ops, done, reason)


# --- Finding 3: the serving copy is bound to the designated source ------------------------------


def test_f3_reviewed_r2_serves_the_historical_copy_when_named(ops):
    assert _c1(ops).returncode == 0
    done = _serve(ops, "r2", RETAINED)
    assert done.returncode == 0 and ops.state["containers"][SERVING]["mounts"] == [RETAINED]


def _no_serving_run(ops) -> bool:
    return not [c for c in ops.calls() if c[:2] == ["docker", "run"] and "-d" in c]


def test_f3_an_undesignated_volume_is_refused_before_start(ops):
    assert _c1(ops).returncode == 0
    env = write_designation(ops, designation_for(ops, _new_volume(ops)))
    done = ops.run(REHEARSAL / "r4" / "c2-c4-serve.sh", SV_SERVING_VOLUME=RETAINED, **env)
    assert done.returncode == 9 and f"SERVING_VOLUME_NOT_DESIGNATED {RETAINED}" in done.stdout
    assert _no_serving_run(ops)


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"manifest": f"{MANIFEST} 2176", "checkpoint": "0/257428B8"}, "VOLUME_MANIFEST_MISMATCH"),
        ({"checkpoint": "0/257428B8"}, "CHECKPOINT_MISMATCH"),
        ({"source": "sv-restore-check-000000000000"}, "VOLUME_SOURCE_MISMATCH"),
        ({"epoch": FOREIGN_EPOCH}, "VOLUME_EPOCH_MISMATCH"),
        ({"sysid": "7704600553920417826"}, "SYSID"),
    ],
)
def test_f3_a_copy_that_differs_from_its_approved_receipt_is_not_started(ops, changes, reason):
    """The retained copy shares the purpose label and system ID with a fresh copy; the
    manifest and checkpoint in the approved receipt tell them apart."""
    assert _c1(ops).returncode == 0
    done = _serve(ops, "r4", designation=designation_for(ops, RETAINED, **changes))
    assert done.returncode == 9 and f"ABORT {reason}" in done.stdout
    assert _no_serving_run(ops) and SERVING not in ops.state["containers"]


def test_f3_root_may_designate_the_retained_copy_with_its_own_receipt(ops):
    done = _serve(ops, "r4", RETAINED)
    assert done.returncode == 0 and "C4_BOUND" in done.stdout
    assert ops.state["containers"][SERVING]["mounts"] == [RETAINED]


@pytest.mark.parametrize(
    "tamper, reason",
    [
        (lambda d, env: env.update(SV_DESIGNATION_SHA256="0" * 64), "DESIGNATION_NOT_PINNED"),
        (lambda d, env: d.update(extra="1"), "DESIGNATION_INVALID"),
        (lambda d, env: d.update(epoch="not-a-uuid"), "DESIGNATION_INVALID"),
        (lambda d, env: d.update(servingVolume="x; docker rm -f all"), "DESIGNATION_INVALID"),
    ],
)
def test_f3_the_designation_must_be_pinned_and_well_formed(ops, tamper, reason):
    designation = designation_for(ops, RETAINED)
    env: dict[str, str] = {}
    tamper(designation, env)
    pinned = write_designation(ops, designation)
    pinned.update(env)
    done = ops.run(REHEARSAL / "r4" / "c2-c4-serve.sh", **pinned)
    assert done.returncode == 9 and f"ABORT {reason}" in done.stdout
    assert not [
        c for c in ops.calls() if c[:2] in (["docker", "run"], ["docker", "stop"], ["docker", "rm"])
    ]


# --- Finding 4: cleanup only of the immutable container ID this attempt created ------------------


def _docker_wrapper(ops: Ops, on_run_d: str) -> None:
    """Interpose on ``docker run -d`` (review's collision technique); everything else -> fakeops."""
    wrapper = ops.root / "interpose.py"
    wrapper.write_text(
        "import json, os, subprocess, sys\nfrom pathlib import Path\n"
        "state = Path(os.environ['FAKEOPS_STATE'])\n"
        "if sys.argv[1:3] == ['run', '-d']:\n"
        "    j = json.loads(state.read_text())\n" + on_run_d + "\n"
        "sys.exit(subprocess.call([sys.executable, sys.argv[-1], 'docker', *sys.argv[1:-1]]))\n",
        encoding="utf-8",
    )
    py = Path(sys.executable).as_posix()
    fake = (REHEARSAL / "fakeops.py").as_posix()
    ops._shim("docker", f'exec "{py}" "{wrapper.as_posix()}" "$@" "{fake}"\n')


COLLISION = """    j['containers'][j['servingName']] = {'id': 'unrelated-attempt', 'status': 'running',
        'mounts': [list(j['volumes'])[0]], 'ports': {}, 'labels': {}}
    state.write_text(json.dumps(j))
    print('synthetic name collision', file=sys.stderr)
    sys.exit(125)"""


def test_f4_reviewed_r2_removes_a_foreign_container_after_a_name_collision(ops):
    _docker_wrapper(ops, COLLISION)
    done = _serve(ops, "r2", RETAINED)
    assert done.returncode == 9 and SERVING not in ops.state["containers"]  # the defect


def test_f4_a_failed_create_with_no_owned_id_preserves_the_named_occupant(ops):
    _docker_wrapper(ops, COLLISION)
    done = _serve(ops, "r4", RETAINED)
    assert done.returncode == 9 and "ABORT RUN_FAILED 125" in done.stdout
    assert (
        "ROLLBACK_NO_OWNED_CONTAINER" in done.stdout and "occupant=unrelated-attempt" in done.stdout
    )
    assert ops.state["containers"][SERVING]["id"] == "unrelated-attempt"
    assert ops.state["containers"][SERVING]["status"] == "running"
    assert not [c for c in ops.calls() if c[:2] in (["docker", "stop"], ["docker", "rm"])]


def test_f4_an_id_that_does_not_carry_this_attempt_is_never_cleaned_up(ops):
    foreign = "f" * 64
    _docker_wrapper(
        ops,
        f"""    j['containers'][j['servingName']] = {{'id': '{foreign}', 'status': 'running',
        'mounts': [list(j['volumes'])[0]], 'ports': {{}}, 'labels': {{'saintvision.attempt': 'other'}}}}
    state.write_text(json.dumps(j))
    print('{foreign}')
    sys.exit(0)""",
    )
    done = _serve(ops, "r4", RETAINED)
    assert done.returncode == 9 and f"ABORT CONTAINER_NOT_OURS {foreign}" in done.stdout
    assert ops.state["containers"][SERVING]["id"] == foreign
    assert not [c for c in ops.calls() if c[:2] in (["docker", "stop"], ["docker", "rm"])]


def test_f4_an_unproven_run_output_cleans_up_nothing(ops):
    _docker_wrapper(ops, "    print('Warning: something odd')\n    sys.exit(0)")
    done = _serve(ops, "r4", RETAINED)
    assert done.returncode == 9 and "ABORT RUN_ID_UNPROVEN" in done.stdout
    assert not [c for c in ops.calls() if c[:2] in (["docker", "stop"], ["docker", "rm"])]


def test_f4_every_inspection_and_cleanup_targets_the_captured_id(ops):
    ops.state["psqlExit"] = 2  # forces the rollback after a genuine start
    done = _serve(ops, "r4", RETAINED)
    assert done.returncode == 9 and "ROLLBACK_CONTAINER_REMOVED" in done.stdout
    targeted = [
        c[-1] if c[1] in ("stop", "rm", "logs") else next(a for a in c[2:] if not a.startswith("-"))
        for c in ops.calls()
        if c[0] == "docker" and len(c) > 2 and c[1] in ("exec", "stop", "rm", "logs")
    ]
    assert targeted and all(
        len(ref) == 64 and set(ref) <= set("0123456789abcdef") for ref in targeted
    )
    assert SERVING not in targeted


# --- Retest of 018d4c80 (.work/pc3-independent-task_ef7a7c2757b6) ------------------------------
# A: a vanished host path published a new file and reported success without the pinned reader.
# B: r3 hashed the designation by path and reopened it to parse.


def _script_at(rev: str) -> Path:
    blob = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{rev}:deploy/intranet/reissue-oidc-trust-bundle.sh"],
        capture_output=True,
        check=True,
    ).stdout
    copy = ROOT / "deploy" / "intranet" / f".reissue-{rev}-{os.getpid()}.sh"
    copy.write_bytes(blob)
    return copy


def test_a_reviewed_script_reports_success_for_a_vanished_host_path(published):
    issuer, anchor, dest, view, old = published
    dest.unlink()
    script = _script_at("018d4c80")
    try:
        done = _reissue(script, issuer, anchor, dest, reader=view)
    finally:
        script.unlink()
    assert done.returncode == 0 and _sha(dest) != _sha(view)  # the defect: success, reader stale


def test_a_vanished_host_path_requires_a_remount_and_keeps_the_readers_bytes(published):
    issuer, anchor, dest, view, old = published
    dest.unlink()
    done = _reissue(FIXED, issuer, anchor, dest, reader=view)
    assert done.returncode == 4 and "REMOUNT_REQUIRED" in done.stderr
    assert "host path was missing" in done.stderr and "--verify" in done.stderr
    assert "reader verified" not in done.stdout and "issued" not in done.stdout
    assert view.read_bytes() == old and _verifier_accepts(view, issuer)  # last usable bytes
    assert _verifier_accepts(dest, issuer)  # the new host file is ready for the remount
    stale = _reissue(FIXED, issuer, anchor, dest, "--verify", reader=view)
    assert stale.returncode == 4 and "REMOUNT_REQUIRED" in stale.stderr
    view.unlink()
    os.link(dest, view)  # the operator recreates the reader on the new host file
    verified = _reissue(FIXED, issuer, anchor, dest, "--verify", reader=view)
    assert verified.returncode == 0 and f"sha256 {_sha(dest)}" in verified.stdout


def test_a_symlinked_host_path_is_not_success_unless_the_reader_follows(tmp_path, published):
    issuer, anchor, dest, view, old = published
    target = dest.with_name("real-bundle.json")
    os.replace(dest, target)  # view stays linked to the target's inode
    try:
        os.symlink(target, dest)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need privileges on this host")
    done = _reissue(FIXED, issuer, anchor, dest, reader=view)
    assert done.returncode == 4 and "symlink" in done.stderr
    assert target.read_bytes() == old and view.read_bytes() == old


def test_a_the_reader_command_is_required(published):
    issuer, anchor, dest, view, old = published
    done = _reissue(FIXED, issuer, anchor, dest, SV_OIDC_READER_SHA256_CMD="")
    assert done.returncode != 0 and "SV_OIDC_READER_SHA256_CMD" in done.stderr
    assert dest.read_bytes() == old and not list(dest.parent.glob("public-jwks.json.new.*"))


def test_a_first_issue_succeeds_only_when_the_reader_sees_it(tmp_path, realm_key, idp):
    issuer, anchor = idp
    dest = tmp_path / "fresh" / "public-jwks.json"
    dest.parent.mkdir()
    done = _reissue(FIXED, issuer, anchor, dest)  # the reader is the host file itself
    assert done.returncode == 0 and "reader verified" in done.stdout
    assert _verifier_accepts(dest, issuer)


def test_a_journal_recovery_still_verifies_the_pinned_reader(tmp_path, published):
    issuer, anchor, dest, view, old = published
    _reissue(
        FIXED, issuer, anchor, dest, prepend=_cat_fault(tmp_path, 'kill -KILL "$PPID"'), reader=view
    )
    assert _journal(dest).exists()
    stale = tmp_path / "other-reader.json"
    stale.write_bytes(b"{}")
    refused = _reissue(FIXED, issuer, anchor, dest, "--recover", reader=stale)
    assert refused.returncode == 3 and _journal(dest).exists()  # restored bytes, unverified reader
    recovered = _reissue(FIXED, issuer, anchor, dest, "--recover", reader=view)
    assert recovered.returncode == 0 and view.read_bytes() == old and not _journal(dest).exists()


def _swap_shim(ops: Ops, tool: str, real: str, when: str) -> Path:
    """Replace the designation file around one tool call; log each call's arguments."""
    log = ops.root / f"{tool}.args"
    swap, target = (ops.root / "swap.json").as_posix(), (ops.root / "designation.json").as_posix()
    before = f'cp "{swap}" "{target}"\n' if when == "before" else ""
    after = f'cp "{swap}" "{target}"\n' if when == "after" else ""
    ops._shim(
        tool,
        f'echo "$@" >> "{log.as_posix()}"\n{before}"{real}" "$@"\nrc=$?\n'
        f'case "$*" in *designation.json*) {after};; esac\nexit $rc\n',
    )
    return log


def _real(tool: str) -> str:
    if os.name == "nt":
        return (Path(BASH).parent / f"{tool}.exe").as_posix()
    return f"/usr/bin/{tool}"


def _fresh_with_swap(ops: Ops) -> tuple[str, dict]:
    assert _c1(ops).returncode == 0
    fresh = _new_volume(ops)
    env = write_designation(ops, designation_for(ops, fresh))  # Root approved the fresh copy
    (ops.root / "swap.json").write_text(  # a valid designation of a different copy
        json.dumps(designation_for(ops, RETAINED), sort_keys=True), encoding="utf-8", newline="\n"
    )
    return fresh, env


def test_b_reviewed_r3_parses_bytes_other_than_the_ones_it_hashed(ops):
    fresh, env = _fresh_with_swap(ops)
    _swap_shim(ops, "sha256sum", _real("sha256sum"), "after")
    done = ops.run(REHEARSAL / "r3" / "c2-c4-serve.sh", **env)
    assert done.returncode == 0  # the defect: pinned digest was the fresh copy's
    assert ops.state["containers"][SERVING]["mounts"] == [RETAINED] != [fresh]


def test_b_r4_hashes_and_parses_one_snapshot(ops):
    fresh, env = _fresh_with_swap(ops)
    log = _swap_shim(ops, "sha256sum", _real("sha256sum"), "after")
    done = ops.run(REHEARSAL / "r4" / "c2-c4-serve.sh", **env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert ops.state["containers"][SERVING]["mounts"] == [fresh]
    assert f"designation={env['SV_DESIGNATION_SHA256']}" in done.stdout
    assert "designation.json" not in (log.read_text() if log.exists() else "")


def test_b_a_replacement_before_the_read_fails_the_pin(ops):
    fresh, env = _fresh_with_swap(ops)
    py = Path(sys.executable).as_posix()
    _swap_shim(ops, "python3", py, "before")
    done = ops.run(REHEARSAL / "r4" / "c2-c4-serve.sh", **env)
    assert done.returncode == 9 and "ABORT DESIGNATION_NOT_PINNED" in done.stdout
    assert not [c for c in ops.calls() if c[:2] == ["docker", "run"] and "-d" in c]


def test_b_a_replacement_after_the_read_changes_nothing(ops):
    fresh, env = _fresh_with_swap(ops)
    swap, target = ops.root / "swap.json", ops.root / "designation.json"
    _docker_wrapper(  # the first docker call after the designation read replaces the file
        ops,
        f"    pass\nimport shutil\nshutil.copyfile(r'{swap}', r'{target}')",
    )
    done = ops.run(REHEARSAL / "r4" / "c2-c4-serve.sh", **env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert target.read_bytes() == swap.read_bytes()  # the file really was replaced
    assert ops.state["containers"][SERVING]["mounts"] == [fresh]
    assert f"designation={env['SV_DESIGNATION_SHA256']}" in done.stdout


# --- Retest of dcf60c07: the reader's exit status ------------------------------------------------
# A reader that printed the matching digest and then exited 23 made publish and --verify succeed.


def _reader(view: Path, exit_code: int = 0, extra: str = "") -> dict[str, str]:
    command = f"sha256sum '{view.as_posix()}'{extra}; exit {exit_code}"
    return {"SV_OIDC_READER_SHA256_CMD": command}


@pytest.mark.parametrize("mode", ["publish", "verify"])
def test_c_reviewed_script_trusts_a_failing_reader_that_prints_the_digest(published, mode):
    issuer, anchor, dest, view, old = published
    script = _script_at("dcf60c07")
    try:
        args = ("--verify",) if mode == "verify" else ()
        done = _reissue(script, issuer, anchor, dest, *args, **_reader(view, 23))
    finally:
        script.unlink()
    assert done.returncode == 0  # the defect: exit 23 ignored, matching stdout accepted


def test_c_publish_refuses_a_failing_reader_even_when_it_prints_the_new_digest(published):
    issuer, anchor, dest, view, old = published
    done = _reissue(FIXED, issuer, anchor, dest, **_reader(view, 23))
    assert done.returncode != 0 and "reader verified" not in done.stdout
    assert "not verified" in done.stderr
    assert view.read_bytes() == old  # the previous bytes were written back
    # The failing reader cannot confirm the restore either, so the journal is kept for a
    # recovery with a working reader.
    assert _journal(dest).exists()
    settled = _reissue(FIXED, issuer, anchor, dest, "--recover", **_reader(view))
    assert settled.returncode == 0 and not _journal(dest).exists() and view.read_bytes() == old


def test_c_verify_refuses_a_failing_reader_even_when_it_prints_the_digest(published):
    issuer, anchor, dest, view, old = published
    done = _reissue(FIXED, issuer, anchor, dest, "--verify", **_reader(view, 23))
    assert done.returncode == 4 and "REMOUNT_REQUIRED" in done.stderr
    assert "failed reader command (exit 23)" in done.stderr
    assert "verified:" not in done.stdout


def test_c_recovery_refuses_a_failing_reader(tmp_path, published):
    issuer, anchor, dest, view, old = published
    _reissue(
        FIXED, issuer, anchor, dest, prepend=_cat_fault(tmp_path, 'kill -KILL "$PPID"'), reader=view
    )
    refused = _reissue(FIXED, issuer, anchor, dest, "--recover", **_reader(view, 23))
    assert refused.returncode == 3 and _journal(dest).exists()


def test_c_vanished_path_with_a_failing_reader_names_the_failure(published):
    issuer, anchor, dest, view, old = published
    dest.unlink()
    done = _reissue(FIXED, issuer, anchor, dest, **_reader(view, 23))
    assert done.returncode == 4 and "failed reader command (exit 23)" in done.stderr
    assert view.read_bytes() == old


def test_c_ambiguous_reader_output_is_refused(tmp_path, published):
    issuer, anchor, dest, view, old = published
    other = tmp_path / "other.json"
    other.write_bytes(b"{}")
    done = _reissue(
        FIXED,
        issuer,
        anchor,
        dest,
        "--verify",
        **_reader(view, 0, f"; sha256sum '{other.as_posix()}'"),
    )
    assert done.returncode == 4 and "no single digest" in done.stderr


@pytest.mark.parametrize("mode", ["publish", "verify"])
def test_c_successful_control_with_the_same_output_and_exit_0(published, mode):
    issuer, anchor, dest, view, old = published
    args = ("--verify",) if mode == "verify" else ()
    done = _reissue(FIXED, issuer, anchor, dest, *args, **_reader(view, 0))
    assert done.returncode == 0, done.stderr
    if mode == "publish":
        assert "reader verified" in done.stdout and view.read_bytes() != old
        assert _verifier_accepts(view, issuer)
    else:
        assert f"verified: the reader serves" in done.stdout and view.read_bytes() == old
