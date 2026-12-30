"""Plan and orchestrate an approved five-node release load without a built-in live adapter."""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Protocol

from tools import placement_benchmark


MANIFEST_SCHEMA = "five-node-release-load-manifest:1"
REGISTRATION_SCHEMA = "release-slo-registration:2"
OBSERVATIONS_SCHEMA = "release-slo-observations:2"
GATEWAY_SCHEMA = "portal-gateway-access:1"
RESULT_SCHEMA = "five-node-release-load-result:1"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
REQUIRED_VIEWS = ("slo_runs", "slo_run_events", "slo_executions", "slo_cancellations")
REQUIRED_LEDGERS = ("occurrence", "device", "cancellation", "evidence", "trace")
DEFAULT_RUNGS = (20, 35, 50)
DEFAULT_WAVES = 3
DEFAULT_CANCEL_WAVES = 4
DEFAULT_CANCEL_WAVE_SIZE = 50
DEFAULT_EVIDENCE_RUNS = 10_000


class ManifestError(ValueError):
    pass


class ExecutionUnavailable(RuntimeError):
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

    def placement(self, request_index: int, device_ids: tuple[str, ...]) -> dict[str, Any]: ...

    def active_resources(self) -> tuple[dict[str, int], dict[str, int]]: ...

    def cancel_wave(self, wave_index: int, count: int, device_ids: tuple[str, ...]) -> list[dict[str, Any]]: ...

    def evidence_batch(self, count: int, device_ids: tuple[str, ...]) -> dict[str, Any]: ...

    def export_collector_input(self) -> dict[str, Any]: ...

    def cleanup(self) -> dict[str, Any]: ...


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _object(value: Any, name: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"{name} must be an object")
    return value


def _positive(value: Any, name: str) -> int:
    _require(type(value) is int and value > 0, f"{name} must be a positive integer")
    return value


def validate_manifest(value: dict[str, Any]) -> tuple[dict[str, Any], Topology]:
    value = _object(value, "manifest")
    _require(value.get("schemaVersion") == MANIFEST_SCHEMA, "manifest schema differs")
    _require(isinstance(value.get("runId"), str) and value["runId"].strip(), "runId is required")
    _require(isinstance(value.get("sourceSha"), str) and SHA.fullmatch(value["sourceSha"]),
             "sourceSha must be a full Git SHA")
    _require(value.get("dataClass") == "synthetic", "release load manifest must be synthetic")
    _require(type(value.get("executionApproved")) is bool, "executionApproved must be boolean")
    _require(isinstance(value.get("observerDeviceId"), str), "observerDeviceId is required")
    _require(isinstance(value.get("serviceDeviceId"), str), "serviceDeviceId is required")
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
        and not {"control-plane", "database", "login", "observer"}.intersection(device["roles"])
    ]
    issues = []
    if len(nodes) != 5:
        issues.append("five-node-hosts-required")
    if len(cp_nodes) != 1 or len(nodes) and sum(device["nodeRole"] == "cp-colocated" for device in nodes) != 1:
        issues.append("one-cp-colocated-node-required")
    if len(timed) != 4:
        issues.append("four-cp-independent-ubuntu-workers-required")
    if "node" in observer["roles"] or "control-plane" in observer["roles"] or "database" in observer["roles"]:
        issues.append("observer-shares-measured-or-cp-host")
    if observer["deviceId"] == service["deviceId"] or "service" in observer["roles"]:
        issues.append("observer-shares-service-host")
    if sum(device["maxTestRuns"] for device in timed) < 50:
        issues.append("fifty-simultaneous-runs-do-not-fit")
    for device in devices.values():
        if {"control-plane", "database", "login", "observer"}.intersection(device["roles"]) and device["maxTestRuns"]:
            issues.append(f"protected-device-has-test-runs:{device['deviceId']}")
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


def _validate_adapter_contract(contract: dict[str, Any]) -> None:
    contract = _object(contract, "adapter contract")
    _require(contract.get("registrationSchema") == REGISTRATION_SCHEMA, "adapter registration schema differs")
    _require(contract.get("observationsSchema") == OBSERVATIONS_SCHEMA, "adapter observations schema differs")
    _require(contract.get("gatewaySchema") == GATEWAY_SCHEMA, "adapter gateway schema differs")
    _require(tuple(contract.get("readerViews", ())) == REQUIRED_VIEWS, "adapter reader views differ")
    _require(tuple(contract.get("ledgers", ())) == REQUIRED_LEDGERS, "adapter collector ledgers differ")


def _round_json(summary: dict[str, Any]) -> dict[str, Any]:
    return {"p95AllMs": summary["rounds"][0]["p95AllMs"],
            "maxMs": summary["rounds"][0]["maxMs"],
            "noOverbooking": summary["noOverbooking"],
            "uniqueFencingTokens": summary["uniqueFencingTokens"],
            "failureCount": summary["rounds"][0]["failureCount"]}


def _collector_function():
    try:
        from tools.collect_release_slo_denominators import collect
    except ModuleNotFoundError:
        return None
    return collect


