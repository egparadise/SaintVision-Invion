"""Read-only inspection of role-release container and configuration identities."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any


SCHEMA = "role-release-inspection:1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")


class InspectionError(ValueError):
    pass


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise InspectionError(message)


def _manifest(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(value, dict) and value.get("schemaVersion") == SCHEMA, "manifest schema differs")
    _require(set(value) == {"schemaVersion", "sourceSha", "composeProject", "services", "configFiles"},
             "manifest fields differ")
    _require(isinstance(value.get("sourceSha"), str) and SHA.fullmatch(value["sourceSha"]),
             "sourceSha differs")
    _require(isinstance(value.get("composeProject"), str) and value["composeProject"].strip(),
             "composeProject is required")
    _require(isinstance(value.get("services"), dict) and value["services"], "services are required")
    _require(isinstance(value.get("configFiles"), dict), "configFiles must be an object")
    for name, service in value["services"].items():
        _require(isinstance(service, dict) and set(service) == {"container", "imageId"},
                 f"service {name} fields differ")
        _require(isinstance(service["container"], str) and service["container"].strip(),
                 f"service {name} container is required")
        _require(isinstance(service["imageId"], str) and IMAGE_ID.fullmatch(service["imageId"]),
                 f"service {name} imageId differs")
    for name, config in value["configFiles"].items():
        _require(isinstance(config, dict) and set(config) == {"path", "sha256"},
                 f"config {name} fields differ")
        _require(isinstance(config["path"], str) and config["path"].strip(), f"config {name} path is required")
        _require(isinstance(config["sha256"], str) and SHA256.fullmatch(config["sha256"]),
                 f"config {name} digest differs")
    return value


def _container(container: str) -> dict[str, Any]:
    template = "{{.Image}}|{{.State.Running}}|{{index .Config.Labels \"com.docker.compose.project\"}}|{{index .Config.Labels \"org.opencontainers.image.revision\"}}"
    result = subprocess.run(
        ["docker", "inspect", "--format", template, container],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if result.returncode:
        return {"container": container, "observed": False, "matches": False}
    image, running, project, revision = result.stdout.strip().split("|", 3)
    return {
        "container": container, "observed": True, "imageId": image,
        "running": running == "true", "composeProject": project,
        "revision": revision or None,
    }


def inspect(manifest: dict[str, Any]) -> dict[str, Any]:
    services = {}
    all_match = True
    for name, expected in manifest["services"].items():
        actual = _container(expected["container"])
        matches = (
            actual["observed"] and actual["running"]
            and actual["imageId"] == expected["imageId"]
            and actual["composeProject"] == manifest["composeProject"]
            and (actual["revision"] is None or actual["revision"] == manifest["sourceSha"])
        )
        actual["matches"] = matches
        actual["sourceShaBinding"] = (
            "REVISION_LABEL" if actual.get("revision") else "IMAGE_ID_VIA_SIGNED_MANIFEST"
        )
        services[name] = actual
        all_match = all_match and matches
    configs = {}
    for name, expected in manifest["configFiles"].items():
        path = Path(expected["path"])
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            configs[name] = {"observed": False, "matches": False}
            all_match = False
            continue
        matches = digest == expected["sha256"]
        configs[name] = {"observed": True, "sha256": digest, "matches": matches}
        all_match = all_match and matches
    return {
        "schemaVersion": "role-release-inspection-result:1",
        "status": "VERIFIED" if all_match else "DIFFERS",
        "sourceSha": manifest["sourceSha"], "composeProject": manifest["composeProject"],
        "services": services, "configFiles": configs,
        "operationalAcceptance": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect")
    inspect_parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = inspect(_manifest(args.manifest))
    except (InspectionError, OSError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
