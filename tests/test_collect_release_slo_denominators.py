from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from tools import collect_release_slo_denominators as collector


START = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)


def at(seconds: int) -> str:
    return (START + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def registration() -> dict:
    return {
        "schemaVersion": collector.REGISTRATION_SCHEMA,
        "registrationId": "synthetic-registration",
        "commit": "a" * 40,
        "dataClass": "synthetic",
        "denominatorSelection": "all-eligible",
        "registeredAt": "2026-01-01T00:00:00Z",
        "window": {"start": at(0), "end": at(600)},
        "arrivalDeadline": at(660),
        "judgedMetrics": list(collector.METRIC_NAMES),
        "routes": ["/v1/runs/cancel", "/v1/evidence", "/v1/runs", "/v1/nodes"],
        "tenantIds": ["tenant-a"],
        "deviceIds": ["pc1", "pc2", "pc3", "pc4", "pc5"],
        "loadDeviceIds": ["pc1", "pc2", "pc3", "pc4"],
        "excludedDeviceIds": ["pc5"],
        "excludedDeviceReasons": {"pc5": "control-plane-colocated"},
        "source": {"sourceId": "registration-source", "collectorId": "registrar",
                   "sourceFile": "registration-source.json"},
        "priorWindows": {"requestIds": [], "eventIds": [], "traceIds": [], "evidenceIds": []},
        "targets": {
            "cancellations": [
                {"requestId": "cancel-1", "tenantId": "tenant-a", "route": "/v1/runs/cancel",
                 "acceptedAt": at(10)},
                {"requestId": "cancel-2", "tenantId": "tenant-a", "route": "/v1/runs/cancel",
                 "acceptedAt": at(20)},
            ],
            "evidenceEvents": [
                {"eventId": "event-1", "tenantId": "tenant-a", "route": "/v1/evidence",
                 "occurredAt": at(30)},
                {"eventId": "event-2", "tenantId": "tenant-a", "route": "/v1/evidence",
                 "occurredAt": at(40)},
            ],
            "traces": [
                {"traceId": "a" * 32, "tenantId": "tenant-a", "route": "/v1/runs",
                 "startedAt": at(50), "requiredSegments": ["accepted", "stopped", "released"]},
            ],
        },
    }


def ledger(name: str, records: list[dict]) -> dict:
    return {
        "ledgerId": f"synthetic-{name}", "independent": True, "access": "read-only",
        "sourceId": f"{name}-source", "collectorId": f"{name}-collector",
        "sourceFile": f"{name}-source.json", "ingestedAt": at(650), "records": records,
    }


def bind(record: dict, target: dict, registered: dict, device_id: str = "pc1") -> dict:
    bound = record | {
        "commit": registered["commit"], "tenantId": target["tenantId"], "route": target["route"],
        "window": deepcopy(registered["window"]), "dataClass": registered["dataClass"],
    }
    if registered["deviceIds"]:
        bound["deviceId"] = device_id
    return bound


def occurrence_rows(registered: dict) -> list[dict]:
    rows = [{"kind": kind, "target": deepcopy(target), "dataClass": registered["dataClass"]}
            for kind, targets in registered["targets"].items() for target in targets]
    if registered["deviceIds"]:
        for row in rows:
            row["deviceId"] = "pc1"
    return rows


def observations() -> dict:
    registered = registration()
    cancel_targets = registered["targets"]["cancellations"]
    evidence_targets = registered["targets"]["evidenceEvents"]
    trace_target = registered["targets"]["traces"][0]
    cancellations = [
        bind({"requestId": "cancel-1", "status": "completed", "actualStopAt": at(11),
              "resourcesReleasedAt": at(12), "clockSources": ["node-clock", "db-clock"],
              "clockMaxErrorSeconds": "0", "clockObservedAt": at(12)}, cancel_targets[0], registered, "pc1"),
        bind({"requestId": "cancel-2", "status": "completed", "actualStopAt": at(22),
              "resourcesReleasedAt": at(23), "clockSources": ["node-clock", "db-clock"],
              "clockMaxErrorSeconds": "0", "clockObservedAt": at(23)}, cancel_targets[1], registered, "pc2"),
    ]
    evidence = [
        bind({"eventId": "event-1", "status": "stored", "evidenceId": "evidence-1", "storedAt": at(31)},
             evidence_targets[0], registered, "pc3"),
        bind({"eventId": "event-2", "status": "stored", "evidenceId": "evidence-2", "storedAt": at(41)},
             evidence_targets[1], registered, "pc4"),
    ]
    traces = [
        bind({"traceId": "a" * 32, "spanId": f"span-{index}", "segment": segment, "status": "complete",
              "startedAt": at(50 + index * 2), "endedAt": at(51 + index * 2)}, trace_target, registered)
        for index, segment in enumerate(trace_target["requiredSegments"])
    ]
    devices = [{
        "deviceId": device_id, "dataClass": registered["dataClass"], "status": "observed",
        "observedAt": at(60), "commit": registered["commit"], "tenantId": "tenant-a",
        "route": "/v1/nodes", "window": deepcopy(registered["window"]),
    } for device_id in registered["deviceIds"]]
    return {
        "schemaVersion": collector.OBSERVATIONS_SCHEMA,
        "registrationId": registered["registrationId"],
        "commit": registered["commit"], "dataClass": registered["dataClass"],
        "registeredAt": registered["registeredAt"], "window": deepcopy(registered["window"]),
        "arrivalDeadline": registered["arrivalDeadline"], "routes": deepcopy(registered["routes"]),
        "judgedMetrics": deepcopy(registered["judgedMetrics"]),
        "tenantIds": deepcopy(registered["tenantIds"]), "deviceIds": deepcopy(registered["deviceIds"]),
        "loadDeviceIds": deepcopy(registered["loadDeviceIds"]),
        "excludedDeviceIds": deepcopy(registered["excludedDeviceIds"]),
        "excludedDeviceReasons": deepcopy(registered["excludedDeviceReasons"]),
        "ingestedAt": at(650), "finalizedAt": at(651), "revision": 1, "revisionChain": [],
        "ledgers": {
            "occurrence": ledger("occurrence", occurrence_rows(registered)),
            "device": ledger("device", devices),
            "cancellation": ledger("cancellation", cancellations),
            "evidence": ledger("evidence", evidence),
            "trace": ledger("trace", traces),
        },
    }


def evaluate() -> dict:
    return collector.collect(registration(), observations())


def operational_inputs() -> tuple[dict, dict]:
    registered = registration()
    observed = observations()
    registered["dataClass"] = observed["dataClass"] = "operational"
    for value in observed["ledgers"].values():
        for row in value["records"]:
            row["dataClass"] = "operational"
    registered["operationalApproval"] = {
        "approvalId": "approval-fixture", "approvedAt": "2025-12-31T23:59:00Z",
    }
    return registered, observed


def test_complete_synthetic_measurement_cannot_be_an_operational_pass() -> None:
    result = evaluate()
    assert result["status"] == "MEETS_TARGET"
    assert result["dataClass"] == "synthetic"
    assert result["operationalAcceptanceEligible"] is False
    assert result["sourceVerification"]["status"] == "UNVERIFIED"
    assert result["sourceVerification"]["preRegistrationPinned"] is False
    assert result["longTermPerformance"] == "NOT_INFERRED"
    assert result["sampleCounts"] == {
        "cancellationRequests": 2, "evidenceEvents": 2, "traces": 1, "requiredTraceSegments": 3,
    }
    cancellation = result["metrics"]["cancellation"]
    assert cancellation["p95Seconds"] == "3"
    assert cancellation["maxObservedSeconds"] == "3"
    assert cancellation["nearestRank"] == 2 and cancellation["sampleCount"] == 2
    assert cancellation["overTenSecondOrUnconfirmedCount"] == 0 and cancellation["unconfirmedCount"] == 0
    assert result["metrics"]["evidence"]["recordedRate"] == 1
    assert result["metrics"]["evidence"]["comparison"] == "integer-cross-multiplication"
    assert result["metrics"]["evidence"]["recordedRatio"] == {"numerator": 2, "denominator": 2}
    assert result["metrics"]["trace"]["completeRunRate"] == 1
    assert result["metrics"]["trace"]["comparison"] == "integer-cross-multiplication"
    assert result["measurement"]["loadTest"]["kind"] == "FIVE_NODE_LOAD_TEST"
    assert result["measurement"]["loadTest"]["nodeCount"] == 5
    assert result["measurement"]["loadTest"]["observedDeviceCount"] == 5
    assert result["measurement"]["operationalWindow"] is None


def test_operational_input_reports_metrics_without_a_verdict() -> None:
    registered, observed = operational_inputs()
    registered["externalReference"] = "locally-created-reference"
    result = collector.collect(registered, observed)
    assert result["status"] == "OPERATIONAL_OBSERVED_UNVERIFIED"
    assert result["dataClass"] == "operational"
    assert result["resultScope"] == "OPERATIONAL_OBSERVATION_ONLY"
    assert result["operationalAcceptanceEligible"] is False
    assert result["sourceVerification"]["status"] == "UNVERIFIED"
    assert result["sourceVerification"]["preRegistrationPinned"] is False
    assert all("status" not in metric and "meetsTarget" not in metric
               for metric in result["metrics"].values())
    assert result["measurement"]["loadTest"] is None
    assert result["measurement"]["operationalWindow"]["sampleCounts"] == result["sampleCounts"]
    assert result["measurement"]["operationalWindow"]["observedDeviceCount"] == 5
    assert result["measurement"]["operationalWindow"]["period"] == {
        "start": registered["window"]["start"], "end": registered["window"]["end"],
    }


def test_operational_classification_mismatch_is_rejected() -> None:
    registered = registration()
    registered["dataClass"] = "operational"
    with pytest.raises(collector.InputError, match="observations scope differs: dataClass"):
        collector.collect(registered, observations())


def test_successful_only_denominator_is_rejected() -> None:
    registered = registration()
    registered["denominatorSelection"] = "successful-only"
    with pytest.raises(collector.InputError, match="every eligible target"):
        collector.collect(registered, observations())


def test_deleted_target_cannot_turn_one_of_two_into_one_of_one() -> None:
    registered = registration()
    observed = observations()
    del registered["targets"]["evidenceEvents"][1]
    del observed["ledgers"]["evidence"]["records"][1]
    with pytest.raises(collector.InputError, match="occurrence ledger differs"):
        collector.collect(registered, observed)


def test_occurrence_ledger_must_contain_every_actual_target() -> None:
    observed = observations()
    del observed["ledgers"]["occurrence"]["records"][0]
    with pytest.raises(collector.InputError, match="occurrence ledger differs"):
        collector.collect(registration(), observed)


@pytest.mark.parametrize("missing", ["actualStopAt", "resourcesReleasedAt"])
def test_cancel_status_is_not_completion_without_stop_and_resource_release(missing: str) -> None:
    observed = observations()
    del observed["ledgers"]["cancellation"]["records"][0][missing]
    result = collector.collect(registration(), observed)
    metric = result["metrics"]["cancellation"]
    assert metric["counts"]["missing"] == 1
    assert metric["withinTarget"] == 1
    assert result["status"] == "BELOW_TARGET"


def test_cancel_timeout_uses_exact_acceptance_to_release_time() -> None:
    observed = observations()
    observed["ledgers"]["cancellation"]["records"][0]["resourcesReleasedAt"] = at(21)
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["counts"] == {
        "denominator": 2, "completed": 2, "missing": 0, "failures": 0, "duplicates": 0,
        "timeouts": 0, "emptySegments": 0, "clockSkew": 0,
    }
    assert metric["withinTarget"] == 1
    assert metric["confirmedOverTenSecondCount"] == 1
    assert metric["overTenSecondOrUnconfirmedCount"] == 1
    assert metric["maxObservedSeconds"] == "11"
    assert metric["meetsTarget"] is False


def test_submicrosecond_overrun_is_not_truncated_to_ten_seconds() -> None:
    observed = observations()
    record = observed["ledgers"]["cancellation"]["records"][0]
    record["resourcesReleasedAt"] = "2026-01-01T00:01:20.000000900Z"
    record["clockObservedAt"] = at(21)
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["counts"]["timeouts"] == 0
    assert metric["confirmedOverTenSecondCount"] == 1
    assert metric["withinTarget"] == 1
    assert metric["maxObservedSeconds"] == "10.0000009"
    assert metric["meetsTarget"] is False


def test_clock_uncertainty_at_ten_seconds_is_unresolved_not_pass() -> None:
    observed = observations()
    record = observed["ledgers"]["cancellation"]["records"][0]
    record["resourcesReleasedAt"] = "2026-01-01T00:01:19.9999999995Z"
    record["clockMaxErrorSeconds"] = "0.000000001"
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["counts"]["clockSkew"] == 1
    assert metric["withinTarget"] == 1
    assert metric["meetsTarget"] is False


def test_failed_and_unobserved_cancellations_remain_in_the_denominator() -> None:
    observed = observations()
    records = observed["ledgers"]["cancellation"]["records"]
    records[1]["status"] = "failed"
    for key in ("actualStopAt", "resourcesReleasedAt"):
        del records[1][key]
    del records[0]
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["counts"]["denominator"] == 2
    assert metric["counts"]["missing"] == 1
    assert metric["counts"]["failures"] == 1
    assert metric["withinTarget"] == 0


def test_missing_independent_ledger_is_unmeasured_not_pass() -> None:
    observed = observations()
    del observed["ledgers"]["evidence"]
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["metrics"]["evidence"]["status"] == "UNMEASURED"
    assert "evidence independent read-only ledger" in result["missingInputs"]


def test_non_independent_ledger_cannot_measure_a_rate() -> None:
    observed = observations()
    observed["ledgers"]["trace"]["independent"] = False
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["metrics"]["trace"]["completeRunRate"] is None


def test_same_source_is_not_independent_even_with_another_ledger_name() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["sourceId"] = observed["ledgers"]["cancellation"]["sourceId"]
    with pytest.raises(collector.InputError, match="independent sources"):
        collector.collect(registration(), observed)


def test_registration_and_occurrence_sources_must_differ() -> None:
    observed = observations()
    observed["ledgers"]["occurrence"]["sourceFile"] = registration()["source"]["sourceFile"]
    with pytest.raises(collector.InputError, match="independent sources"):
        collector.collect(registration(), observed)


def test_no_preregistered_targets_is_unmeasured() -> None:
    registered = registration()
    registered["targets"] = {"cancellations": [], "evidenceEvents": [], "traces": []}
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = []
    for name in ("cancellation", "evidence", "trace"):
        observed["ledgers"][name]["records"] = []
    result = collector.collect(registered, observed)
    assert result["status"] == "UNMEASURED"
    assert all(metric["status"] == "UNMEASURED" for metric in result["metrics"].values())
    assert len(result["missingInputs"]) >= 3


def test_evidence_id_cannot_fill_two_events() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["records"][1]["evidenceId"] = "evidence-1"
    with pytest.raises(collector.InputError, match="evidenceId reused"):
        collector.collect(registration(), observed)


def test_evidence_id_cannot_be_reused_from_a_prior_window() -> None:
    registered = registration()
    registered["priorWindows"]["evidenceIds"] = ["evidence-1"]
    with pytest.raises(collector.InputError, match="prior window"):
        collector.collect(registered, observations())


def test_evidence_anomalies_have_separate_counts() -> None:
    registered = registration()
    events = registered["targets"]["evidenceEvents"]
    for index in range(3, 7):
        events.append({"eventId": f"event-{index}", "tenantId": "tenant-a", "route": "/v1/evidence",
                       "occurredAt": at(30 + index)})
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    records = observed["ledgers"]["evidence"]["records"]
    del records[1]
    records.extend([
        bind({"eventId": "event-3", "status": "failed"}, events[2], registered),
        bind({"eventId": "event-4", "status": "timeout"}, events[3], registered),
        bind({"eventId": "event-5", "status": "stored", "evidenceId": "evidence-5", "storedAt": at(36)}, events[4], registered),
        bind({"eventId": "event-5", "status": "stored", "evidenceId": "evidence-5", "storedAt": at(36)}, events[4], registered),
        bind({"eventId": "event-6", "status": "stored", "evidenceId": "evidence-6", "storedAt": at(0)}, events[5], registered),
    ])
    metric = collector.collect(registered, observed)["metrics"]["evidence"]
    assert metric["counts"] == {
        "denominator": 6, "completed": 1, "missing": 1, "failures": 1, "duplicates": 1,
        "timeouts": 1, "emptySegments": 0, "clockSkew": 1,
    }
    assert metric["recordedRate"] == 1 / 6


def test_trace_anomalies_and_empty_segments_have_separate_counts() -> None:
    registered = registration()
    registered["targets"]["traces"][0]["requiredSegments"] = [
        "good", "missing", "failed", "timeout", "duplicate", "clock", "",
    ]
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    target = registered["targets"]["traces"][0]
    raw = [
        {"segment": "good", "status": "complete", "startedAt": at(50), "endedAt": at(51)},
        {"segment": "failed", "status": "failed"},
        {"segment": "timeout", "status": "timeout"},
        {"segment": "duplicate", "status": "complete", "startedAt": at(51), "endedAt": at(52)},
        {"segment": "duplicate", "status": "complete", "startedAt": at(51), "endedAt": at(52)},
        {"segment": "clock", "status": "complete", "startedAt": at(52), "endedAt": at(51)},
    ]
    observed["ledgers"]["trace"]["records"] = [
        bind({"traceId": "a" * 32, "spanId": f"span-{index}", **record}, target, registered)
        for index, record in enumerate(raw)
    ]
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["counts"] == {
        "denominator": 1, "completed": 0, "missing": 1, "failures": 1, "duplicates": 1,
        "timeouts": 1, "emptySegments": 1, "clockSkew": 1,
    }
    assert metric["requiredSegmentCount"] == 7
    assert metric["completeRunRate"] == 0
    assert metric["meetsTarget"] is False


def test_only_empty_trace_requirements_are_unmeasured() -> None:
    registered = registration()
    registered["targets"]["traces"][0]["requiredSegments"] = []
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    observed["ledgers"]["trace"]["records"] = []
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["status"] == "UNMEASURED"
    assert metric["counts"]["denominator"] == 1
    assert metric["requiredSegmentCount"] == 0
    assert metric["counts"]["emptySegments"] == 1


def test_unregistered_successful_observation_is_rejected() -> None:
    observed = observations()
    target = registration()["targets"]["evidenceEvents"][0]
    observed["ledgers"]["evidence"]["records"].append(bind({
        "eventId": "unregistered-success", "status": "stored", "evidenceId": "extra", "storedAt": at(42),
    }, target, registration()))
    with pytest.raises(collector.InputError, match="unregistered event"):
        collector.collect(registration(), observed)


@pytest.mark.parametrize("field,value,message", [
    ("registeredAt", "2026-01-01T00:02:00Z", "before the window"),
    ("routes", ["/v1/other"], "outside the registered scope"),
    ("tenantIds", ["tenant-b"], "outside the registered scope"),
])
def test_registration_is_prior_and_scope_closed(field: str, value, message: str) -> None:
    registered = registration()
    registered[field] = value
    with pytest.raises(collector.InputError, match=message):
        collector.collect(registered, observations())


@pytest.mark.parametrize("field", ["commit", "dataClass", "window", "routes", "tenantIds", "deviceIds"])
def test_observation_header_must_match_registration(field: str) -> None:
    observed = observations()
    observed[field] = "b" * 40 if field == "commit" else (
        "operational" if field == "dataClass" else {"start": at(0), "end": at(599)} if field == "window" else []
    )
    with pytest.raises(collector.InputError, match="observations scope differs"):
        collector.collect(registration(), observed)


@pytest.mark.parametrize("field,value", [
    ("commit", "b" * 40), ("tenantId", "tenant-b"), ("route", "/v1/runs"),
    ("window", {"start": at(0), "end": at(599)}), ("dataClass", "operational"),
    ("deviceId", "unregistered-device"),
])
def test_each_observation_row_is_scope_bound(field: str, value) -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["records"][0][field] = value
    with pytest.raises(collector.InputError, match="observation record scope differs"):
        collector.collect(registration(), observed)


def test_single_process_fixture_is_not_called_a_five_node_load_test() -> None:
    registered = registration()
    observed = observations()
    registered["deviceIds"] = observed["deviceIds"] = []
    registered["loadDeviceIds"] = observed["loadDeviceIds"] = []
    registered["excludedDeviceIds"] = observed["excludedDeviceIds"] = []
    registered["excludedDeviceReasons"] = observed["excludedDeviceReasons"] = {}
    for value in observed["ledgers"].values():
        for row in value["records"]:
            row.pop("deviceId", None)
    observed["ledgers"]["device"]["records"] = []
    result = collector.collect(registered, observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["kind"] == "SYNTHETIC_FIXTURE"
    assert result["measurement"]["loadTest"]["observedDeviceCount"] == 0
    assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False
    assert "nodeCount" not in result["measurement"]["loadTest"]


def test_four_observed_devices_do_not_claim_a_five_node_load_test() -> None:
    observed = observations()
    observed["ledgers"]["device"]["records"] = [
        row for row in observed["ledgers"]["device"]["records"] if row["deviceId"] != "pc5"
    ]
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["kind"] == "SYNTHETIC_LOAD_TEST"
    assert result["measurement"]["loadTest"]["observedDeviceCount"] == 4
    assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False
    assert "nodeCount" not in result["measurement"]["loadTest"]


def test_missing_device_ledger_cannot_use_load_rows_for_five_node_claim() -> None:
    observed = observations()
    del observed["ledgers"]["device"]
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["observedDeviceCount"] == 0
    assert "independent device observation ledger" in result["missingInputs"]


def test_empty_device_ledger_is_not_five_observed_devices() -> None:
    observed = observations()
    observed["ledgers"]["device"]["records"] = []
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False


def test_non_independent_device_ledger_is_not_five_observed_devices() -> None:
    observed = observations()
    observed["ledgers"]["device"]["independent"] = False
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert "independent device observation ledger" in result["missingInputs"]


def test_occurrence_row_cannot_replace_the_device_ledger() -> None:
    observed = observations()
    del observed["ledgers"]["device"]
    observed["ledgers"]["occurrence"]["records"][0]["deviceId"] = "pc5"
    result = collector.collect(registration(), observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["observedDeviceCount"] == 0


def test_every_load_device_needs_actual_load_rows() -> None:
    observed = observations()
    for name in ("cancellation", "evidence", "trace"):
        for row in observed["ledgers"][name]["records"]:
            row["deviceId"] = "pc1"
    result = collector.collect(registration(), observed)
    counts = result["measurement"]["loadTest"]["loadDeviceSampleCounts"]
    assert result["status"] == "UNMEASURED"
    assert counts == {"pc1": 7, "pc2": 0, "pc3": 0, "pc4": 0}
    assert "actual load record for every registered loadDeviceIds entry" in result["missingInputs"]


def test_excluded_control_device_cannot_carry_load_rows() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["records"][0]["deviceId"] = "pc5"
    with pytest.raises(collector.InputError, match="observation record scope differs"):
        collector.collect(registration(), observed)


def test_duplicate_device_observation_is_rejected() -> None:
    observed = observations()
    observed["ledgers"]["device"]["records"].append(
        deepcopy(observed["ledgers"]["device"]["records"][0])
    )
    with pytest.raises(collector.InputError, match="duplicate device observation"):
        collector.collect(registration(), observed)


@pytest.mark.parametrize("ids,message", [
    (["n1", "N1", "n2", "n3", "n4"], "case-insensitive duplicates"),
    (["pc1 ", "pc2", "pc3", "pc4", "pc5"], "ASCII"),
    (["pc1\u200b", "pc2", "pc3", "pc4", "pc5"], "ASCII"),
    (["p\u04411", "pc2", "pc3", "pc4", "pc5"], "ASCII"),
])
def test_device_ids_are_ascii_and_case_insensitively_unique(ids: list[str], message: str) -> None:
    registered = registration()
    registered["deviceIds"] = ids
    registered["loadDeviceIds"] = ids[:4]
    registered["excludedDeviceIds"] = ids[4:]
    with pytest.raises(collector.InputError, match=message):
        collector.collect(registered, observations())


def test_window_end_is_excluded_so_adjacent_windows_do_not_double_count() -> None:
    registered = registration()
    registered["targets"]["evidenceEvents"][0]["occurredAt"] = at(600)
    with pytest.raises(collector.InputError, match="outside the registered window"):
        collector.collect(registered, observations())


def test_completion_grace_is_bounded_by_arrival_deadline_not_window_end() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["records"][0]["storedAt"] = at(601)
    assert collector.collect(registration(), observed)["status"] == "MEETS_TARGET"
    observed["ledgers"]["evidence"]["records"][0]["storedAt"] = at(661)
    metric = collector.collect(registration(), observed)["metrics"]["evidence"]
    assert metric["counts"]["timeouts"] == 1


def test_late_ingestion_is_rejected_even_when_storage_time_is_inside_window() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["ingestedAt"] = at(661)
    with pytest.raises(collector.InputError, match="ingested after arrival deadline"):
        collector.collect(registration(), observed)


def test_result_revision_requires_its_history_chain() -> None:
    observed = observations()
    observed["revision"] = 2
    with pytest.raises(collector.InputError, match="revision history"):
        collector.collect(registration(), observed)


def test_cli_keeps_inputs_read_only_and_labels_synthetic_output(tmp_path) -> None:
    registration_path = tmp_path / "registration.json"
    observations_path = tmp_path / "observations.json"
    output_path = tmp_path / "result.json"
    registration_path.write_text(json.dumps(registration()), encoding="utf-8")
    observations_path.write_text(json.dumps(observations()), encoding="utf-8")
    before = (registration_path.read_bytes(), observations_path.read_bytes())
    assert collector.main([
        "--registration", str(registration_path), "--observations", str(observations_path),
        "--output", str(output_path),
    ]) == 5
    assert before == (registration_path.read_bytes(), observations_path.read_bytes())
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["status"] == "MEETS_TARGET"
    assert result["releaseAcceptanceStatus"] == "NOT_JUDGED"
    assert result["operationalAcceptanceEligible"] is False


def test_cli_operational_result_never_claims_operational_acceptance(tmp_path) -> None:
    registered, observed = operational_inputs()
    paths = {name: tmp_path / f"{name}.json" for name in ("registration", "observations", "output")}
    paths["registration"].write_text(json.dumps(registered), encoding="utf-8")
    paths["observations"].write_text(json.dumps(observed), encoding="utf-8")
    assert collector.main([
        "--registration", str(paths["registration"]), "--observations", str(paths["observations"]),
        "--output", str(paths["output"]),
    ]) == 4
    result = json.loads(paths["output"].read_text(encoding="utf-8"))
    assert result["status"] == "OPERATIONAL_OBSERVED_UNVERIFIED"
    assert result["operationalAcceptanceEligible"] is False
    assert result["sourceVerification"]["status"] == "UNVERIFIED"


def cancellation_population(unconfirmed: int) -> dict:
    registered = registration()
    observed = observations()
    targets = []
    records = []
    for index in range(20):
        target = {"requestId": f"cancel-{index}", "tenantId": "tenant-a", "route": "/v1/runs/cancel",
                  "acceptedAt": at(10 + index)}
        targets.append(target)
        records.append(bind({
            "requestId": target["requestId"], "status": "completed",
            "actualStopAt": at(11 + index), "resourcesReleasedAt": at(12 + index),
            "clockSources": ["node-clock", "db-clock"], "clockMaxErrorSeconds": "0",
            "clockObservedAt": at(12 + index),
        }, target, registered))
    registered["targets"]["cancellations"] = targets
    observed["ledgers"]["cancellation"]["records"] = records[:len(records) - unconfirmed]
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    return collector.collect(registered, observed)["metrics"]["cancellation"]


def test_p95_nearest_rank_counts_one_unconfirmed_of_twenty_as_over_target_but_meets() -> None:
    metric = cancellation_population(1)
    assert metric["status"] == "MEETS_TARGET"
    assert metric["sampleCount"] == 20 and metric["nearestRank"] == 19
    assert metric["p95Seconds"] == "2"
    assert metric["maxObservedSeconds"] == "2"
    assert metric["maxIncludingUnconfirmed"] == "INFINITY"
    assert metric["overTenSecondOrUnconfirmedCount"] == 1
    assert metric["unconfirmedCount"] == 1


def test_p95_nearest_rank_two_unconfirmed_of_twenty_reach_the_p95_rank() -> None:
    metric = cancellation_population(2)
    assert metric["status"] == "BELOW_TARGET"
    assert metric["sampleCount"] == 20 and metric["nearestRank"] == 19
    assert metric["p95Seconds"] == "INFINITY"
    assert metric["overTenSecondOrUnconfirmedCount"] == 2
    assert metric["unconfirmedCount"] == 2


def trace_run_population(incomplete_runs: int) -> dict:
    registered = registration()
    observed = observations()
    targets = []
    records = []
    for index in range(100):
        target = {"traceId": f"{index + 1:032x}", "tenantId": "tenant-a", "route": "/v1/runs",
                  "startedAt": at(50), "requiredSegments": ["accepted", "released"]}
        targets.append(target)
        if index < 100 - incomplete_runs:
            for segment_index, segment in enumerate(target["requiredSegments"]):
                records.append(bind({
                    "traceId": target["traceId"], "spanId": f"span-{index}-{segment_index}",
                    "segment": segment, "status": "complete",
                    "startedAt": at(50 + segment_index), "endedAt": at(51 + segment_index),
                }, target, registered))
    registered["targets"]["traces"] = targets
    observed["ledgers"]["trace"]["records"] = records
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    return collector.collect(registered, observed)["metrics"]["trace"]


def test_trace_completeness_is_complete_runs_at_99_of_100() -> None:
    metric = trace_run_population(1)
    assert metric["status"] == "MEETS_TARGET"
    assert metric["counts"]["denominator"] == 100
    assert metric["counts"]["completed"] == 99
    assert metric["counts"]["missing"] == 1
    assert metric["requiredSegmentCount"] == 200
    assert metric["completeRunRate"] == 0.99


def test_trace_completeness_98_of_100_is_below_target() -> None:
    metric = trace_run_population(2)
    assert metric["status"] == "BELOW_TARGET"
    assert metric["counts"]["completed"] == 98
    assert metric["completeRunRate"] == 0.98


def test_one_load_device_and_four_exclusions_cannot_claim_five_node_load() -> None:
    registered = registration()
    observed = observations()
    excluded = ["pc2", "pc3", "pc4", "pc5"]
    registered["loadDeviceIds"] = observed["loadDeviceIds"] = ["pc1"]
    registered["excludedDeviceIds"] = observed["excludedDeviceIds"] = excluded
    registered["excludedDeviceReasons"] = observed["excludedDeviceReasons"] = {
        device_id: "attempted exclusion" for device_id in excluded
    }
    for name in ("occurrence", "cancellation", "evidence", "trace"):
        for row in observed["ledgers"][name]["records"]:
            row["deviceId"] = "pc1"
    result = collector.collect(registered, observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False
    assert result["measurement"]["loadTest"]["loadDeviceSampleCounts"] == {"pc1": 7}


def test_excluded_device_ids_must_match_registered_ids_exactly() -> None:
    registered = registration()
    registered["excludedDeviceIds"] = ["PC5"]
    registered["excludedDeviceReasons"] = {"PC5": "control-plane-colocated"}
    with pytest.raises(collector.InputError, match="exactly equal"):
        collector.collect(registered, observations())


def test_every_excluded_device_requires_a_reason() -> None:
    registered = registration()
    registered["excludedDeviceReasons"] = {}
    with pytest.raises(collector.InputError, match="requires exactly one registered reason"):
        collector.collect(registered, observations())


def test_only_control_plane_colocation_can_exempt_the_fifth_device() -> None:
    registered = registration()
    observed = observations()
    registered["excludedDeviceReasons"] = observed["excludedDeviceReasons"] = {"pc5": "observer-only"}
    result = collector.collect(registered, observed)
    assert result["status"] == "UNMEASURED"
    assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False


def split_window(kind: str) -> dict:
    registered = registration()
    observed = observations()
    other = "cancellation" if kind == "evidence" else "evidence"
    target_key = {"cancellation": "cancellations", "evidence": "evidenceEvents"}[other]
    registered["judgedMetrics"] = observed["judgedMetrics"] = [kind, "trace"]
    registered["targets"][target_key] = []
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    del observed["ledgers"][other]
    primary = observed["ledgers"][kind]["records"]
    for row, device_id in zip(primary, ("pc1", "pc2")):
        row["deviceId"] = device_id
    for row, device_id in zip(observed["ledgers"]["trace"]["records"], ("pc3", "pc4", "pc1")):
        row["deviceId"] = device_id
    return collector.collect(registered, observed)


def test_split_windows_do_not_require_unjudged_targets_or_ledgers() -> None:
    for kind in ("evidence", "cancellation"):
        result = split_window(kind)
        other = "cancellation" if kind == "evidence" else "evidence"
        assert result["status"] == "MEETS_TARGET"
        assert result["releaseAcceptanceStatus"] == "NOT_JUDGED"
        assert result["metrics"][other]["status"] == "NOT_JUDGED"
        assert result["metrics"][other]["meetsTarget"] is None
        assert not any(other in item for item in result["missingInputs"])


def test_judged_metrics_cannot_change_after_observation() -> None:
    observed = observations()
    observed["judgedMetrics"] = ["evidence", "trace"]
    with pytest.raises(collector.InputError, match="observations scope differs: judgedMetrics"):
        collector.collect(registration(), observed)


def later_cancellation(cancellation: dict) -> dict:
    cancellation["scope"]["window"] = {
        "start": at(1200), "end": at(1800), "ownership": "start-inclusive,end-exclusive",
    }
    cancellation["scope"]["arrivalDeadline"] = at(1860)
    return cancellation


def combined_windows() -> dict:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    return collector.combine_window_results([evidence, cancellation])


def test_two_complete_windows_are_required_for_release_acceptance() -> None:
    result = combined_windows()
    assert result["status"] == "MEETS_TARGET"
    assert result["releaseAcceptanceStatus"] == "MEETS_TARGET"
    assert result["judgedMetrics"] == list(collector.METRIC_NAMES)
    assert result["operationalAcceptanceEligible"] is False


def test_window_combination_preserves_below_target() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    cancellation["status"] = cancellation["metrics"]["cancellation"]["status"] = "BELOW_TARGET"
    result = collector.combine_window_results([evidence, cancellation])
    assert result["status"] == "BELOW_TARGET"


def test_overlapping_or_duplicate_judged_windows_are_rejected() -> None:
    evidence = split_window("evidence")
    cancellation = split_window("cancellation")
    with pytest.raises(collector.InputError, match="before the earlier arrival deadline"):
        collector.combine_window_results([evidence, cancellation])
    later_cancellation(cancellation)
    cancellation["scope"]["judgedMetrics"] = ["evidence", "trace"]
    with pytest.raises(collector.InputError, match="different windows"):
        collector.combine_window_results([evidence, cancellation])


def test_unreserved_cancellations_do_not_hide_executing_p95() -> None:
    observed = observations()
    executing, unreserved = observed["ledgers"]["cancellation"]["records"]
    executing.update(cancelStage="executing", actualStopAt=at(30), resourcesReleasedAt=at(31),
                     clockObservedAt=at(31))
    unreserved.update(cancelStage="unreserved", actualStopAt=at(20), resourcesReleasedAt=at(20),
                      clockObservedAt=at(20))
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["cancelStageCounts"] == {"executing": 1, "reserved": 0, "unreserved": 1, "unknown": 0}
    assert metric["p95Seconds"] == "21"
    assert metric["executingP95Seconds"] == "21"
    assert metric["executingSampleCount"] == 1


def test_successful_execution_evidence_rate_is_reference_only() -> None:
    observed = observations()
    successful, cancelled = observed["ledgers"]["evidence"]["records"]
    successful["runState"] = "succeeded"
    cancelled["runState"] = "cancelled"
    cancelled["status"] = "failed"
    del cancelled["evidenceId"]
    del cancelled["storedAt"]
    metric = collector.collect(registration(), observed)["metrics"]["evidence"]
    assert metric["recordedRate"] == 0.5
    assert metric["status"] == "BELOW_TARGET"
    assert metric["successfulExecutionReference"] == {
        "recordedRate": 1, "recordedRatio": {"numerator": 1, "denominator": 1},
        "basis": "KNOWN_RUN_STATE_ONLY", "usedForVerdict": False,
    }


def test_single_mixed_window_never_carries_release_acceptance() -> None:
    result = evaluate()
    assert result["status"] == "MEETS_TARGET"
    assert result["releaseAcceptanceStatus"] == "NOT_JUDGED"


def test_combination_rejects_mixed_window_plus_trace_only_window() -> None:
    mixed = evaluate()
    trace_only = split_window("evidence")
    trace_only["scope"]["judgedMetrics"] = ["trace"]
    with pytest.raises(collector.InputError, match="each window must judge exactly"):
        collector.combine_window_results([mixed, trace_only])


def test_combination_requires_preregistration_and_arrival_deadline_separation() -> None:
    evidence = split_window("evidence")
    late = later_cancellation(split_window("cancellation"))
    late["scope"]["registeredAt"] = at(700)
    with pytest.raises(collector.InputError, match="both windows must be registered"):
        collector.combine_window_results([evidence, late])

    early = later_cancellation(split_window("cancellation"))
    early["scope"]["window"] = {
        "start": at(600), "end": at(1200), "ownership": "start-inclusive,end-exclusive",
    }
    early["scope"]["arrivalDeadline"] = at(1260)
    with pytest.raises(collector.InputError, match="before the earlier arrival deadline"):
        collector.combine_window_results([evidence, early])


def test_non_string_cancel_stage_is_an_input_error() -> None:
    observed = observations()
    observed["ledgers"]["cancellation"]["records"][0]["cancelStage"] = []
    with pytest.raises(collector.InputError, match="invalid cancellation stage"):
        collector.collect(registration(), observed)


def test_unjudged_run_state_counts_separate_out_of_scope_rows() -> None:
    registered = registration()
    observed = observations()
    registered["judgedMetrics"] = observed["judgedMetrics"] = ["cancellation", "trace"]
    records = observed["ledgers"]["evidence"]["records"]
    records[0]["runState"] = "succeeded"
    records[1]["runState"] = "cancelled"
    excluded = deepcopy(records[0])
    excluded["deviceId"] = "pc5"
    other_tenant = deepcopy(records[0])
    other_tenant["tenantId"] = "tenant-b"
    records.extend([excluded, other_tenant])
    metric = collector.collect(registered, observed)["metrics"]["evidence"]
    assert metric["recordCount"] == 2
    assert metric["outOfScopeRecordCount"] == 2
    assert metric["runStateCounts"] == {"succeeded": 1, "cancelled": 1}


def test_combination_rejects_status_edited_independently_of_metrics() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence["status"] = "BELOW_TARGET"
    with pytest.raises(collector.InputError, match="inconsistent with its metrics"):
        collector.combine_window_results([evidence, cancellation])


def test_combine_cli_returns_zero_only_for_complete_acceptance(tmp_path) -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence_path = tmp_path / "evidence-result.json"
    cancellation_path = tmp_path / "cancellation-result.json"
    output_path = tmp_path / "combined.json"
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    cancellation_path.write_text(json.dumps(cancellation), encoding="utf-8")
    assert collector.main(["--combine-windows", str(evidence_path), str(cancellation_path),
                           "--output", str(output_path)]) == 0
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["releaseAcceptanceStatus"] == "MEETS_TARGET"


def test_combination_preserves_unmeasured_missing_inputs() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence["status"] = "UNMEASURED"
    evidence["missingInputs"] = ["actual occurrence independent read-only ledger"]
    result = collector.combine_window_results([evidence, cancellation])
    assert result["status"] == "UNMEASURED"


def test_cancellation_window_may_finish_before_evidence_window() -> None:
    evidence = split_window("evidence")
    cancellation = split_window("cancellation")
    evidence["scope"]["window"] = {
        "start": at(1200), "end": at(1800), "ownership": "start-inclusive,end-exclusive",
    }
    evidence["scope"]["arrivalDeadline"] = at(1860)
    result = collector.combine_window_results([evidence, cancellation])
    assert result["status"] == "MEETS_TARGET"


@pytest.mark.parametrize("trace_id,completed,missing", [
    ("0" * 32, 0, 1), ("short", 0, 1), ("1" * 32, 1, 0),
])
def test_trace_id_must_be_nonzero_lowercase_hex(trace_id, completed, missing) -> None:
    registered = registration()
    observed = observations()
    registered["targets"]["traces"][0]["traceId"] = trace_id
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    for record in observed["ledgers"]["trace"]["records"]:
        record["traceId"] = trace_id
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["counts"]["denominator"] == 1
    assert metric["counts"]["completed"] == completed
    assert metric["counts"]["missing"] == missing
    assert metric["meetsTarget"] is (completed == 1)


def test_decision_evidence_is_stored_but_not_an_execution_outcome() -> None:
    observed = observations()
    decision, execution = observed["ledgers"]["evidence"]["records"]
    decision.update(evidenceDecision="before-execution.start-authority-lost", runState="failed")
    execution.update(evidenceDecision=None, runState="succeeded")
    metric = collector.collect(registration(), observed)["metrics"]["evidence"]
    assert metric["recordedRate"] == 1
    assert metric["decisionEvidenceCount"] == 1
    assert metric["beforeExecutionDecisionCount"] == 1
    assert metric["executionOutcomeCounts"] == {
        "succeeded": 1, "failed": 0, "cancelled": 0, "otherOrUnknown": 0,
    }
    assert metric["successfulExecutionReference"]["recordedRatio"] == {"numerator": 1, "denominator": 1}


def test_0072_absence_is_explicit_and_invalid_decision_is_rejected() -> None:
    metric = evaluate()["metrics"]["evidence"]
    assert metric["decisionEvidenceCount"] == 0
    assert metric["evidenceDecisionSemantics"] == {
        "field": "evidenceDecision", "absentMeans": "0072_EXECUTION_RESULT_EVIDENCE",
        "decisionEvidenceExcludedFromExecutionOutcomes": True,
    }
    observed = observations()
    observed["ledgers"]["evidence"]["records"][0]["evidenceDecision"] = []
    with pytest.raises(collector.InputError, match="evidenceDecision"):
        collector.collect(registration(), observed)


@pytest.mark.parametrize("invalid", ["0" * 32, "short"])
def test_invalid_trace_ids_remain_individual_missing_samples(invalid) -> None:
    registered = registration()
    second = deepcopy(registered["targets"]["traces"][0])
    registered["targets"]["traces"][0]["traceId"] = invalid
    second["traceId"] = invalid
    registered["targets"]["traces"].append(second)
    registered["priorWindows"]["traceIds"] = [invalid]
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    observed["ledgers"]["trace"]["records"] = []
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["counts"]["denominator"] == 2
    assert metric["counts"]["missing"] == 2
    assert metric["counts"]["completed"] == 0


def test_valid_trace_id_duplicates_are_still_rejected() -> None:
    registered = registration()
    registered["targets"]["traces"].append(deepcopy(registered["targets"]["traces"][0]))
    with pytest.raises(collector.InputError, match="duplicate preregistered traceId"):
        collector.collect(registered, observations())


@pytest.mark.parametrize("record,message", [
    ({"traceId": "not-a-trace", "spanId": None, "segment": "accepted"}, "spanId"),
    ({"traceId": "0" * 32, "spanId": "span", "segment": 1}, "segment"),
])
def test_invalid_trace_rows_still_require_span_and_segment_shapes(record, message) -> None:
    observed = observations()
    observed["ledgers"]["trace"]["records"].append(record)
    with pytest.raises(collector.InputError, match=message):
        collector.collect(registration(), observed)


def test_unregistered_invalid_trace_rows_are_counted_not_hidden() -> None:
    observed = observations()
    observed["ledgers"]["trace"]["records"].append(
        {"traceId": "not-a-trace", "spanId": "orphan", "segment": "accepted"}
    )
    result = collector.collect(registration(), observed)
    metric = result["metrics"]["trace"]
    assert metric["unregisteredInvalidTraceRowCount"] == 1
    assert metric["counts"]["completed"] == 1
    assert result["observationAnomalies"] == {
        "unregisteredInvalidTraceRows": 1, "statusImpact": "NONE_REPORT_ONLY",
        "meaning": "Well-formed ledger rows with invalid, unregistered trace IDs were excluded from trace evidence but remain visible.",
    }


def test_registered_invalid_trace_row_is_not_an_unregistered_row() -> None:
    registered = registration()
    invalid = "0" * 32
    registered["targets"]["traces"][0]["traceId"] = invalid
    observed = observations()
    observed["ledgers"]["occurrence"]["records"] = occurrence_rows(registered)
    observed["ledgers"]["trace"]["records"] = [
        {"traceId": invalid, "spanId": "span", "segment": "accepted"}
    ]
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["counts"]["missing"] == 1
    assert metric["unregisteredInvalidTraceRowCount"] == 0


def test_github_summary_exposes_orphan_rows_without_changing_verdict(tmp_path, monkeypatch) -> None:
    registered = registration()
    observed = observations()
    observed["ledgers"]["trace"]["records"].append(
        {"traceId": "not-a-trace", "spanId": "orphan", "segment": "accepted"}
    )
    registration_path = tmp_path / "registration.json"
    observations_path = tmp_path / "observations.json"
    output_path = tmp_path / "result.json"
    summary_path = tmp_path / "summary.md"
    registration_path.write_text(json.dumps(registered), encoding="utf-8")
    observations_path.write_text(json.dumps(observed), encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    assert collector.main(["--registration", str(registration_path), "--observations", str(observations_path),
                           "--output", str(output_path)]) == 5
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["status"] == "MEETS_TARGET"
    assert result["sampleCounts"]["traces"] == 1
    assert "1 unregistered invalid trace ledger row" in summary_path.read_text(encoding="utf-8")
    assert "denominator are unchanged" in summary_path.read_text(encoding="utf-8")


def test_github_summary_failure_does_not_change_result_or_exit_code(tmp_path, monkeypatch, capsys) -> None:
    observed = observations()
    observed["ledgers"]["trace"]["records"].append(
        {"traceId": "not-a-trace", "spanId": "orphan", "segment": "accepted"}
    )
    registration_path = tmp_path / "registration.json"
    observations_path = tmp_path / "observations.json"
    output_path = tmp_path / "result.json"
    summary_path = tmp_path / "summary-directory"
    summary_path.mkdir()
    registration_path.write_text(json.dumps(registration()), encoding="utf-8")
    observations_path.write_text(json.dumps(observed), encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    assert collector.main(["--registration", str(registration_path), "--observations", str(observations_path),
                           "--output", str(output_path)]) == 5
    assert json.loads(output_path.read_text(encoding="utf-8"))["status"] == "MEETS_TARGET"
    assert "could not write GitHub step summary" in capsys.readouterr().err


def test_combination_uses_metric_anomaly_counts_for_older_window_results() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence["metrics"]["trace"]["unregisteredInvalidTraceRowCount"] = 2
    del evidence["observationAnomalies"]
    cancellation["metrics"]["trace"]["unregisteredInvalidTraceRowCount"] = 3
    cancellation["observationAnomalies"]["unregisteredInvalidTraceRows"] = 3
    result = collector.combine_window_results([evidence, cancellation])
    assert result["observationAnomalies"]["unregisteredInvalidTraceRows"] == 5


def test_combination_rejects_missing_trace_anomaly_count() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    del evidence["metrics"]["trace"]["unregisteredInvalidTraceRowCount"]
    with pytest.raises(collector.InputError, match="trace anomaly count must be a nonnegative integer"):
        collector.combine_window_results([evidence, cancellation])


@pytest.mark.parametrize("value", [None, True, -1, "1"])
def test_combination_rejects_invalid_trace_anomaly_count(value) -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence["metrics"]["trace"]["unregisteredInvalidTraceRowCount"] = value
    with pytest.raises(collector.InputError, match="trace anomaly count must be a nonnegative integer"):
        collector.combine_window_results([evidence, cancellation])


def test_combination_rejects_mismatched_trace_anomaly_counts() -> None:
    evidence = split_window("evidence")
    cancellation = later_cancellation(split_window("cancellation"))
    evidence["observationAnomalies"]["unregisteredInvalidTraceRows"] = 1
    with pytest.raises(collector.InputError, match="trace anomaly counts differ"):
        collector.combine_window_results([evidence, cancellation])