def execute(value: dict[str, Any], *, adapter: LoadAdapter | None = None, collector=None) -> dict[str, Any]:
    manifest, topology = validate_manifest(value)
    if not topology.ready:
        return _unmeasured(topology, "TOPOLOGY_BLOCKED")
    if not manifest["executionApproved"]:
        return _unmeasured(topology, "EXECUTION_NOT_APPROVED")
    if adapter is None:
        return _unmeasured(topology, "ADAPTER_UNAVAILABLE")
    collector = collector or _collector_function()
    if collector is None:
        return _unmeasured(topology, "COLLECTOR_UNAVAILABLE")
    try:
        _validate_adapter_contract(adapter.contract())
    except (ManifestError, AttributeError):
        return _unmeasured(topology, "ADAPTER_CONTRACT_DIFFERS")

    placement_reports = []
    cancellation_count = 0
    evidence_count = 0
    cleanup = None
    try:
        rungs = tuple(manifest.get("rungs", DEFAULT_RUNGS))
        waves = _positive(manifest.get("waves", DEFAULT_WAVES), "waves")
        for concurrency in rungs:
            _positive(concurrency, "rung concurrency")
            for wave in range(1, waves + 1):
                evidence, _ = placement_benchmark.run_round(
                    name=f"c{concurrency}-{wave}", request_count=concurrency, concurrency=concurrency,
                    reserve=lambda index: adapter.placement(index, topology.timed_worker_ids),
                )
                active, expected = adapter.active_resources()
                summary = placement_benchmark.summarize(
                    evidence, None, topology="physical-five-node", code_sha=manifest["sourceSha"],
                    active_after_first=active, active_after_rounds=[active],
                    expected_active_rounds=[expected], snapshot_replay_stable=None, rounds_requested=1,
                )
                placement_reports.append(_round_json(summary))
                if not summary["noOverbooking"] or not summary["uniqueFencingTokens"]:
                    raise ExecutionUnavailable("placement invariant failed")
                if concurrency == 50 and summary["rounds"][0]["p95AllMs"] > 2000:
                    raise ExecutionUnavailable("placement P95 exceeded")
        cancel_waves = _positive(manifest.get("cancelWaves", DEFAULT_CANCEL_WAVES), "cancelWaves")
        cancel_size = _positive(manifest.get("cancelWaveSize", DEFAULT_CANCEL_WAVE_SIZE), "cancelWaveSize")
        for wave in range(cancel_waves):
            receipts = adapter.cancel_wave(wave, cancel_size, topology.timed_worker_ids)
            if not isinstance(receipts, list) or len(receipts) != cancel_size:
                raise ExecutionUnavailable("cancellation wave receipt count differs")
            cancellation_count += len(receipts)
        requested_evidence = _positive(manifest.get("evidenceRuns", DEFAULT_EVIDENCE_RUNS), "evidenceRuns")
        evidence_receipt = adapter.evidence_batch(requested_evidence, topology.timed_worker_ids)
        evidence_count = _positive(evidence_receipt.get("runCount"), "evidence runCount")
        if evidence_count != requested_evidence:
            raise ExecutionUnavailable("evidence run count differs")
        exported = _object(adapter.export_collector_input(), "collector input")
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
        result = _object(collector(registration, observations), "collector result")
        response = {
            "schemaVersion": RESULT_SCHEMA, "status": result.get("status", "UNMEASURED"),
            "topology": topology_json(topology),
            "execution": {
                "placementWaves": len(placement_reports),
                "placementRequests": sum(concurrency * waves for concurrency in rungs),
                "cancellationRequests": cancellation_count, "evidenceRuns": evidence_count,
            },
            "placement": placement_reports, "collectorResult": result,
        }
    except Exception as error:
        response = _unmeasured(topology, "EXECUTION_INCOMPLETE", failureClass=type(error).__name__,
                               placement=placement_reports)
    try:
        cleanup = adapter.cleanup()
        if not isinstance(cleanup, dict) or cleanup.get("activeRuns") != 0 or cleanup.get("activeLeases") != 0:
            response["status"] = "UNMEASURED"
            response["reason"] = "CLEANUP_UNVERIFIED"
    except Exception as error:
        response["status"] = "UNMEASURED"
        response["reason"] = "CLEANUP_FAILED"
        response["failureClass"] = type(error).__name__
    response["cleanup"] = cleanup
    return response


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return _object(json.loads(path.read_text(encoding="utf-8")), "input")
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ManifestError("manifest must be readable UTF-8 JSON") from error


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.manifest.resolve() == args.output.resolve():
            raise ManifestError("output must not replace the manifest")
        manifest = _read_json(args.manifest)
        result = execute(manifest) if args.execute else plan(manifest)
        _write_json(args.output, result)
    except (ManifestError, OSError) as error:
        result = {"schemaVersion": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)}
        if args.manifest.resolve() != args.output.resolve():
            _write_json(args.output, result)
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 3 if result["status"] == "UNMEASURED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
