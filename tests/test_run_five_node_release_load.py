from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import signal
import threading

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from tools import run_five_node_release_load as runner


NOW = datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc)


def device(device_id: str, roles: list[str], node_role: str | None, physical_os: str,
           max_runs: int = 0) -> dict:
    return {"deviceId": device_id, "roles": roles, "nodeRole": node_role, "physicalOs": physical_os,
            "cpuMillis": 4000, "memoryBytes": 4 * 1024**3, "maxTestRuns": max_runs}


def manifest(proposed: bool = True) -> dict:
    devices = [
        device("pc3", ["node", "control-plane", "database"], "cp-colocated", "ubuntu"),
        device("pc1", ["node"], "worker", "ubuntu", 16),
        device("pc2", ["node"], "worker", "ubuntu", 16),
        device("pc4", ["node"], "worker", "ubuntu", 16),
    ]
    if proposed:
        devices.append(device("pc6", ["node"], "worker", "ubuntu", 16))
        devices.append(device("pc5", ["login", "portal", "observer"], None, "windows"))
    else:
        devices.append(device("pc5", ["node", "login", "portal", "observer"], "worker", "windows"))
    return {
        "schemaVersion": runner.MANIFEST_SCHEMA, "runId": "fake-load", "sourceSha": "a" * 40,
        "dataClass": "synthetic", "inventoryRevision": "inventory-1",
        "observerDeviceId": "pc5", "serviceDeviceId": "pc3", "devices": devices,
        "windows": {
            "evidence": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-01T01:00:00Z"},
            "cancellation": {"start": "2026-01-01T01:00:00Z", "end": "2026-01-01T02:00:00Z"},
        },
        "safety": {"pc3MinDiskFreeBytes": 1024, "pc3MinWalFreeBytes": 1024},
    }


def reduced_manifest() -> dict:
    value = manifest()
    value.update(rungs=[1], waves=1, cancelWaves=1, cancelWaveSize=1, evidenceRuns=1)
    return value


class FakeClock:
    def __init__(self, step: int = 1_000_000):
        self.value = 0
        self.step = step
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            self.value += self.step
            return self.value


