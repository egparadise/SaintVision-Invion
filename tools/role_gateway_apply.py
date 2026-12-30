"""Validate and apply or roll back only portal-owned gateway files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from typing import Any
from uuid import uuid4


MANAGED_FILES = ("default-gateway.conf", "portal-gateway.conf")
ASSETS = "portal-assets"
REQUIRED_ASSETS = ("index.html", "auth-config.js")
SHA = re.compile(r"[0-9a-f]{40}\Z")


class ApplyError(ValueError):
    pass


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ApplyError(message)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_digest(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            result[path.relative_to(root).as_posix()] = _digest(path)
    return result


def _unmanaged_digest(live: Path) -> dict[str, str]:
    return {
        name: digest for name, digest in _tree_digest(live).items()
        if name not in MANAGED_FILES and name != ASSETS and not name.startswith(ASSETS + "/")
    }


def _candidate(candidate: Path) -> None:
    _require(candidate.is_dir() and not candidate.is_symlink(), "candidate must be a real directory")
    for name in MANAGED_FILES:
        _require((candidate / name).is_file() and not (candidate / name).is_symlink(),
                 f"candidate {name} is required")
    for name in REQUIRED_ASSETS:
        _require((candidate / ASSETS / name).is_file() and not (candidate / ASSETS / name).is_symlink(),
                 f"candidate asset {name} is required")
    for path in candidate.rglob("*"):
        relative = path.relative_to(candidate).as_posix()
        _require(not path.is_symlink(), "candidate symlinks are forbidden")
        if path.is_file():
            _require(relative in MANAGED_FILES or relative.startswith(ASSETS + "/"),
                     f"unmanaged candidate file: {relative}")


def _run(command: str, *, live: Path, candidate: Path, backup: Path) -> None:
    result = subprocess.run(
        shlex.split(command), capture_output=True, text=True, timeout=90, check=False,
        env={**os.environ, "ROLE_LIVE_DIR": str(live), "ROLE_CANDIDATE_DIR": str(candidate),
             "ROLE_BACKUP_DIR": str(backup)},
    )
    _require(result.returncode == 0, f"validation command failed with exit {result.returncode}")


def _copy_file(source: Path, target: Path) -> None:
    staging = target.parent / f".{target.name}-{uuid4().hex}.tmp"
    try:
        shutil.copyfile(source, staging)
        os.replace(staging, target)
    finally:
        if staging.exists():
            staging.unlink()


def _swap_assets(source: Path, target: Path) -> None:
    if not source.exists():
        if target.exists():
            shutil.rmtree(target)
        return
    staging = target.parent / f".{ASSETS}-{uuid4().hex}.new"
    previous = target.parent / f".{ASSETS}-{uuid4().hex}.old"
    shutil.copytree(source, staging)
    try:
        if target.exists():
            os.replace(target, previous)
        os.replace(staging, target)
        if previous.exists():
            shutil.rmtree(previous)
    except OSError:
        if previous.exists() and not target.exists():
            os.replace(previous, target)
        raise
    finally:
        if staging.exists():
            shutil.rmtree(staging)
        if previous.exists():
            shutil.rmtree(previous)


def _copy_managed(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in MANAGED_FILES:
        if (source / name).exists():
            _copy_file(source / name, target / name)
        elif (target / name).exists():
            (target / name).unlink()
    _swap_assets(source / ASSETS, target / ASSETS)


def apply(candidate: Path, live: Path, backup: Path, *, validate: str, postcheck: str,
          rollback: str, heartbeat: str) -> dict[str, Any]:
    _candidate(candidate)
    _require(not backup.exists(), "backup path must not already exist")
    before_unmanaged = _unmanaged_digest(live)
    backup.mkdir(parents=True)
    _copy_managed(live, backup)
    receipt = {
        "schemaVersion": "role-gateway-apply:1", "status": "REJECTED",
        "managedFiles": list(MANAGED_FILES) + [ASSETS], "rollbackPreserved": True,
    }
    try:
        _run(validate, live=live, candidate=candidate, backup=backup)
        _run(heartbeat, live=live, candidate=candidate, backup=backup)
        staging = live.parent / f".role-release-{uuid4().hex}"
        try:
            _copy_managed(candidate, staging)
            _copy_managed(staging, live)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        _require(_unmanaged_digest(live) == before_unmanaged, "CP or Node mTLS files changed")
        _run(postcheck, live=live, candidate=candidate, backup=backup)
        _run(heartbeat, live=live, candidate=candidate, backup=backup)
        receipt["status"] = "APPLIED"
        receipt["configSha256"] = _tree_digest(live)
    except (ApplyError, OSError, subprocess.SubprocessError) as error:
        if before_unmanaged != _unmanaged_digest(live):
            receipt["status"] = "UNMANAGED_CHANGE_DETECTED"
            receipt["reason"] = str(error)
            return receipt
        try:
            _copy_managed(backup, live)
            _run(rollback, live=live, candidate=candidate, backup=backup)
            _run(heartbeat, live=live, candidate=candidate, backup=backup)
            _require(_unmanaged_digest(live) == before_unmanaged, "CP or Node mTLS files changed during rollback")
            receipt["status"] = "ROLLED_BACK"
        except (ApplyError, OSError, subprocess.SubprocessError) as rollback_error:
            receipt["status"] = "ROLLBACK_FAILED"
            receipt["rollbackFailure"] = str(rollback_error)
        receipt["reason"] = str(error)
    return receipt


def rollback_portal(live: Path, backup: Path, *, rollback: str, heartbeat: str) -> dict[str, Any]:
    _candidate(backup)
    before_unmanaged = _unmanaged_digest(live)
    receipt = {
        "schemaVersion": "role-gateway-apply:1", "status": "REJECTED",
        "managedFiles": list(MANAGED_FILES) + [ASSETS], "rollbackPreserved": True,
    }
    try:
        _copy_managed(backup, live)
        _run(rollback, live=live, candidate=backup, backup=backup)
        _run(heartbeat, live=live, candidate=backup, backup=backup)
        _require(_unmanaged_digest(live) == before_unmanaged, "CP or Node mTLS files changed")
        receipt["status"] = "ROLLED_BACK"
        receipt["configSha256"] = _tree_digest(live)
    except (ApplyError, OSError, subprocess.SubprocessError) as error:
        receipt["status"] = "ROLLBACK_FAILED"
        receipt["reason"] = str(error)
    return receipt


def _approval_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--live", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--rollback", required=True)
    parser.add_argument("--heartbeat", required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--approved-sha", required=True)
    parser.add_argument("--execute", action="store_true")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    apply_parser = subparsers.add_parser("apply")
    _approval_arguments(apply_parser)
    apply_parser.add_argument("--candidate", type=Path, required=True)
    apply_parser.add_argument("--validate", required=True)
    apply_parser.add_argument("--postcheck", required=True)
    rollback_parser = subparsers.add_parser("rollback")
    _approval_arguments(rollback_parser)
    args = parser.parse_args(argv)
    try:
        _require(args.execute, "--execute is required")
        _require(SHA.fullmatch(args.source_sha) is not None and args.approved_sha == args.source_sha,
                 "approved source SHA differs")
        if args.command == "apply":
            result = apply(args.candidate, args.live, args.backup, validate=args.validate,
                           postcheck=args.postcheck, rollback=args.rollback, heartbeat=args.heartbeat)
        else:
            result = rollback_portal(args.live, args.backup, rollback=args.rollback, heartbeat=args.heartbeat)
        result["sourceSha"] = args.source_sha
        result["operationalAcceptance"] = False
    except (ApplyError, OSError, subprocess.SubprocessError) as error:
        result = {"status": "REJECTED", "reason": str(error), "operationalAcceptance": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"APPLIED", "ROLLED_BACK"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
