"""Read-only inspection of role-release containers, database identity, and configuration."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any
from uuid import UUID

import psycopg


SCHEMA = "role-release-inspection:1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")


class InspectionError(ValueError):
    pass


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise InspectionError(message)


PRODUCT = {"control-plane", "worker", "observer"}
CANDIDATE = PRODUCT | {"postgres", "minio"}
LEGACY = CANDIDATE - {"observer"}


def _manifest(path: Path) -> dict[str, Any]:
    return _validate(json.loads(path.read_text(encoding="utf-8")))


def _validate(value: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(value, dict) and value.get("schemaVersion") == SCHEMA, "manifest schema differs")
    _require(set(value) == {
        "schemaVersion", "sourceSha", "composeProject", "alembicVersion", "controlEpoch", "services", "configFiles",
    }, "manifest fields differ")
    _require(isinstance(value.get("sourceSha"), str) and SHA.fullmatch(value["sourceSha"]),
             "sourceSha differs")
    _require(isinstance(value.get("composeProject"), str) and value["composeProject"].strip(),
             "composeProject is required")
    _require(isinstance(value.get("alembicVersion"), str) and 0 < len(value["alembicVersion"]) <= 32,
             "alembicVersion is required")
    try:
        epoch = str(UUID(value["controlEpoch"]))
    except (ValueError, TypeError, AttributeError) as error:
        raise InspectionError("controlEpoch must be a UUID") from error
    _require(epoch == value["controlEpoch"], "controlEpoch must be canonical")
    _require(isinstance(value.get("services"), dict) and value["services"], "services are required")
    _require(isinstance(value.get("configFiles"), dict), "configFiles must be an object")
    _require(set(value["services"]) in (LEGACY, CANDIDATE), "expected four legacy or five candidate services")
    containers = set()
    for name, service in value["services"].items():
        _require(isinstance(service, dict), f"service {name} must be an object")
        fields = {"container", "imageId"}
        if service.get("external") is True:
            _require(name == "minio" and service.get("container") == "saintvision-minio",
                     "external is allowed only for the MinIO server")
            fields.update({"external", "repoDigest"})
            _require(isinstance(service.get("repoDigest"), str) and re.fullmatch(
                r"[a-z0-9][a-z0-9._:/-]*/[a-z0-9][a-z0-9._-]*@sha256:[0-9a-f]{64}",
                service["repoDigest"]), f"service {name} external repoDigest required")
        _require(set(service) == fields,
                 f"service {name} fields differ")
        _require(isinstance(service["container"], str) and service["container"].strip(),
                 f"service {name} container is required")
        _require(service["container"] not in containers, "duplicate container")
        _require(service["container"] == f"saintvision-{name}", f"unexpected container for {name}")
        containers.add(service["container"])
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
        "revision": revision if revision and revision != "<no value>" else None,
    }


def _external_matches(image_id: str, pin: str) -> bool:
    """Look up the actual immutable image, never a tag or a network registry."""
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image_id],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if result.returncode:
        return False
    try:
        digests = json.loads(result.stdout)
    except ValueError:
        return False
    # Docker Hub is sometimes omitted in local RepoDigests.
    return isinstance(digests, list) and any(
        isinstance(item, str) and item.removeprefix("docker.io/") == pin.removeprefix("docker.io/")
        for item in digests
    )


def _database() -> dict[str, Any]:
    dsn = os.environ.get("INV_RELEASE_INSPECTION_DSN")
    if not dsn:
        return {"observed": False, "matches": False}
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET statement_timeout='5s'")
            revisions = [row[0] for row in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
            epoch = conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton").fetchone()
        return {
            "observed": True,
            "alembicVersion": revisions[0] if len(revisions) == 1 else None,
            "controlEpoch": str(epoch[0]) if epoch else None,
        }
    except (OSError, psycopg.Error):
        return {"observed": False, "matches": False}


def inspect(manifest: dict[str, Any], *, expect: str = "candidate-five") -> dict[str, Any]:
    _validate(manifest)
    candidate = set(manifest["services"]) == CANDIDATE
    _require(expect == ("candidate-five" if candidate else "legacy-four"), "unexpected service configuration")
    services = {}
    all_match = True
    for name, expected in manifest["services"].items():
        actual = _container(expected["container"])
        external = expected.get("external") is True
        required = candidate and name in PRODUCT
        matches = (
            actual["observed"] and actual["running"]
            and actual["imageId"] == expected["imageId"]
            and actual["composeProject"] == manifest["composeProject"]
            and (_external_matches(actual["imageId"], expected["repoDigest"]) if external
                 else actual["revision"] == manifest["sourceSha"] or
                 (not required and actual["revision"] is None))
        )
        actual["matches"] = matches
        actual["sourceShaBinding"] = (
            "EXTERNAL_REPO_DIGEST" if external else
            "REVISION_LABEL" if actual.get("revision") else "REVISION_UNVERIFIED_IMAGE_ID_ONLY"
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
    database = _database()
    database["matches"] = (
        database.get("observed") is True
        and database.get("alembicVersion") == manifest["alembicVersion"]
        and database.get("controlEpoch") == manifest["controlEpoch"]
    )
    all_match = all_match and database["matches"]
    return {
        "schemaVersion": "role-release-inspection-result:1",
        "status": "VERIFIED" if all_match else "DIFFERS",
        "configuration": "candidate-five" if candidate else "legacy-four",
        "sourceSha": manifest["sourceSha"], "composeProject": manifest["composeProject"],
        "services": services, "configFiles": configs, "database": database,
        "operationalAcceptance": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    inspect_parser = subparsers.add_parser("inspect")
    inspect_parser.add_argument("--manifest", type=Path, required=True)
    inspect_parser.add_argument("--expect", choices=("legacy-four", "candidate-five"), default="candidate-five")
    args = parser.parse_args(argv)
    try:
        result = inspect(_manifest(args.manifest), expect=args.expect)
    except (InspectionError, OSError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