class FakeAdapter:
    def __init__(self, value: dict):
        self.manifest = value
        self.node_ids = [row["deviceId"] for row in value["devices"] if "node" in row["roles"]]
        self.load_ids = [row["deviceId"] for row in value["devices"]
                         if row["nodeRole"] == "worker" and row["physicalOs"] == "ubuntu"
                         and not {"control-plane", "database", "login", "portal", "observer"}.intersection(row["roles"])]
        self.excluded_ids = [device_id for device_id in self.node_ids if device_id not in self.load_ids]
        self.placement_count = 0
        self.cancel_calls = []
        self.evidence_calls = []
        self.device_sets = []
        self.cleanup_count = 0
        self.health_count = 0
        self.bad_active = False
        self.forced_node = None
        self.retries = 0
        self.health_overrides = {}
        self.inventory_override = None
        self.lock = threading.Lock()

    def contract(self):
        return {"registrationSchema": runner.REGISTRATION_SCHEMA,
                "observationsSchema": runner.OBSERVATIONS_SCHEMA,
                "gatewaySchema": runner.GATEWAY_SCHEMA,
                "readerViews": list(runner.REQUIRED_VIEWS), "ledgers": list(runner.REQUIRED_LEDGERS)}

    def health_value(self):
        return {
            **{name: True for name in runner.HEALTH_FLAGS},
            "pc5MemoryFreeMiB": 2048, "pc5MemoryBelow512Seconds": 0,
            "pc3DiskFreeBytes": 10_000, "pc3WalFreeBytes": 10_000,
            "quiet24h": {"observed": True, "active": False},
        } | deepcopy(self.health_overrides)

    def preflight(self, value):
        assert value == self.manifest
        return self.health_value() | {
            "inventoryRevision": value["inventoryRevision"],
            "devices": deepcopy(self.inventory_override or value["devices"]),
        }

    def health(self):
        self.health_count += 1
        return self.health_value()

    def placement(self, request_index, device_ids):
        with self.lock:
            self.placement_count += 1
            token = self.placement_count
        self.device_sets.append(tuple(device_ids))
        node_id = self.forced_node or sorted(device_ids)[request_index % len(device_ids)]
        return {"runId": f"run-{token}", "placement": {"snapshotId": f"snapshot-{token}", "nodeId": node_id},
                "leases": [{"leaseId": f"lease-{token}", "fencingToken": f"fence-{token}"}],
                "attempts": self.retries + 1, "retries": self.retries}

    def active_resources(self):
        return (({"cpu": 1}, {}) if self.bad_active else ({}, {}))

    def cancel_wave(self, wave_index, count, device_ids):
        self.cancel_calls.append((wave_index, count))
        self.device_sets.append(tuple(device_ids))
        return [{"requestId": f"cancel-{wave_index}-{index}", "runId": f"cancel-run-{wave_index}-{index}",
                 "status": "completed", "attempts": self.retries + 1, "retries": self.retries}
                for index in range(count)]

    def evidence_batch(self, count, device_ids):
        self.evidence_calls.append(count)
        self.device_sets.append(tuple(device_ids))
        return {"runCount": count, "failedCount": 0, "retries": self.retries,
                "attempts": count + self.retries, "maxConcurrency": 50}

    def export_collector_input(self, window_kind):
        scope = {"deviceIds": self.node_ids, "loadDeviceIds": self.load_ids,
                 "excludedDeviceIds": self.excluded_ids}
        registration = {"schemaVersion": runner.REGISTRATION_SCHEMA, "dataClass": "synthetic", **scope,
                        "window": self.manifest["windows"][window_kind],
                        "judgedMetrics": runner.JUDGED_METRICS[window_kind]}
        observations = {"schemaVersion": runner.OBSERVATIONS_SCHEMA, "dataClass": "synthetic", **scope,
                        "window": self.manifest["windows"][window_kind],
                        "judgedMetrics": runner.JUDGED_METRICS[window_kind],
                        "ledgers": {name: {"records": []} for name in runner.REQUIRED_LEDGERS}}
        return {"registration": registration, "observations": observations}

    def cleanup(self):
        self.cleanup_count += 1
        return {name: 0 for name in runner.CLEANUP_COUNTS}


def fake_collector(registration, observations):
    assert registration["schemaVersion"] == runner.REGISTRATION_SCHEMA
    assert observations["schemaVersion"] == runner.OBSERVATIONS_SCHEMA
    assert registration["deviceIds"] == observations["deviceIds"]
    assert registration["window"] == observations["window"]
    assert registration["judgedMetrics"] == observations["judgedMetrics"]
    assert set(observations["ledgers"]) == set(runner.REQUIRED_LEDGERS)
    return {"status": "MEETS_TARGET", "dataClass": "synthetic", "metrics": {}}


def fake_window_combiner(results):
    statuses = [result["status"] for result in results]
    status = "UNMEASURED" if "UNMEASURED" in statuses else (
        "BELOW_TARGET" if "BELOW_TARGET" in statuses else "MEETS_TARGET"
    )
    return {"status": status, "releaseAcceptanceStatus": status, "dataClass": "synthetic"}


def approval_files(value: dict, tmp_path: Path, *, tamper: bool = False) -> tuple[Path, Path]:
    key = Ed25519PrivateKey.generate()
    payload = {
        "manifestSha256": runner._digest(value), "sourceSha": value["sourceSha"], "runId": value["runId"],
        "deviceIds": [row["deviceId"] for row in value["devices"]],
        "requestBudget": runner._request_budget(value), "windows": value["windows"],
        "approvedBy": "release-owner", "approvedAt": "2025-12-31T00:00:00Z",
        "expiresAt": "2026-01-02T00:00:00Z",
    }
    signed = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    signature = key.sign(signed)
    if tamper:
        signature = bytes([signature[0] ^ 1]) + signature[1:]
    approval = tmp_path / "approval.json"
    public_key = tmp_path / "approval.pub"
    approval.write_text(json.dumps({"schemaVersion": runner.APPROVAL_SCHEMA, "payload": payload,
                                    "signature": base64.b64encode(signature).decode()}), encoding="utf-8")
    public_key.write_bytes(key.public_key().public_bytes_raw())
    return approval, public_key


