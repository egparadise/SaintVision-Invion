from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import threading

import pytest

from tools import run_five_node_release_load as runner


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
        "dataClass": "synthetic", "executionApproved": False,
        "observerDeviceId": "pc5", "serviceDeviceId": "pc3", "devices": devices,
    }


class FakeClock:
    def __init__(self):
        self.value = 0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            self.value += 1_000_000
            return self.value


class FakeAdapter:
    def __init__(self, value: dict):
        self.manifest = value
        self.node_ids = [row["deviceId"] for row in value["devices"] if "node" in row["roles"]]
        self.load_ids = [row["deviceId"] for row in value["devices"]
                         if row["nodeRole"] == "worker" and row["physicalOs"] == "ubuntu"
                         and not {"control-plane", "database", "login", "observer"}.intersection(row["roles"])]
        self.excluded_ids = [device_id for device_id in self.node_ids if device_id not in self.load_ids]
        self.placement_count = 0
        self.cancel_calls = []
        self.evidence_calls = []
        self.device_sets = []
        self.cleanup_count = 0
        self.bad_active = False
        self.lock = threading.Lock()

    def contract(self):
        return {"registrationSchema": runner.REGISTRATION_SCHEMA,
                "observationsSchema": runner.OBSERVATIONS_SCHEMA,
                "gatewaySchema": runner.GATEWAY_SCHEMA,
                "readerViews": list(runner.REQUIRED_VIEWS), "ledgers": list(runner.REQUIRED_LEDGERS)}

    def placement(self, request_index, device_ids):
        with self.lock:
            self.placement_count += 1
            token = self.placement_count
        self.device_sets.append(tuple(device_ids))
        node_id = sorted(device_ids)[request_index % len(device_ids)]
        return {"placement": {"snapshotId": f"snapshot-{token}", "nodeId": node_id},
                "leases": [{"fencingToken": f"fence-{token}"}]}

    def active_resources(self):
        return (({"cpu": 1}, {}) if self.bad_active else ({}, {}))

    def cancel_wave(self, wave_index, count, device_ids):
        self.cancel_calls.append((wave_index, count))
        self.device_sets.append(tuple(device_ids))
        return [{"requestId": f"cancel-{wave_index}-{index}"} for index in range(count)]

    def evidence_batch(self, count, device_ids):
        self.evidence_calls.append(count)
        self.device_sets.append(tuple(device_ids))
        return {"runCount": count}

    def export_collector_input(self):
        scope = {"deviceIds": self.node_ids, "loadDeviceIds": self.load_ids,
                 "excludedDeviceIds": self.excluded_ids}
        registration = {"schemaVersion": runner.REGISTRATION_SCHEMA, "dataClass": "synthetic", **scope}
        observations = {"schemaVersion": runner.OBSERVATIONS_SCHEMA, "dataClass": "synthetic", **scope,
                        "ledgers": {name: {"records": []} for name in runner.REQUIRED_LEDGERS}}
        return {"registration": registration, "observations": observations}

    def cleanup(self):
        self.cleanup_count += 1
        return {"activeRuns": 0, "activeLeases": 0}


def fake_collector(registration, observations):
    assert registration["schemaVersion"] == runner.REGISTRATION_SCHEMA
    assert observations["schemaVersion"] == runner.OBSERVATIONS_SCHEMA
    assert registration["deviceIds"] == observations["deviceIds"]
    assert set(observations["ledgers"]) == set(runner.REQUIRED_LEDGERS)
    return {"status": "MEETS_TARGET", "dataClass": "synthetic", "metrics": {}}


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


def test_execute_without_adapter_is_unmeasured_before_any_collection() -> None:
    value = manifest()
    value["executionApproved"] = True
    result = runner.execute(value, collector=lambda *args: pytest.fail("collector must not run"))
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "ADAPTER_UNAVAILABLE"


def test_missing_collector_refuses_before_calling_adapter() -> None:
    value = manifest()
    value["executionApproved"] = True
    adapter = FakeAdapter(value)
    result = runner.execute(value, adapter=adapter)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "COLLECTOR_UNAVAILABLE"
    assert adapter.placement_count == 0 and adapter.cleanup_count == 0


def test_unapproved_execution_is_refused() -> None:
    result = runner.execute(manifest(), adapter=FakeAdapter(manifest()), collector=fake_collector)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_NOT_APPROVED"


def test_fake_full_run_reuses_placement_engine_and_aligns_schema_two(monkeypatch) -> None:
    value = manifest()
    value["executionApproved"] = True
    adapter = FakeAdapter(value)
    clock = FakeClock()
    monkeypatch.setattr(runner.placement_benchmark, "perf_counter_ns", clock)
    original = runner.placement_benchmark.run_round
    rounds = []

    def tracked(**kwargs):
        rounds.append(kwargs["name"])
        return original(**kwargs)

    monkeypatch.setattr(runner.placement_benchmark, "run_round", tracked)
    result = runner.execute(value, adapter=adapter, collector=fake_collector)
    assert result["status"] == "MEETS_TARGET"
    assert result["execution"] == {
        "placementWaves": 9, "placementRequests": 315,
        "cancellationRequests": 200, "evidenceRuns": 10_000,
    }
    assert len(rounds) == 9
    assert adapter.placement_count == 315
    assert adapter.cancel_calls == [(index, 50) for index in range(4)]
    assert adapter.evidence_calls == [10_000]
    assert adapter.cleanup_count == 1 and result["cleanup"]["activeRuns"] == 0
    assert adapter.device_sets
    assert all(set(ids) == {"pc1", "pc2", "pc4", "pc6"} for ids in adapter.device_sets)
    assert all("pc3" not in ids and "pc5" not in ids for ids in adapter.device_sets)


def test_adapter_contract_mismatch_refuses_before_execution() -> None:
    value = manifest()
    value["executionApproved"] = True
    adapter = FakeAdapter(value)
    adapter.contract = lambda: {"registrationSchema": "wrong"}
    result = runner.execute(value, adapter=adapter, collector=fake_collector)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "ADAPTER_CONTRACT_DIFFERS"
    assert adapter.placement_count == 0 and adapter.cleanup_count == 0


def test_cleanup_residue_prevents_collector_result_promotion() -> None:
    value = manifest()
    value.update(executionApproved=True, rungs=(1,), waves=1, cancelWaves=1, cancelWaveSize=1, evidenceRuns=1)
    adapter = FakeAdapter(value)
    adapter.cleanup = lambda: {"activeRuns": 1, "activeLeases": 0}
    result = runner.execute(value, adapter=adapter, collector=fake_collector)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "CLEANUP_UNVERIFIED"


def test_overbooking_stops_fake_execution_and_cleans_up() -> None:
    value = manifest()
    value["executionApproved"] = True
    adapter = FakeAdapter(value)
    adapter.bad_active = True
    result = runner.execute(value, adapter=adapter, collector=fake_collector)
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "EXECUTION_INCOMPLETE"
    assert adapter.cleanup_count == 1
    assert not adapter.cancel_calls and not adapter.evidence_calls


def test_cli_execute_without_live_connection_writes_unmeasured(tmp_path: Path) -> None:
    value = manifest()
    value["executionApproved"] = True
    source = tmp_path / "manifest.json"
    output = tmp_path / "result.json"
    source.write_text(json.dumps(value), encoding="utf-8")
    assert runner.main(["--manifest", str(source), "--output", str(output), "--execute"]) == 3
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "UNMEASURED"
    assert result["reason"] == "ADAPTER_UNAVAILABLE"
