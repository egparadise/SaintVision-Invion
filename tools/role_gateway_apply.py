"""Validate and apply or roll back only portal-owned gateway files."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import socket
import ssl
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


def _read(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=10, check=False,
                            env={**os.environ, "LC_ALL": "C"})
    output = result.stdout.strip()
    if result.returncode:
        reason = (output + " " + result.stderr).lower()
        if args[:2] == ("docker", "exec") and "executable file not found" in reason:
            raise ApplyError("cannot inspect gateway container: required executable missing")
        if any(word in reason for word in ("permission denied", "access denied", "authentication required",
                                            "operation not permitted")):
            raise ApplyError("insufficient permission for " + args[0])
        if any(word in reason for word in ("no such container", "no such object", "not-found",
                                            "does not exist", "could not be found", "not found", "no such file or directory")):
            raise ApplyError("gateway service or container name not found")
        if args[:2] == ("systemctl", "is-enabled") and output in {
                "disabled", "masked", "masked-runtime", "static", "indirect", "enabled-runtime"}:
            raise ApplyError("service not enabled at boot: " + args[2])
        if args[:2] == ("systemctl", "is-active") and output in {"inactive", "failed", "deactivating"}:
            raise ApplyError("service not running: " + args[2])
        raise ApplyError("cannot confirm gateway metadata: " + args[0])
    return output


def _address() -> str:
    value = os.environ.get("INV_GATEWAY_IPV4", "127.0.0.1")
    if value != "127.0.0.1":
        interfaces = json.loads(_read("ip", "-j", "-4", "address", "show", "up"))
        _require(any(addr["local"] == value and addr["scope"] == "global"
                     for interface in interfaces for addr in interface["addr_info"]),
                 "expected a local LAN IPv4 address")
    return value


UNSUPPORTED = "only Nginx gateways are supported; stop and obtain a separate procedure"
ABSENT = ".portal-absent.json"


def _absence(live: Path, directory: Path) -> dict[str, Any]:
    default = directory / MANAGED_FILES[0]
    return {"version": 1, "live": str(live), "cp": _digest(live / "cp-gateway.conf"),
            "default": _digest(default) if default.exists() else None}


def _validate_backup(live: Path, backup: Path) -> None:
    marker = backup / ABSENT
    if not marker.exists():
        _candidate(backup)
        return
    _require(backup.is_dir() and not backup.is_symlink() and
             all(item.name in {ABSENT, MANAGED_FILES[0]} and item.is_file() and not item.is_symlink()
                 for item in backup.iterdir()), "invalid API-only backup")
    _require(json.loads(marker.read_bytes()) == _absence(live, backup), "API-only backup differs")


def _persistent(path: Path) -> None:
    _require(path.is_absolute() and path.resolve(strict=True) == path, "expected real absolute path")
    _require(not any(path.is_relative_to(root) for root in ("/tmp", "/run", "/var/tmp", "/dev")),
             "temporary gateway path")
    _require(_read("findmnt", "-n", "-o", "FSTYPE", "-T", str(path))
             in {"ext4", "xfs", "btrfs", "zfs", "ext3"}, "unconfirmed persistent filesystem")


def _unit_file(name: str) -> Path:
    unit = Path(name)
    _require(unit.is_absolute() and unit.name == "nginx.service", "unexpected service path")
    real = unit.resolve(strict=True)
    _persistent(real)
    return real


def _service(unit: str) -> None:
    _require(_read("systemctl", "is-enabled", unit) == "enabled", "service not enabled at boot: " + unit)
    _require(_read("systemctl", "is-active", unit) == "active", "service not running: " + unit)


def _listener(pid: str, port: int, prefix: tuple[str, ...], address: str) -> None:
    # Match the master's open socket to a LISTEN inode in its own network namespace.
    _require(pid.isdecimal() and int(pid) > 0, "missing master PID")
    proc = "/proc/" + pid
    _require(_read(*prefix, "cat", proc + "/comm") == "nginx", UNSUPPORTED)
    _require(Path(_read(*prefix, "readlink", proc + "/exe")).name == "nginx", UNSUPPORTED)
    command = _read(*prefix, "cat", proc + "/cmdline").replace("\0", " ")
    _require("nginx: master process" in command and not re.search(r"\s-[cp]", command),
             "cannot confirm default nginx configuration")
    fds = _read(*prefix, "sh", "-c", f"for f in {proc}/fd/*; do readlink \"$f\" || :; done")
    sockets = set(re.findall(r"socket:\[(\d+)\]", fds))
    bind_hex = socket.inet_aton(address)[::-1].hex().upper()
    for line in _read(*prefix, "cat", proc + "/net/tcp").splitlines()[1:]:
        fields = line.split()
        if (len(fields) >= 10 and fields[3] == "0A" and fields[9] in sockets
                and fields[1] in {f"00000000:{port:04X}", f"{bind_hex}:{port:04X}"}):
            return
    raise ApplyError("gateway listener ownership not confirmed")


def inspect_manager(live: Path) -> dict[str, Any]:
    manager = os.environ.get("INV_GATEWAY_MANAGER", "")
    kind, _, name = manager.partition(":")
    _require(kind in {"container", "systemd"} and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name),
             "set INV_GATEWAY_MANAGER to container:NAME or systemd:nginx.service")
    if kind == "systemd":
        _require(name == "nginx.service", UNSUPPORTED)
    address = _address()
    config = Path("/etc/nginx/nginx.conf")
    assets = Path("/usr/share/nginx/portal-assets")
    if kind == "container":
        _service("docker.service")
        info = json.loads(_read("docker", "container", "inspect", name))[0]
        host = info["HostConfig"]
        restart = host["RestartPolicy"]["Name"]
        _require(info["Name"] == "/" + name, "container name not found")
        _require(info["State"]["Running"] is True, "container not running")
        prefix = ("docker", "exec", info["Id"])
        _require(_read(*prefix, "cat", "/proc/1/comm") == "nginx", UNSUPPORTED)
        _require(restart in {"always", "unless-stopped"}, "container restart disabled")
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        for dest in ("/etc/nginx/conf.d", "/usr/share/nginx", str(config), "/etc/nginx/certs"):
            mount = mounts.get(dest, {})
            _require(mount.get("Type") == "bind" and not any(d.startswith(dest + "/") for d in mounts),
                     "missing or shadowed persistent bind: " + dest)
            source = Path(mount["Source"])
            _persistent(source)
            if dest == str(config):
                config = source
            elif dest != "/etc/nginx/certs":
                _require(source == live, "live path mismatch")
        port = 443
        if host["NetworkMode"] != "host":
            ports = [key for key, bindings in info["NetworkSettings"]["Ports"].items()
                     if key.endswith("/tcp") and any(b["HostPort"] == "443" and b["HostIp"] in
                     {"0.0.0.0", address} for b in bindings or [])]
            _require(len(ports) == 1, "expected one published HTTPS port")
            port = int(ports[0].split("/")[0])
        _listener("1", port, prefix, address if host["NetworkMode"] == "host" else "0.0.0.0")
    else:
        _service(name)
        restart = "enabled"
        _listener(_read("systemctl", "show", "--property=MainPID", "--value", name), 443, (), address)
        _persistent(config.resolve(strict=True))
        _unit_file(_read("systemctl", "show", "--property=FragmentPath", "--value", name))
        _require(Path("/etc/nginx/conf.d").resolve(strict=True) == live and
                 assets.resolve(strict=False) == live / ASSETS and (assets.exists() or assets.is_symlink() or
                 assets.parent.resolve(strict=True) == live), "systemd live paths differ")
    _persistent(live)
    for path in live.rglob("*"):
        _require(not path.is_symlink() and not path.is_mount(), "unexpected live link or mount")
    _require((live / "cp-gateway.conf").is_file(), "missing live cp-gateway.conf")
    _require(not (live / MANAGED_FILES[0]).exists() or (live / MANAGED_FILES[0]).is_file(),
             "invalid default configuration")
    _require(re.search(r"(?m)^\s*include\s+/etc/nginx/conf\.d/\*\.conf\s*;", config.read_text()),
             "missing live configuration include")
    present = (live / "portal-gateway.conf").exists() or (live / ASSETS).exists()
    if present:
        for item in (*MANAGED_FILES, "portal-assets/index.html", "portal-assets/auth-config.js"):
            _require((live / item).is_file(), "missing live " + item)
        _require(re.search(r"(?m)^\s*root\s+/usr/share/nginx/portal-assets\s*;",
                           (live / "portal-gateway.conf").read_text()), "portal root differs")
    return {"manager": manager, "restart": restart, "persistent": True, "status": "INSPECTED",
            "address": address, "portalPresent": present}


def verify(live: Path, ca: Path, portal_cert: Path | None, api_cert: Path) -> dict[str, Any]:
    result = inspect_manager(live)
    _require(result["portalPresent"] == (portal_cert is not None), "unexpected portal installation state")
    context = ssl.create_default_context(cafile=str(ca))

    def fetch(host: str, cert: Path, path: str) -> bytes:
        expected = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
        with socket.create_connection((result["address"], 443), timeout=5) as raw:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                _require(tls.getpeercert(binary_form=True) == expected, "certificate mismatch " + host)
                tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                with http.client.HTTPResponse(tls) as response:
                    response.begin()
                    _require(response.status == 200, f"unexpected HTTP status {response.status} on {host}{path}")
                    body = response.read(4194305)
                    _require(0 < len(body) <= 4194304, "unexpected response size")
                    return body

    for asset in (REQUIRED_ASSETS if portal_cert else ()):
        body = fetch("portal.sv.lan", portal_cert, "/" if asset == "index.html" else "/" + asset)
        _require(body == (live / ASSETS / asset).read_bytes(), "portal content differs")
    ready = json.loads(fetch("cp.sv.lan", api_cert, "/readyz"))
    _require(isinstance(ready, dict) and ready.get("scope") == "authenticated-control-api"
             and ready.get("status") == "ready", "unexpected API readiness")
    return {**result, "status": "VERIFIED", "portal": result["portalPresent"], "api": True}


def apply(candidate: Path, live: Path, backup: Path, *, validate: str, postcheck: str,
          rollback: str, heartbeat: str) -> dict[str, Any]:
    _candidate(candidate)
    inspected = inspect_manager(live)
    _require(not backup.exists(), "backup path must not already exist")
    before_unmanaged = _unmanaged_digest(live)
    backup.mkdir(parents=True)
    _copy_managed(live, backup)
    if inspected.get("portalPresent") is False:
        (backup / ABSENT).write_text(json.dumps(_absence(live, backup)), encoding="utf-8")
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
    _validate_backup(live, backup)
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
    check = subparsers.add_parser("inspect")
    check.add_argument("--live", type=Path, required=True)
    probe = subparsers.add_parser("verify")
    for option in ("live", "ca", "portal-cert", "api-cert"):
        probe.add_argument("--" + option, type=Path, required=True)
    api_only = subparsers.add_parser("verify-api")
    api_only.set_defaults(portal_cert=None)
    for option in ("live", "ca", "api-cert"):
        api_only.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in {"inspect", "verify", "verify-api"}:
            result = (inspect_manager(args.live) if args.command == "inspect" else
                      verify(args.live, args.ca, args.portal_cert, args.api_cert))
            print(json.dumps(result, sort_keys=True))
            return 0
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
    except PermissionError:
        result = {"status": "REJECTED", "reason": "insufficient permission to inspect or apply gateway"}
    except (ApplyError, OSError, subprocess.SubprocessError) as error:
        result = {"status": "REJECTED", "reason": str(error), "operationalAcceptance": False}
    except (ValueError, IndexError, TypeError, KeyError, http.client.HTTPException):
        result = {"status": "REJECTED", "reason": "invalid gateway metadata or response"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"APPLIED", "ROLLED_BACK"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