def execute_signed(value: dict, adapter: FakeAdapter, tmp_path: Path, *, collector=fake_collector,
                   window_combiner=fake_window_combiner, tamper: bool = False) -> dict:
    approval, public_key = approval_files(value, tmp_path, tamper=tamper)
    return runner.execute(value, adapter=adapter, collector=collector, window_combiner=window_combiner,
                          approval_path=approval, approval_public_key=public_key,
                          journal_path=tmp_path / "resources.json", now=NOW)


def test_current_pc_layout_has_only_three_workers_and_self_observer() -> None:
    result = runner.plan(manifest(proposed=False))
    assert result["status"] == "UNMEASURED"
    assert result["planStatus"] == "BLOCKED"
    assert result["topology"]["cpIndependentWorkerCount"] == 3
    assert "four-cp-independent-ubuntu-workers-required" in result["topology"]["issues"]
    assert "observer-shares-measured-or-cp-host" in result["topology"]["issues"]
    assert "fifty-simultaneous-runs-do-not-fit" in result["topology"]["issues"]


def test_added_ubuntu_pc_satisfies_four_worker_topology_without_measuring() -> None:
    result = runner.plan(manifest())
    assert result["status"] == "UNMEASURED"
    assert result["planStatus"] == "READY"
    assert result["topology"]["registeredNodeCount"] == 5
    assert result["topology"]["cpIndependentWorkerCount"] == 4
    assert result["topology"]["timedWorkerIds"] == ["pc1", "pc2", "pc4", "pc6"]
    assert result["topology"]["excludedDeviceIds"] == ["pc3"]


@pytest.mark.parametrize("device_id,message", [
    ("pc1 ", "ASCII"), ("pc1\u200b", "ASCII"), ("p\u04411", "ASCII"),
])
def test_manifest_rejects_noncanonical_device_ids(device_id: str, message: str) -> None:
    value = manifest()
    value["devices"][1]["deviceId"] = device_id
    with pytest.raises(runner.ManifestError, match=message):
        runner.plan(value)


def test_manifest_rejects_case_insensitive_device_duplicate() -> None:
    value = manifest()
    value["devices"][1]["deviceId"] = "PC3"
    with pytest.raises(runner.ManifestError, match="case-insensitively duplicate"):
        runner.plan(value)


def test_execute_without_adapter_is_unmeasured_before_any_collection(tmp_path: Path) -> None:
    value = manifest()
    approval, public_key = approval_files(value, tmp_path)
    result = runner.execute(value, collector=lambda *args: pytest.fail("collector must not run"),
                            approval_path=approval, approval_public_key=public_key,
                            journal_path=tmp_path / "resources.json", now=NOW)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "ADAPTER_UNAVAILABLE"


def test_missing_collector_refuses_before_calling_adapter(tmp_path: Path, monkeypatch) -> None:
    value = manifest()
    adapter = FakeAdapter(value)
    monkeypatch.setattr(runner, "_collector_function", lambda: None)
    result = execute_signed(value, adapter, tmp_path, collector=None)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "COLLECTOR_UNAVAILABLE"
    assert adapter.placement_count == 0 and adapter.cleanup_count == 0


def test_manifest_boolean_and_unsigned_input_cannot_approve_execution(tmp_path: Path) -> None:
    value = manifest()
    value["executionApproved"] = True
    adapter = FakeAdapter(value)
    result = runner.execute(value, adapter=adapter, collector=fake_collector)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_NOT_APPROVED"
    assert adapter.placement_count == 0 and adapter.cleanup_count == 0


