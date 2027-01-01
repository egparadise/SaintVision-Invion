"""Plan and orchestrate an approved five-node release load with an opt-in reservation-only field driver."""

from __future__ import annotations

import argparse
import base64
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import threading
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import placement_benchmark
from tools.long_run_load import reconnect_matches


MANIFEST_SCHEMA = "five-node-release-load-manifest:1"
APPROVAL_SCHEMA = "five-node-release-load-approval:1"
REGISTRATION_SCHEMA = "release-slo-registration:2"
OBSERVATIONS_SCHEMA = "release-slo-observations:2"
GATEWAY_SCHEMA = "portal-gateway-access:1"
RESULT_SCHEMA = "five-node-release-load-result:1"
LONG_RUN_RESULT_SCHEMA = "long-run-lifecycle-result:1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
REQUIRED_VIEWS = ("slo_runs", "slo_run_events", "slo_executions", "slo_cancellations")
REQUIRED_LEDGERS = ("occurrence", "device", "cancellation", "evidence", "trace")
DEFAULT_RUNGS = (20, 35, 50)
DEFAULT_WAVES = 3
DEFAULT_CANCEL_WAVES = 4
DEFAULT_CANCEL_WAVE_SIZE = 50
DEFAULT_EVIDENCE_RUNS = 10_000
RUN_CPU_MILLIS = 100
RUN_MEMORY_BYTES = 128 * 1024**2
CLEANUP_COUNTS = (
    "activeRuns", "activeLeases", "activeContainers", "activeTestSessions",
    "activeTestDbConnections", "unretainedObjects", "temporaryPermissions",
    "unrecordedMemoryQueues", "temporaryFiles",
)
HEALTH_FLAGS = (
    "idpHealthy", "portalHealthy", "observerHealthy", "controlPlaneHealthy",
    "databaseHealthy", "logWriteHealthy", "walHealthy", "backupHealthy",
    "clockHealthy", "thermalHealthy",
)
JUDGED_METRICS = {
    "evidence": ["evidence", "trace"],
    "cancellation": ["cancellation", "trace"],
}


class ManifestError(ValueError):
    pass


class ExecutionUnavailable(RuntimeError):
    pass


class ExecutionBelowTarget(RuntimeError):
    pass


@dataclass(frozen=True)
class Topology:
    node_device_ids: tuple[str, ...]
    timed_worker_ids: tuple[str, ...]
    excluded_device_ids: tuple[str, ...]
    observer_device_id: str
    service_device_id: str
    issues: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return not self.issues


class LoadAdapter(Protocol):
    def contract(self) -> dict[str, Any]: ...

    def preflight(self, manifest: dict[str, Any]) -> dict[str, Any]: ...

    def health(self) -> dict[str, Any]: ...

    def placement(self, request_index: int, device_ids: tuple[str, ...]) -> dict[str, Any]: ...

    def active_resources(self) -> tuple[dict[str, int], dict[str, int]]: ...

    def cancel_wave(self, wave_index: int, count: int, device_ids: tuple[str, ...]) -> list[dict[str, Any]]: ...

    def evidence_batch(self, count: int, device_ids: tuple[str, ...]) -> dict[str, Any]: ...

    def export_collector_input(self, window_kind: str) -> dict[str, Any]: ...

    def cleanup(self) -> dict[str, Any]: ...

    def long_run_start(self, launch: dict[str, Any]) -> dict[str, Any]: ...

    def long_run_status(self, reference: dict[str, Any]) -> dict[str, Any]: ...

    def long_run_reconnect(self, reference: dict[str, Any]) -> dict[str, Any]: ...

    def long_run_result(self, reference: dict[str, Any]) -> dict[str, Any]: ...


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _object(value: Any, name: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"{name} must be an object")
    return value


def _positive(value: Any, name: str) -> int:
    _require(type(value) is int and value > 0, f"{name} must be a positive integer")
    return value