def test_bad_signature_and_changed_budget_are_refused(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    result = execute_signed(value, adapter, tmp_path, tamper=True)
    assert result["reason"] == "EXECUTION_NOT_APPROVED" and adapter.placement_count == 0
    approval, public_key = approval_files(value, tmp_path)
    value["evidenceRuns"] = 2
    result = runner.execute(value, adapter=adapter, collector=fake_collector, approval_path=approval,
                            approval_public_key=public_key, journal_path=tmp_path / "other.json", now=NOW)
    assert result["reason"] == "EXECUTION_NOT_APPROVED" and adapter.placement_count == 0


def test_fake_full_run_uses_fixed_budget_separate_windows_and_cleanup(tmp_path: Path, monkeypatch) -> None:
    value = manifest()
    adapter = FakeAdapter(value)
    monkeypatch.setattr(runner.placement_benchmark, "perf_counter_ns", FakeClock())
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "MEETS_TARGET"
    assert result["measurementScope"] == "FIVE_NODE_LOAD_TEST"
    assert result["execution"]["placementWaves"] == 9
    assert result["execution"]["placementRequests"] == 315
    assert result["execution"]["cancellationRequests"] == 200
    assert result["execution"]["evidenceRuns"] == 10_000
    assert adapter.placement_count == 315
    assert adapter.cancel_calls == [(index, 50) for index in range(4)]
    assert adapter.evidence_calls == [10_000]
    assert adapter.cleanup_count == 15 and result["cleanup"]["activeRuns"] == 0
    assert set(result["collectorResults"]) == {"evidence", "cancellation"}
    assert adapter.device_sets
    assert all(set(ids) == {"pc1", "pc2", "pc4", "pc6"} for ids in adapter.device_sets)
    assert all("pc3" not in ids and "pc5" not in ids for ids in adapter.device_sets)
    journal = json.loads((tmp_path / "resources.json").read_text(encoding="utf-8"))
    assert journal["status"] == "CLEAN" and journal["cleanupVerified"] is True


def test_reduced_nonempty_budget_is_synthetic_and_unmeasured(tmp_path: Path) -> None:
    value = reduced_manifest()
    result = execute_signed(value, FakeAdapter(value), tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "REQUEST_BUDGET_BELOW_TARGET"
    assert result["measurementScope"] == "SYNTHETIC_SMOKE"
    assert result["execution"]["placementRequests"] == 1
    assert result["execution"]["cancellationRequests"] == 1
    assert result["execution"]["evidenceRuns"] == 1


def test_empty_rungs_are_rejected() -> None:
    value = manifest()
    value["rungs"] = []
    with pytest.raises(runner.ManifestError, match="nonempty"):
        runner.plan(value)


def test_adapter_contract_mismatch_refuses_before_execution(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.contract = lambda: {"registrationSchema": "wrong"}
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "ADAPTER_CONTRACT_DIFFERS"
    assert adapter.placement_count == 0 and adapter.cleanup_count == 0


@pytest.mark.parametrize("cleanup", [
    {"activeRuns": 1}, {"activeRuns": False, "activeContainers": 99}, {"activeLeases": False},
])
def test_cleanup_residue_and_boolean_counts_prevent_promotion(tmp_path: Path, cleanup: dict) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.cleanup = lambda: {name: 0 for name in runner.CLEANUP_COUNTS} | cleanup
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "CLEANUP_UNVERIFIED"


def test_overbooking_stops_fake_execution_and_cleans_up(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.bad_active = True
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_INCOMPLETE"
    assert adapter.cleanup_count >= 1
    assert not adapter.cancel_calls and not adapter.evidence_calls


def test_all_placement_failures_stop_before_cancel_and_evidence(tmp_path: Path) -> None:
    value = manifest()
    adapter = FakeAdapter(value)

    def fail(*args):
        raise RuntimeError("synthetic placement failure")

    adapter.placement = fail
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["execution"]["placementFailures"] == 20
    assert result["execution"]["placementSuccesses"] == 0
    assert not adapter.cancel_calls and not adapter.evidence_calls


def test_cancel_and_evidence_failures_cannot_be_promoted(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.evidence_batch = lambda *args: {"runCount": 0, "failedCount": 1, "retries": 3,
                                            "attempts": 4, "maxConcurrency": 1}
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED" and result["execution"]["evidenceFailures"] == 1

    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.cancel_wave = lambda wave, count, ids: [{"status": "failed", "attempts": 1, "retries": 0}]
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED" and result["execution"]["cancellationFailures"] == 1


def test_diagnostic_rung_over_two_seconds_stops_staircase(tmp_path: Path, monkeypatch) -> None:
    value = manifest()
    value.update(rungs=[20, 35, 50], waves=3)
    adapter = FakeAdapter(value)
    monkeypatch.setattr(runner.placement_benchmark, "perf_counter_ns", FakeClock(3_000_000_000))
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert result["execution"]["placementWaves"] == 1
    assert adapter.placement_count == 20 and not adapter.evidence_calls


def test_forced_pc3_placement_and_inventory_drift_stop(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.forced_node = "pc3"
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED" and not adapter.evidence_calls

    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.inventory_override = deepcopy(value["devices"])
    adapter.inventory_override[1]["physicalOs"] = "windows"
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED" and adapter.placement_count == 0


def test_worker_limits_resources_and_protected_roles_are_plan_gates() -> None:
    value = manifest()
    value["devices"][1].update(maxTestRuns=50, cpuMillis=1, memoryBytes=1)
    value["devices"][-1].update(roles=["portal"], maxTestRuns=16, memoryBytes=1)
    result = runner.plan(value)
    assert result["planStatus"] == "BLOCKED"
    assert "worker-run-ceiling-exceeded:pc1" in result["topology"]["issues"]
    assert "worker-resource-envelope-too-small:pc1" in result["topology"]["issues"]
    assert "protected-device-has-test-runs:pc5" in result["topology"]["issues"]
    assert "observer-login-portal-roles-required" in result["topology"]["issues"]


@pytest.mark.parametrize("override", [
    {"pc5MemoryFreeMiB": 10}, {"pc5MemoryFreeMiB": 500, "pc5MemoryBelow512Seconds": 30},
    {"idpHealthy": False}, {"portalHealthy": None}, {"observerHealthy": False},
    {"pc3DiskFreeBytes": 1}, {"pc3WalFreeBytes": 1}, {"databaseHealthy": False},
    {"quiet24h": {"observed": False, "active": False}},
    {"quiet24h": {"observed": True, "active": True, "runId": "other",
                   "window": {"start": "2025-12-31T23:00:00Z", "end": "2026-01-01T23:00:00Z"}}},
    {"quiet24h": {"observed": True, "active": True, "runId": "fake-load",
                   "window": {"start": "2026-01-02T00:00:00Z", "end": "2026-01-03T00:00:00Z"}}},
    {"quiet24h": {"observed": True, "active": True,
                   "window": {"start": "2026-01-02T00:00:00Z", "end": "2026-01-03T00:00:00Z"}}},
])
def test_health_memory_disk_and_quiet_guards_fail_closed(tmp_path: Path, override: dict) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.health_overrides = override
    result = execute_signed(value, adapter, tmp_path)
    assert result["status"] == "UNMEASURED"
    assert adapter.placement_count == 0 and adapter.cleanup_count >= 1


def test_keyboard_interrupt_and_sigterm_still_cleanup(tmp_path: Path) -> None:
    for interrupt in (KeyboardInterrupt(), "sigterm"):
        value = reduced_manifest()
        adapter = FakeAdapter(value)

        def stop(*args, _interrupt=interrupt):
            if _interrupt == "sigterm":
                signal.raise_signal(signal.SIGTERM)
            raise _interrupt

        adapter.cancel_wave = stop
        result = execute_signed(value, adapter, tmp_path)
        assert result["status"] == "UNMEASURED"
        assert result["reason"] == ("EXECUTION_INTERRUPTED" if interrupt == "sigterm" else "EXECUTION_INCOMPLETE")
        assert adapter.cleanup_count >= 1


def test_active_journal_recovers_before_new_work(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    journal = tmp_path / "resources.json"
    journal.write_text(json.dumps({"status": "ACTIVE", "cleanupVerified": False, "runIds": ["stale-run"]}),
                       encoding="utf-8")
    approval, public_key = approval_files(value, tmp_path)
    result = runner.execute(value, adapter=adapter, collector=fake_collector,
                            window_combiner=fake_window_combiner, approval_path=approval,
                            approval_public_key=public_key, journal_path=journal, now=NOW)
    assert result["status"] == "UNMEASURED" and result["reason"] == "REQUEST_BUDGET_BELOW_TARGET"
    assert adapter.cleanup_count >= 2 and adapter.placement_count == 1


def test_retries_are_counted_separately(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)
    adapter.retries = 2
    result = execute_signed(value, adapter, tmp_path)
    assert result["execution"]["placementRequests"] == 3
    assert result["execution"]["placementRetries"] == 2
    assert result["execution"]["cancellationRequests"] == 3
    assert result["execution"]["cancellationRetries"] == 2
    assert result["execution"]["evidenceRetries"] == 2


def test_collector_below_target_has_distinct_cli_exit(tmp_path: Path, monkeypatch) -> None:
    value = manifest()
    source = tmp_path / "manifest.json"
    output = tmp_path / "result.json"
    source.write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(runner, "execute", lambda *args, **kwargs: {"status": "BELOW_TARGET"})
    assert runner.main(["--manifest", str(source), "--output", str(output), "--execute",
                        "--approval-file", str(tmp_path / "approval.json"),
                        "--approval-public-key", str(tmp_path / "approval.pub"),
                        "--journal", str(tmp_path / "resources.json")]) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "BELOW_TARGET"


def test_evidence_below_target_is_not_relabelled_unmeasured(tmp_path: Path) -> None:
    value = manifest()
    adapter = FakeAdapter(value)

    def below(registration, observations):
        return {"status": "BELOW_TARGET", "dataClass": "synthetic", "metrics": {}}

    result = execute_signed(value, adapter, tmp_path, collector=below)
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "EVIDENCE_WINDOW_BELOW_TARGET"
    assert not adapter.cancel_calls


def test_reduced_evidence_below_target_remains_unmeasured(tmp_path: Path) -> None:
    value = reduced_manifest()
    adapter = FakeAdapter(value)

    def below(registration, observations):
        return {"status": "BELOW_TARGET", "dataClass": "synthetic", "metrics": {}}

    result = execute_signed(value, adapter, tmp_path, collector=below)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "REQUEST_BUDGET_BELOW_TARGET"
    assert not adapter.cancel_calls


def cancellation_collector(status):
    def collect(registration, observations):
        current = status if "cancellation" in registration["judgedMetrics"] else "MEETS_TARGET"
        return {"status": current, "dataClass": "synthetic", "metrics": {}}
    return collect


def test_unmeasured_cancellation_reason_is_aligned(tmp_path: Path) -> None:
    value = manifest()
    result = execute_signed(value, FakeAdapter(value), tmp_path,
                            collector=cancellation_collector("UNMEASURED"))
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "COLLECTOR_UNMEASURED"


def test_unmeasured_cancellation_cannot_be_promoted_by_loose_combiner(tmp_path: Path) -> None:
    value = manifest()
    result = execute_signed(value, FakeAdapter(value), tmp_path,
                            collector=cancellation_collector("UNMEASURED"),
                            window_combiner=lambda results: {"status": "MEETS_TARGET"})
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_INCOMPLETE"
    assert result["failureClass"] == "ExecutionUnavailable"


def test_cancellation_below_target_reason_is_aligned(tmp_path: Path) -> None:
    value = manifest()
    result = execute_signed(value, FakeAdapter(value), tmp_path,
                            collector=cancellation_collector("BELOW_TARGET"))
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "CANCELLATION_WINDOW_BELOW_TARGET"


def test_cli_execute_requires_signed_approval_and_journal(tmp_path: Path) -> None:
    source = tmp_path / "manifest.json"
    output = tmp_path / "result.json"
    source.write_text(json.dumps(manifest()), encoding="utf-8")
    assert runner.main(["--manifest", str(source), "--output", str(output), "--execute"]) == 2
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "REJECTED"


class LifecycleAdapter:
    def __init__(self):
        self.calls = []
        self.change_on_reconnect = {}
        self.attempt_count = 1
        self.result_state = "succeeded"
        self.execution = {
            "runId": "run-long", "commandId": "command-long", "claimId": "claim-long",
            "instanceId": "instance-long", "state": "running", "startedAt": "2026-01-01T00:00:00Z",
            "connectionState": "connected", "createdNewExecution": False, "attemptCount": 1,
        }

    def long_run_start(self, launch):
        self.calls.append(("start", launch))
        return deepcopy(self.execution)

    def long_run_status(self, reference):
        self.calls.append(("status", reference))
        return deepcopy(self.execution)

    def long_run_reconnect(self, reference):
        self.calls.append(("reconnect", reference))
        return deepcopy(self.execution | self.change_on_reconnect)

    def long_run_result(self, reference):
        self.calls.append(("result", reference))
        return {"runId": reference["runId"], "state": self.result_state, "attemptCount": self.attempt_count}


def lifecycle(adapter, **changes):
    return runner.long_run_lifecycle(
        adapter, {"dataClass": "synthetic"}, disconnected_at=10, reconnected_at=20, **changes,
    )


def test_long_run_adapter_supports_start_status_reconnect_and_result_without_duplicate():
    adapter = LifecycleAdapter()
    result = runner.long_run_lifecycle(
        adapter, {"dataClass": "synthetic", "timeoutSeconds": 120}, disconnected_at=10, reconnected_at=20,
    )
    assert result["status"] == "MEETS_TARGET"
    assert result["reconnectCounted"] is True and result["duplicateExecutionCount"] == 0
    assert result["reconnectSeconds"] == 10
    assert [call[0] for call in adapter.calls] == ["start", "status", "reconnect", "result"]
    assert result["operationalAcceptance"] is False


def test_reconnect_with_new_instance_is_not_counted_as_reconnect():
    adapter = LifecycleAdapter()
    adapter.change_on_reconnect = {"instanceId": "new-instance", "createdNewExecution": True}
    result = lifecycle(adapter)
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "RECONNECT_CHANGED_EXECUTION_IDENTITY"
    assert result["reconnectCounted"] is False and result["duplicateExecutionCount"] == 1
    assert [call[0] for call in adapter.calls] == ["start", "status", "reconnect"]


def test_control_plane_node_disconnect_cannot_create_or_count_reconnected_work():
    adapter = LifecycleAdapter()
    result = runner.long_run_lifecycle(adapter, {"dataClass": "synthetic"},
                                       disconnect_scope="control-plane-node")
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "RECONNECT_NOT_VALID_FOR_NODE_DISCONNECT"
    assert result["reconnectCounted"] is False and adapter.calls == []


def test_result_collection_does_not_hide_duplicate_attempts():
    adapter = LifecycleAdapter()
    adapter.attempt_count = 2
    adapter.execution["attemptCount"] = 1
    result = lifecycle(adapter)
    assert result["status"] == "BELOW_TARGET"
    assert result["duplicateExecutionCount"] == 1
    assert result["reason"] == "LONG_RUN_RESULT_INCOMPLETE_OR_DUPLICATED"


def test_reconnect_without_external_disconnect_and_return_times_is_unmeasured():
    adapter = LifecycleAdapter()
    result = runner.long_run_lifecycle(adapter, {"dataClass": "synthetic"})
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "USER_RECONNECT_TIMING_REQUIRED"
    assert adapter.calls == []


def test_same_instance_with_lost_cp_node_connection_is_not_a_duplicate():
    adapter = LifecycleAdapter()
    adapter.change_on_reconnect = {"connectionState": "lost"}
    result = lifecycle(adapter)
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "LONG_RUN_CONNECTION_LOST"
    assert result["duplicateExecutionCount"] == 0


def test_execution_that_ended_during_user_disconnect_is_not_a_duplicate_or_reconnect():
    adapter = LifecycleAdapter()
    adapter.change_on_reconnect = {"state": "succeeded", "connectionState": "ended"}
    result = lifecycle(adapter)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_ENDED_BEFORE_RECONNECT"
    assert result["duplicateExecutionCount"] == 0 and result["resultState"] == "succeeded"


def test_same_execution_reconnected_after_sixty_seconds_is_below_target():
    adapter = LifecycleAdapter()
    result = runner.long_run_lifecycle(
        adapter, {"dataClass": "synthetic"}, disconnected_at=10, reconnected_at=71,
    )
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "USER_RECONNECT_LIMIT_EXCEEDED"
    assert result["reconnectSeconds"] == 61 and result["duplicateExecutionCount"] == 0


def test_second_attempt_after_reconnect_is_duplicate_even_with_same_instance():
    adapter = LifecycleAdapter()
    adapter.change_on_reconnect = {"attemptCount": 2}
    result = lifecycle(adapter)
    assert result["status"] == "BELOW_TARGET"
    assert result["reason"] == "RECONNECT_ATTEMPT_COUNT_DIFFERS"
    assert result["duplicateExecutionCount"] == 1