def _nonnegative(value: Any, name: str) -> int:
    _require(type(value) is int and value >= 0, f"{name} must be a nonnegative integer")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _time(value: Any, name: str = "timestamp") -> datetime:
    _require(isinstance(value, str), f"{name} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ManifestError(f"{name} is invalid") from error
    _require(parsed.tzinfo is not None, f"{name} timezone is required")
    return parsed.astimezone(timezone.utc)


def _window(value: Any, name: str) -> dict[str, Any]:
    window = _object(value, name)
    _require(set(window) == {"start", "end"}, f"{name} must contain only start and end")
    start = _time(window["start"], f"{name}.start")
    end = _time(window["end"], f"{name}.end")
    _require(start < end, f"{name} must have positive duration")
    return window


def _overlaps(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return _time(left["start"]) < _time(right["end"]) and _time(right["start"]) < _time(left["end"])


def _request_budget(manifest: dict[str, Any]) -> dict[str, Any]:
    rungs = manifest.get("rungs", list(DEFAULT_RUNGS))
    _require(isinstance(rungs, list) and rungs, "rungs must be a nonempty array")
    _require(all(type(value) is int and 0 < value <= 50 for value in rungs),
             "rungs must contain integers from 1 through 50")
    waves = _positive(manifest.get("waves", DEFAULT_WAVES), "waves")
    cancel_waves = _positive(manifest.get("cancelWaves", DEFAULT_CANCEL_WAVES), "cancelWaves")
    cancel_size = _positive(manifest.get("cancelWaveSize", DEFAULT_CANCEL_WAVE_SIZE), "cancelWaveSize")
    evidence_runs = _positive(manifest.get("evidenceRuns", DEFAULT_EVIDENCE_RUNS), "evidenceRuns")
    _require(waves <= DEFAULT_WAVES and sum(rungs) * waves <= 315, "placement request budget exceeds approval ceiling")
    _require(cancel_waves <= DEFAULT_CANCEL_WAVES and cancel_size <= DEFAULT_CANCEL_WAVE_SIZE,
             "cancellation request budget exceeds approval ceiling")
    _require(evidence_runs <= DEFAULT_EVIDENCE_RUNS, "evidence request budget exceeds approval ceiling")
    full = (
        tuple(rungs) == DEFAULT_RUNGS and waves == DEFAULT_WAVES
        and cancel_waves == DEFAULT_CANCEL_WAVES and cancel_size == DEFAULT_CANCEL_WAVE_SIZE
        and evidence_runs == DEFAULT_EVIDENCE_RUNS
    )
    return {
        "rungs": list(rungs), "waves": waves, "cancelWaves": cancel_waves,
        "cancelWaveSize": cancel_size, "evidenceRuns": evidence_runs,
        "placementOperations": sum(rungs) * waves,
        "cancellationRequests": cancel_waves * cancel_size,
        "fullAcceptanceBudget": full,
    }


def validate_manifest(value: dict[str, Any]) -> tuple[dict[str, Any], Topology]:
    value = _object(value, "manifest")
    _require(value.get("schemaVersion") == MANIFEST_SCHEMA, "manifest schema differs")
    _require(isinstance(value.get("runId"), str) and value["runId"].strip(), "runId is required")
    _require(isinstance(value.get("sourceSha"), str) and SHA.fullmatch(value["sourceSha"]),
             "sourceSha must be a full Git SHA")
    _require(value.get("dataClass") == "synthetic", "release load manifest must be synthetic")
    _require(isinstance(value.get("inventoryRevision"), str) and value["inventoryRevision"].strip(),
             "inventoryRevision is required")
    _require(isinstance(value.get("observerDeviceId"), str), "observerDeviceId is required")
    _require(isinstance(value.get("serviceDeviceId"), str), "serviceDeviceId is required")
    windows = _object(value.get("windows"), "windows")
    _require(set(windows) == {"evidence", "cancellation"}, "evidence and cancellation windows are required")
    _window(windows["evidence"], "windows.evidence")
    _window(windows["cancellation"], "windows.cancellation")
    _require(not _overlaps(windows["evidence"], windows["cancellation"]),
             "evidence and cancellation windows must not overlap")
    _require(_time(windows["evidence"]["end"]) <= _time(windows["cancellation"]["start"]),
             "evidence window must finish before the cancellation window starts")
    safety = _object(value.get("safety"), "safety")
    _positive(safety.get("pc3MinDiskFreeBytes"), "safety.pc3MinDiskFreeBytes")
    _positive(safety.get("pc3MinWalFreeBytes"), "safety.pc3MinWalFreeBytes")
    _request_budget(value)
    raw_devices = value.get("devices")
    _require(isinstance(raw_devices, list) and raw_devices, "devices must be a nonempty array")
    devices = {}
    folded_device_ids = set()
    for index, raw in enumerate(raw_devices):
        device = _object(raw, f"devices[{index}]")
        device_id = device.get("deviceId")
        _require(isinstance(device_id, str) and DEVICE_ID.fullmatch(device_id),
                 "deviceId must use ASCII letters, digits, underscore or hyphen only")
        _require(device_id not in devices and device_id.casefold() not in folded_device_ids,
                 "duplicate or case-insensitively duplicate deviceId")
        folded_device_ids.add(device_id.casefold())
        roles = device.get("roles")
        _require(isinstance(roles, list) and roles and all(isinstance(role, str) for role in roles),
                 "device roles must be nonempty text")
        _require(len(set(roles)) == len(roles), "duplicate device role")
        _require(device.get("nodeRole") in {None, "worker", "cp-colocated"}, "invalid nodeRole")
        _require(isinstance(device.get("physicalOs"), str) and device["physicalOs"].strip(),
                 "physicalOs is required")
        _positive(device.get("cpuMillis"), "device cpuMillis")
        _positive(device.get("memoryBytes"), "device memoryBytes")
        _require(type(device.get("maxTestRuns")) is int and device["maxTestRuns"] >= 0,
                 "maxTestRuns must be a nonnegative integer")
        devices[device_id] = deepcopy(device)

    _require(value["observerDeviceId"] in devices, "observer device is not registered")
    _require(value["serviceDeviceId"] in devices, "service device is not registered")
    nodes = [device for device in devices.values() if "node" in device["roles"]]
    cp_nodes = [device for device in nodes if "control-plane" in device["roles"]]
    observer = devices[value["observerDeviceId"]]
    service = devices[value["serviceDeviceId"]]
    timed = [
        device for device in nodes
        if device["nodeRole"] == "worker"
        and device["physicalOs"].lower() == "ubuntu"
        and not {"control-plane", "database", "login", "portal", "observer"}.intersection(device["roles"])
    ]
    issues = []
    if len(nodes) != 5:
        issues.append("five-node-hosts-required")
    if len(cp_nodes) != 1 or len(nodes) and sum(device["nodeRole"] == "cp-colocated" for device in nodes) != 1:
        issues.append("one-cp-colocated-node-required")
    if len(timed) != 4:
        issues.append("four-cp-independent-ubuntu-workers-required")
    if not {"login", "portal", "observer"}.issubset(observer["roles"]):
        issues.append("observer-login-portal-roles-required")
    if "node" in observer["roles"] or "control-plane" in observer["roles"] or "database" in observer["roles"]:
        issues.append("observer-shares-measured-or-cp-host")
    if observer["deviceId"] == service["deviceId"] or "service" in observer["roles"]:
        issues.append("observer-shares-service-host")
    if not {"node", "control-plane", "database"}.issubset(service["roles"]):
        issues.append("service-cp-database-roles-required")
    if sum(device["maxTestRuns"] for device in timed) < 50:
        issues.append("fifty-simultaneous-runs-do-not-fit")
    if observer["memoryBytes"] < 512 * 1024**2:
        issues.append("pc5-memory-envelope-too-small")
    for device in devices.values():
        if {"control-plane", "database", "login", "portal", "observer"}.intersection(device["roles"]) and device["maxTestRuns"]:
            issues.append(f"protected-device-has-test-runs:{device['deviceId']}")
    for device in timed:
        if device["maxTestRuns"] > 16:
            issues.append(f"worker-run-ceiling-exceeded:{device['deviceId']}")
        required_cpu = min(2000, device["maxTestRuns"] * RUN_CPU_MILLIS)
        required_memory = min(2 * 1024**3, device["maxTestRuns"] * RUN_MEMORY_BYTES)
        if device["cpuMillis"] < required_cpu or device["memoryBytes"] < required_memory:
            issues.append(f"worker-resource-envelope-too-small:{device['deviceId']}")
    timed_ids = {device["deviceId"] for device in timed}
    topology = Topology(
        tuple(device["deviceId"] for device in nodes),
        tuple(device["deviceId"] for device in timed),
        tuple(device["deviceId"] for device in nodes if device["deviceId"] not in timed_ids),
        observer["deviceId"], service["deviceId"], tuple(issues),
    )
    return value, topology


def topology_json(topology: Topology) -> dict[str, Any]:
    return {
        "status": "READY" if topology.ready else "BLOCKED",
        "nodeDeviceIds": list(topology.node_device_ids),
        "registeredNodeCount": len(topology.node_device_ids),
        "timedWorkerIds": list(topology.timed_worker_ids),
        "excludedDeviceIds": list(topology.excluded_device_ids),
        "cpIndependentWorkerCount": len(topology.timed_worker_ids),
        "observerDeviceId": topology.observer_device_id,
        "serviceDeviceId": topology.service_device_id,
        "issues": list(topology.issues),
    }


def _unmeasured(topology: Topology, reason: str, **extra: Any) -> dict[str, Any]:
    return {"schemaVersion": RESULT_SCHEMA, "status": "UNMEASURED", "reason": reason,
            "topology": topology_json(topology), **extra}


def plan(value: dict[str, Any]) -> dict[str, Any]:
    _, topology = validate_manifest(value)
    return _unmeasured(topology, "PLAN_ONLY", planStatus="READY" if topology.ready else "BLOCKED")


def _long_execution(value: Any, name: str) -> dict[str, Any]:
    value = _object(value, name)
    for key in ("runId", "commandId", "claimId", "instanceId", "startedAt"):
        _require(isinstance(value.get(key), str) and value[key].strip(), f"{name} {key} is required")
    _require(value.get("state") in {"accepted", "running"}, f"{name} is not active")
    return value


def long_run_lifecycle(adapter: LoadAdapter | None, launch: dict[str, Any], *,
                       disconnect_scope: str = "user-control-plane",
                       disconnected_at: float | None = None,
                       reconnected_at: float | None = None) -> dict[str, Any]:
    base = {
        "schemaVersion": LONG_RUN_RESULT_SCHEMA, "dataClass": "synthetic",
        "fiveNodeLoadTest": False, "operationalAcceptance": False,
        "duplicateExecutionCount": 0,
    }
    if disconnect_scope != "user-control-plane":
        return {**base, "status": "UNMEASURED", "reason": "RECONNECT_NOT_VALID_FOR_NODE_DISCONNECT",
                "reconnectCounted": False}
    if adapter is None:
        return {**base, "status": "UNMEASURED", "reason": "LONG_RUN_ADAPTER_UNAVAILABLE",
                "reconnectCounted": False}
    if any(type(value) not in {int, float} or not math.isfinite(value) or value < 0
           for value in (disconnected_at, reconnected_at)) or reconnected_at < disconnected_at:
        return {**base, "status": "UNMEASURED", "reason": "USER_RECONNECT_TIMING_REQUIRED",
                "reconnectCounted": False}
    reconnect_seconds = reconnected_at - disconnected_at
    try:
        launch = _object(launch, "long-run launch")
        _require(launch.get("dataClass") == "synthetic", "long-run launch must be synthetic")
        started = _long_execution(adapter.long_run_start(launch), "started execution")
        reference = {key: started[key] for key in ("runId", "commandId", "claimId", "instanceId")}
        before = _long_execution(adapter.long_run_status(reference), "status before reconnect")
        for key, value in reference.items():
            _require(before[key] == value, "status identity differs from start")
        after = _object(adapter.long_run_reconnect(reference), "reconnected execution")
        for key in ("runId", "commandId", "claimId", "instanceId", "startedAt"):
            _require(isinstance(after.get(key), str) and after[key].strip(), f"reconnected execution {key} is required")
        if any(after[key] != before[key] for key in ("runId", "commandId", "claimId", "instanceId", "startedAt")):
            return {**base, "status": "BELOW_TARGET", "reason": "RECONNECT_CHANGED_EXECUTION_IDENTITY",
                    "reconnectCounted": False, "duplicateExecutionCount": 1,
                    "reconnectSeconds": reconnect_seconds}
        if after.get("state") in {"succeeded", "failed", "cancelled", "stopped"}:
            return {**base, "status": "UNMEASURED", "reason": "EXECUTION_ENDED_BEFORE_RECONNECT",
                    "reconnectCounted": False, "resultState": after["state"],
                    "reconnectSeconds": reconnect_seconds}
        _long_execution(after, "reconnected execution")
        if after.get("connectionState") == "lost":
            return {**base, "status": "BELOW_TARGET", "reason": "LONG_RUN_CONNECTION_LOST",
                    "reconnectCounted": False, "reconnectSeconds": reconnect_seconds}
        if not reconnect_matches(before, after):
            attempts = after.get("attemptCount")
            return {**base, "status": "BELOW_TARGET", "reason": "RECONNECT_ATTEMPT_COUNT_DIFFERS",
                    "reconnectCounted": False,
                    "duplicateExecutionCount": max(0, attempts - 1) if type(attempts) is int else 0,
                    "reconnectSeconds": reconnect_seconds}
        if reconnect_seconds > 60:
            return {**base, "status": "BELOW_TARGET", "reason": "USER_RECONNECT_LIMIT_EXCEEDED",
                    "reconnectCounted": False, "reconnectSeconds": reconnect_seconds}
        result = _object(adapter.long_run_result(reference), "long-run result")
        _require(result.get("runId") == reference["runId"], "result runId differs")
        _require(type(result.get("attemptCount")) is int and result["attemptCount"] >= 0,
                 "result attemptCount differs")
        if result.get("state") != "succeeded" or result["attemptCount"] != 1:
            return {**base, "status": "BELOW_TARGET", "reason": "LONG_RUN_RESULT_INCOMPLETE_OR_DUPLICATED",
                    "reconnectCounted": True, "duplicateExecutionCount": max(0, result["attemptCount"] - 1),
                    "resultState": result.get("state"), "reconnectSeconds": reconnect_seconds}
        return {**base, "status": "MEETS_TARGET", "reason": "SYNTHETIC_LONG_RUN_LIFECYCLE_COMPLETE",
                "reconnectCounted": True, "resultState": result["state"],
                "reconnectSeconds": reconnect_seconds, "execution": reference}
    except (ManifestError, AttributeError, KeyError, TypeError) as error:
        return {**base, "status": "UNMEASURED", "reason": "LONG_RUN_LIFECYCLE_INCOMPLETE",
                "failureClass": type(error).__name__, "reconnectCounted": False,
                "reconnectSeconds": reconnect_seconds}


def _validate_adapter_contract(contract: dict[str, Any]) -> None:
    contract = _object(contract, "adapter contract")
    _require(contract.get("registrationSchema") == REGISTRATION_SCHEMA, "adapter registration schema differs")
    _require(contract.get("observationsSchema") == OBSERVATIONS_SCHEMA, "adapter observations schema differs")
    _require(contract.get("gatewaySchema") == GATEWAY_SCHEMA, "adapter gateway schema differs")
    _require(tuple(contract.get("readerViews", ())) == REQUIRED_VIEWS, "adapter reader views differ")
    _require(tuple(contract.get("ledgers", ())) == REQUIRED_LEDGERS, "adapter collector ledgers differ")


def _public_key(path: Path) -> Ed25519PublicKey:
    raw = path.read_bytes()
    if len(raw) == 32:
        return Ed25519PublicKey.from_public_bytes(raw)
    key = serialization.load_pem_public_key(raw)
    _require(isinstance(key, Ed25519PublicKey), "approval public key must be Ed25519")
    return key


def load_approval(manifest: dict[str, Any], path: Path, public_key_path: Path, *,
                  now: datetime | None = None, cleanup_only: bool = False) -> dict[str, Any]:
    try:
        document = _object(json.loads(Path(path).read_text(encoding="utf-8")), "approval")
        _require(set(document) == {"schemaVersion", "payload", "signature"},
                 "approval must contain schemaVersion, payload and signature")
        _require(document["schemaVersion"] == APPROVAL_SCHEMA, "approval schema differs")
        payload = _object(document["payload"], "approval payload")
        signature = base64.b64decode(document["signature"], validate=True)
        _public_key(Path(public_key_path)).verify(signature, _canonical(payload))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, InvalidSignature) as error:
        raise ManifestError("approval signature or document is invalid") from error
    required = {
        "manifestSha256", "sourceSha", "runId", "deviceIds", "requestBudget", "windows",
        "approvedBy", "approvedAt", "expiresAt",
    }
    _require(set(payload) == required, "approval payload scope differs")
    _require(payload["manifestSha256"] == _digest(manifest), "approval manifest digest differs")
    _require(payload["sourceSha"] == manifest["sourceSha"] and payload["runId"] == manifest["runId"],
             "approval source or run differs")
    _require(payload["deviceIds"] == [row["deviceId"] for row in manifest["devices"]],
             "approval device list differs")
    _require(payload["requestBudget"] == _request_budget(manifest), "approval request budget differs")
    _require(payload["windows"] == manifest["windows"], "approval time windows differ")
    _require(isinstance(payload["approvedBy"], str) and payload["approvedBy"].strip(),
             "approval owner is required")
    current = now or datetime.now(timezone.utc)
    approved_at = _time(payload["approvedAt"], "approvedAt")
    expires_at = _time(payload["expiresAt"], "expiresAt")
    _require(approved_at <= current and approved_at < expires_at and (cleanup_only or current < expires_at), "approval is not currently valid")
    return payload


def _health(manifest: dict[str, Any], value: Any, *, inventory: bool = False) -> None:
    health = _object(value, "health probe")
    for name in HEALTH_FLAGS:
        _require(health.get(name) is True, f"health check failed or unknown:{name}")
    memory_free = _nonnegative(health.get("pc5MemoryFreeMiB"), "pc5MemoryFreeMiB")
    low_memory_seconds = health.get("pc5MemoryBelow512Seconds")
    _require(type(low_memory_seconds) in {int, float} and low_memory_seconds >= 0,
             "pc5MemoryBelow512Seconds must be a nonnegative number")
    _require(memory_free >= 256, "PC5 memory below immediate stop threshold")
    _require(memory_free >= 512 or low_memory_seconds < 30,
             "PC5 memory below new-wave threshold for 30 seconds")
    _require(_nonnegative(health.get("pc3DiskFreeBytes"), "pc3DiskFreeBytes")
             >= manifest["safety"]["pc3MinDiskFreeBytes"], "PC3 disk floor crossed")
    _require(_nonnegative(health.get("pc3WalFreeBytes"), "pc3WalFreeBytes")
             >= manifest["safety"]["pc3MinWalFreeBytes"], "PC3 WAL floor crossed")
    quiet = _object(health.get("quiet24h"), "quiet24h")
    _require(quiet.get("observed") is True and type(quiet.get("active")) is bool,
             "quiet observation state is unknown")
    if quiet["active"]:
        quiet_window = _window(quiet.get("window"), "quiet24h.window")
        _require(isinstance(quiet.get("runId"), str) and quiet["runId"].strip()
                 and quiet["runId"] != manifest["runId"], "load and quiet observation runId must differ and be known")
        for window in manifest["windows"].values():
            _require(not _overlaps(window, quiet_window), "load overlaps quiet 24h observation")
    if inventory:
        _require(health.get("inventoryRevision") == manifest["inventoryRevision"],
                 "registered inventory revision differs")
        expected = sorted(manifest["devices"], key=lambda row: row["deviceId"])
        actual = health.get("devices")
        _require(isinstance(actual, list) and sorted(actual, key=lambda row: row.get("deviceId", "")) == expected,
                 "registered device inventory differs from the manifest")


class ResourceJournal:
    def __init__(self, path: Path, manifest: dict[str, Any]):
        self.path = Path(path)
        self.manifest = manifest
        self.lock = threading.Lock()
        self.resources = {name: set() for name in (
            "runIds", "leaseIds", "fencingTokens", "containerIds", "temporaryPermissionIds",
        )}

    def existing(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            return _object(json.loads(self.path.read_text(encoding="utf-8")), "resource journal")
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ManifestError("resource journal is unreadable") from error

    def start(self) -> None:
        self.resources = {name: set() for name in self.resources}
        self.write("ACTIVE", cleanupVerified=False)

    def record(self, value: dict[str, Any]) -> None:
        placement = value.get("placement") if isinstance(value.get("placement"), dict) else {}
        run_id = value.get("runId") or placement.get("runId")
        with self.lock:
            if isinstance(run_id, str):
                self.resources["runIds"].add(run_id)
            if isinstance(value.get("containerId"), str):
                self.resources["containerIds"].add(value["containerId"])
            for lease in value.get("leases", []):
                if isinstance(lease, dict):
                    if isinstance(lease.get("leaseId"), str):
                        self.resources["leaseIds"].add(lease["leaseId"])
                    if isinstance(lease.get("fencingToken"), str):
                        self.resources["fencingTokens"].add(lease["fencingToken"])
            for run_id in value.get("runIds", []):
                if isinstance(run_id, str):
                    self.resources["runIds"].add(run_id)
            self.write("ACTIVE", cleanupVerified=False)

    def write(self, status: str, **extra: Any) -> None:
        value = {
            "schemaVersion": "five-node-release-load-journal:1",
            "runId": self.manifest["runId"], "sourceSha": self.manifest["sourceSha"],
            "status": status, **{name: sorted(values) for name, values in self.resources.items()}, **extra,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)


def _cleanup_counts(value: Any) -> dict[str, int]:
    cleanup = _object(value, "cleanup")
    counts = {}
    for name in CLEANUP_COUNTS:
        _require(type(cleanup.get(name)) is int and cleanup[name] >= 0,
                 f"cleanup {name} must be a nonnegative integer")
        counts[name] = cleanup[name]
    _require(all(count == 0 for count in counts.values()), "cleanup residue remains")
    return counts


def _cleanup(adapter: LoadAdapter, journal: ResourceJournal) -> dict[str, int]:
    counts = _cleanup_counts(adapter.cleanup())
    journal.write("CLEAN", cleanupVerified=True, cleanup=counts)
    return counts


def _round_json(summary: dict[str, Any]) -> dict[str, Any]:
    evidence = summary["rounds"][0]
    return {
        "p95AllMs": evidence["p95AllMs"], "maxMs": evidence["maxMs"],
        "noOverbooking": summary["noOverbooking"], "uniqueFencingTokens": summary["uniqueFencingTokens"],
        "successCount": evidence["successCount"], "failureCount": evidence["failureCount"],
        "nodeCounts": dict(Counter(evidence["nodeIds"])),
    }


def _attempts(receipt: dict[str, Any], name: str) -> tuple[int, int]:
    attempts = _positive(receipt.get("attempts", 1), f"{name} attempts")
    retries = _nonnegative(receipt.get("retries", 0), f"{name} retries")
    _require(attempts == retries + 1, f"{name} attempts and retries differ")
    return attempts, retries


def _collector_function():
    try:
        from tools.collect_release_slo_denominators import collect
    except ModuleNotFoundError:
        return None
    return collect


def _window_combiner_function():
    try:
        from tools.collect_release_slo_denominators import combine_window_results
    except (ModuleNotFoundError, ImportError):
        return None
    return combine_window_results


def _collect_window(adapter: LoadAdapter, collector, manifest: dict[str, Any], topology: Topology,
                    kind: str) -> dict[str, Any]:
    exported = _object(adapter.export_collector_input(kind), "collector input")
    registration = _object(exported.get("registration"), "registration")
    observations = _object(exported.get("observations"), "observations")
    if registration.get("schemaVersion") != REGISTRATION_SCHEMA or observations.get("schemaVersion") != OBSERVATIONS_SCHEMA:
        raise ExecutionUnavailable("collector input schema differs")
    for key, expected in (
        ("deviceIds", topology.node_device_ids),
        ("loadDeviceIds", topology.timed_worker_ids),
        ("excludedDeviceIds", topology.excluded_device_ids),
    ):
        if registration.get(key) != list(expected) or observations.get(key) != list(expected):
            raise ExecutionUnavailable("collector input devices differ")
    if registration.get("window") != manifest["windows"][kind] or observations.get("window") != manifest["windows"][kind]:
        raise ExecutionUnavailable("collector input window differs")
    if registration.get("judgedMetrics") != JUDGED_METRICS[kind] or observations.get("judgedMetrics") != JUDGED_METRICS[kind]:
        raise ExecutionUnavailable("collector judged metrics differ")
    return _object(collector(registration, observations), "collector result")


def execute(value: dict[str, Any], *, adapter: LoadAdapter | None = None, collector=None,
            window_combiner=None, approval_path: Path | None = None, approval_public_key: Path | None = None,
            journal_path: Path | None = None, now: datetime | None = None) -> dict[str, Any]:
    manifest, topology = validate_manifest(value)
    budget = _request_budget(manifest)
    if not topology.ready:
        return _unmeasured(topology, "TOPOLOGY_BLOCKED")
    if approval_path is None or approval_public_key is None:
        return _unmeasured(topology, "EXECUTION_NOT_APPROVED")
    try:
        approval = load_approval(manifest, approval_path, approval_public_key, now=now)
    except (ManifestError, OSError) as error:
        return _unmeasured(topology, "EXECUTION_NOT_APPROVED", failureClass=type(error).__name__)
    if adapter is None:
        return _unmeasured(topology, "ADAPTER_UNAVAILABLE")
    collector = collector or _collector_function()
    window_combiner = window_combiner or _window_combiner_function()
    if collector is None or window_combiner is None:
        return _unmeasured(topology, "COLLECTOR_UNAVAILABLE")
    if journal_path is None:
        return _unmeasured(topology, "JOURNAL_UNAVAILABLE")
    try:
        journal = ResourceJournal(journal_path, manifest)
        previous = journal.existing()
    except ManifestError as error:
        return _unmeasured(topology, "JOURNAL_UNREADABLE", failureClass=type(error).__name__)
    if previous is not None and (previous.get("status") != "CLEAN" or previous.get("cleanupVerified") is not True):
        try:
            _cleanup(adapter, journal)
        except BaseException as error:
            return _unmeasured(topology, "RECOVERY_REQUIRED", failureClass=type(error).__name__)
    try:
        _validate_adapter_contract(adapter.contract())
    except (ManifestError, AttributeError):
        return _unmeasured(topology, "ADAPTER_CONTRACT_DIFFERS")

    placement_reports = []
    collector_results = {}
    cleanup = None
    response = None
    statistics = {
        "placementOperations": 0, "placementRequests": 0, "placementSuccesses": 0,
        "placementFailures": 0, "placementRetries": 0, "cancellationRequests": 0,
        "cancellationFailures": 0, "cancellationRetries": 0, "evidenceRuns": 0,
        "evidenceFailures": 0, "evidenceRetries": 0, "evidenceMaxConcurrency": 0,
    }
    previous_handlers = {}
    interrupted = []

    def stop_on_signal(signum, frame):
        interrupted.append(signum)
        raise ExecutionUnavailable(f"execution interrupted by signal {signum}")

    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, stop_on_signal)
        journal.start()
        _health(manifest, adapter.preflight(manifest), inventory=True)
        for concurrency in budget["rungs"]:
            for wave in range(1, budget["waves"] + 1):
                _health(manifest, adapter.health())

                def reserve(index: int):
                    result = adapter.placement(index, topology.timed_worker_ids)
                    journal.record(result)
                    return result

                evidence, samples = placement_benchmark.run_round(
                    name=f"c{concurrency}-{wave}", request_count=concurrency, concurrency=concurrency,
                    reserve=reserve,
                )
                active, expected = adapter.active_resources()
                summary = placement_benchmark.summarize(
                    evidence, None, topology="physical-five-node", code_sha=manifest["sourceSha"],
                    active_after_first=active, active_after_rounds=[active],
                    expected_active_rounds=[expected], snapshot_replay_stable=None, rounds_requested=1,
                )
                report = _round_json(summary)
                placement_reports.append(report)
                statistics["placementOperations"] += concurrency
                statistics["placementSuccesses"] += evidence.success_count
                statistics["placementFailures"] += evidence.failure_count
                for sample in samples:
                    if sample.result is not None:
                        attempts, retries = _attempts(sample.result, "placement")
                        statistics["placementRequests"] += attempts
                        statistics["placementRetries"] += retries
                    else:
                        statistics["placementRequests"] += 1
                if evidence.failure_count or not summary["benchmarkComplete"]:
                    raise ExecutionUnavailable("placement failures remain in the denominator")
                if not summary["noOverbooking"] or not summary["uniqueFencingTokens"]:
                    raise ExecutionUnavailable("placement invariant failed")
                nodes = Counter(evidence.node_ids)
                if not set(nodes).issubset(topology.timed_worker_ids):
                    raise ExecutionUnavailable("placement reached an unapproved or protected device")
                if any(count > 16 for count in nodes.values()):
                    raise ExecutionUnavailable("per-worker placement ceiling exceeded")
                if concurrency == 50 and set(nodes) != set(topology.timed_worker_ids):
                    raise ExecutionUnavailable("50-run wave did not use all four workers")
                if evidence.p95_all_ms > 2000:
                    raise ExecutionUnavailable(f"placement P95 exceeded at rung {concurrency}")
                cleanup = _cleanup(adapter, journal)
                _health(manifest, adapter.health())

        _health(manifest, adapter.health())
        evidence_receipt = _object(adapter.evidence_batch(budget["evidenceRuns"], topology.timed_worker_ids),
                                   "evidence receipt")
        journal.record(evidence_receipt)
        evidence_count = _nonnegative(evidence_receipt.get("runCount"), "evidence runCount")
        failed_evidence = _nonnegative(evidence_receipt.get("failedCount"), "evidence failedCount")
        evidence_retries = _nonnegative(evidence_receipt.get("retries"), "evidence retries")
        evidence_attempts = _positive(evidence_receipt.get("attempts"), "evidence attempts")
        max_concurrency = _positive(evidence_receipt.get("maxConcurrency"), "evidence maxConcurrency")
        statistics["evidenceRuns"] = evidence_count
        statistics["evidenceFailures"] = failed_evidence
        statistics["evidenceRetries"] = evidence_retries
        statistics["evidenceMaxConcurrency"] = max_concurrency
        if evidence_attempts != evidence_count + failed_evidence + evidence_retries:
            raise ExecutionUnavailable("evidence attempts and retries differ")
        if evidence_count + failed_evidence != budget["evidenceRuns"] or failed_evidence:
            raise ExecutionUnavailable("evidence run count or failures differ")
        if max_concurrency > 50:
            raise ExecutionUnavailable("evidence global concurrency exceeded")
        cleanup = _cleanup(adapter, journal)
        _health(manifest, adapter.health())
        collector_results["evidence"] = _collect_window(adapter, collector, manifest, topology, "evidence")
        if collector_results["evidence"].get("status") == "BELOW_TARGET":
            raise ExecutionBelowTarget("EVIDENCE_WINDOW_BELOW_TARGET")
        if collector_results["evidence"].get("status") != "MEETS_TARGET":
            raise ExecutionUnavailable("evidence window did not meet its judged metrics")

        for wave in range(budget["cancelWaves"]):
            _health(manifest, adapter.health())
            receipts = adapter.cancel_wave(wave, budget["cancelWaveSize"], topology.timed_worker_ids)
            if not isinstance(receipts, list) or len(receipts) != budget["cancelWaveSize"]:
                raise ExecutionUnavailable("cancellation wave receipt count differs")
            for receipt in receipts:
                receipt = _object(receipt, "cancellation receipt")
                journal.record(receipt)
                attempts, retries = _attempts(receipt, "cancellation")
                statistics["cancellationRequests"] += attempts
                statistics["cancellationRetries"] += retries
                if receipt.get("status") != "completed":
                    statistics["cancellationFailures"] += 1
            if statistics["cancellationFailures"]:
                raise ExecutionUnavailable("cancellation failures remain in the denominator")
            cleanup = _cleanup(adapter, journal)
            _health(manifest, adapter.health())
        collector_results["cancellation"] = _collect_window(adapter, collector, manifest, topology, "cancellation")
        cancellation_status = collector_results["cancellation"].get("status")
        if cancellation_status not in {"MEETS_TARGET", "BELOW_TARGET", "UNMEASURED"}:
            raise ExecutionUnavailable("cancellation window status differs")
        combined = _object(window_combiner([
            collector_results["evidence"], collector_results["cancellation"],
        ]), "combined collector result")
        combined_status = combined.get("status")
        if combined_status not in {"MEETS_TARGET", "BELOW_TARGET", "UNMEASURED"}:
            raise ExecutionUnavailable("combined collector status differs")
        if cancellation_status == "UNMEASURED" and combined_status != "UNMEASURED":
            raise ExecutionUnavailable("unmeasured cancellation window was promoted")
        if combined_status == "MEETS_TARGET" and cancellation_status != "MEETS_TARGET":
            raise ExecutionUnavailable("cancellation window prevents promotion")
        if not budget["fullAcceptanceBudget"]:
            final_status, reason = "UNMEASURED", "REQUEST_BUDGET_BELOW_TARGET"
        elif combined_status == "MEETS_TARGET":
            final_status, reason = combined_status, "MEASURED"
        elif combined_status == "BELOW_TARGET":
            final_status, reason = combined_status, "CANCELLATION_WINDOW_BELOW_TARGET"
        else:
            final_status, reason = combined_status, "COLLECTOR_UNMEASURED"
        response = {
            "schemaVersion": RESULT_SCHEMA,
            "status": final_status,
            "reason": reason,
            "measurementScope": "FIVE_NODE_LOAD_TEST" if budget["fullAcceptanceBudget"] else "SYNTHETIC_SMOKE",
            "topology": topology_json(topology), "approval": {
                "approvedBy": approval["approvedBy"], "manifestSha256": approval["manifestSha256"],
                "expiresAt": approval["expiresAt"],
            },
            "execution": {"placementWaves": len(placement_reports), **statistics},
            "placement": placement_reports, "collectorResults": collector_results,
            "collectorResult": combined,
        }
        if not budget["fullAcceptanceBudget"]:
            response["status"] = "UNMEASURED"
    except BaseException as error:
        if isinstance(error, ExecutionBelowTarget) and budget["fullAcceptanceBudget"]:
            response = {
                "schemaVersion": RESULT_SCHEMA, "status": "BELOW_TARGET", "reason": str(error),
                "topology": topology_json(topology), "placement": placement_reports,
                "execution": {"placementWaves": len(placement_reports), **statistics},
                "collectorResults": collector_results,
            }
        elif isinstance(error, ExecutionBelowTarget):
            response = _unmeasured(
                topology, "REQUEST_BUDGET_BELOW_TARGET", placement=placement_reports,
                execution={"placementWaves": len(placement_reports), **statistics},
                collectorResults=collector_results,
            )
        else:
            response = _unmeasured(
                topology, "EXECUTION_INTERRUPTED" if interrupted else "EXECUTION_INCOMPLETE",
                failureClass=type(error).__name__, placement=placement_reports,
                execution={"placementWaves": len(placement_reports), **statistics},
                collectorResults=collector_results,
            )
    finally:
        try:
            cleanup = _cleanup(adapter, journal)
            if response is not None and response.get("reason") == "CLEANUP_UNVERIFIED":
                response["reason"] = "EXECUTION_INCOMPLETE"
        except BaseException as error:
            cleanup = None
            if response is None:
                response = _unmeasured(topology, "CLEANUP_FAILED")
            response["status"] = "UNMEASURED"
            response["reason"] = "CLEANUP_FAILED" if isinstance(error, (OSError, RuntimeError)) else "CLEANUP_UNVERIFIED"
            response["failureClass"] = type(error).__name__
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    response["cleanup"] = cleanup
    return response


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return _object(json.loads(path.read_text(encoding="utf-8")), "input")
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ManifestError("input must be readable UTF-8 JSON") from error


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def screen_contracts():
    """Resolve the checked-out package before importing any installed inv package."""
    import importlib.util
    import sys

    source = Path(__file__).resolve().parents[1] / "services/control-plane/src"
    package = source / "inv"
    sys.path.insert(0, str(source))
    for name, relative in (("inv", "__init__.py"), ("inv.contracts", "contracts.py"),
                           ("inv.approvals", "approvals.py")):
        file = package / relative
        _require(file.is_file() and file.resolve() == file, "approved inv file missing")
        spec = importlib.util.find_spec(name)
        _require(spec and spec.origin and Path(spec.origin).resolve() == file, "wrong inv source")
    from inv import contracts, approvals
    _require(Path(contracts.__file__).resolve() == package / "contracts.py" and
             Path(approvals.__file__).resolve() == package / "approvals.py", "wrong inv source")
    contracts.catalog()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval-file", type=Path)
    parser.add_argument("--approval-public-key", type=Path)
    parser.add_argument("--journal", type=Path)
    parser.add_argument("--screen-drafts", choices=("prepare", "clean"),
                        help="manage signed synthetic probes during observation, or only reconcile them")
    parser.add_argument("--screen-field", type=Path, help="observe ten signed runs without starting work")
    parser.add_argument("--placement-field", type=Path, help="private S05 operator input directory")
    parser.add_argument("--recover-only", action="store_true", help="reconcile interrupted reservations only")
    parser.add_argument("--confirm-run", help="exact approved runId for reservation-only execution")
    args = parser.parse_args(argv)
    try:
        if args.manifest.resolve() == args.output.resolve():
            raise ManifestError("output must not replace the manifest")
        if args.execute and (args.approval_file is None or args.approval_public_key is None or args.journal is None):
            raise ManifestError("execute requires approval file, approval public key and resource journal")
        manifest = _read_json(args.manifest)
        if args.execute and (args.screen_field or args.screen_drafts or "screen" in manifest):
            try:
                screen_contracts()
            except Exception:
                result = dict(status="UNMEASURED", reason="APPROVED_INV_CONTRACTS_UNAVAILABLE",
                              formalAcceptance=False)
                print(json.dumps(result, sort_keys=True))
                return 3
            try:
                from tools.screen_load import run
                _require(args.screen_field and "screen" in manifest, "screen mode required")
                result = run(manifest, args)
            except (Exception, KeyboardInterrupt) as exc:
                result = dict(status="UNMEASURED", reason="SCREEN_BLOCKED",
                              failureClass=type(exc).__name__, formalAcceptance=False)
        elif args.placement_field and args.execute:
            from tools.placement_load import run
            result = run(manifest, args)
        elif args.execute:
            result = execute(
                manifest, approval_path=args.approval_file, approval_public_key=args.approval_public_key,
                journal_path=args.journal,
            )
        else:
            result = plan(manifest)
        if args.screen_drafts and args.execute:
            if not args.screen_field or not hasattr(os, "geteuid"):
                return 3
            from tools.screen_load import persist, private
            _require(args.output == private(args.screen_field, True) / "summary.json", "private summary required")
            persist(args.output, result)
        else:
            _write_json(args.output, result)
    except (ManifestError, OSError) as error:
        result = {"schemaVersion": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)}
        if not args.screen_drafts and args.manifest.resolve() != args.output.resolve():
            _write_json(args.output, result)
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    if result["status"] in {"MEETS_TARGET", "COLLECTED", "CLEANED"}:
        return 0
    return 3 if result["status"] == "UNMEASURED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
