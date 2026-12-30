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
        "routes": ["/v1/runs/cancel", "/v1/evidence", "/v1/runs"],
        "tenantIds": ["tenant-a"],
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
                {"traceId": "trace-1", "tenantId": "tenant-a", "route": "/v1/runs",
                 "startedAt": at(50), "requiredSegments": ["accepted", "stopped", "released"]},
            ],
        },
    }


def ledger(name: str, records: list[dict]) -> dict:
    return {"ledgerId": f"synthetic-{name}", "independent": True, "access": "read-only",
            "records": records}


def observations() -> dict:
    return {
        "schemaVersion": collector.OBSERVATIONS_SCHEMA,
        "registrationId": "synthetic-registration",
        "ledgers": {
            "cancellation": ledger("cancellation", [
                {"requestId": "cancel-1", "status": "completed", "actualStopAt": at(11),
                 "resourcesReleasedAt": at(12)},
                {"requestId": "cancel-2", "status": "completed", "actualStopAt": at(22),
                 "resourcesReleasedAt": at(23)},
            ]),
            "evidence": ledger("evidence", [
                {"eventId": "event-1", "status": "stored", "evidenceId": "evidence-1", "storedAt": at(31)},
                {"eventId": "event-2", "status": "stored", "evidenceId": "evidence-2", "storedAt": at(41)},
            ]),
            "trace": ledger("trace", [
                {"traceId": "trace-1", "segment": "accepted", "status": "complete",
                 "startedAt": at(50), "endedAt": at(51)},
                {"traceId": "trace-1", "segment": "stopped", "status": "complete",
                 "startedAt": at(52), "endedAt": at(53)},
                {"traceId": "trace-1", "segment": "released", "status": "complete",
                 "startedAt": at(54), "endedAt": at(55)},
            ]),
        },
    }


def evaluate() -> dict:
    return collector.collect(registration(), observations())


def test_complete_synthetic_measurement_cannot_be_an_operational_pass() -> None:
    result = evaluate()
    assert result["status"] == "SYNTHETIC_PASS"
    assert result["dataClass"] == "synthetic"
    assert result["operationalAcceptanceEligible"] is False
    assert result["sampleCounts"] == {
        "cancellationRequests": 2, "evidenceEvents": 2, "traces": 1, "requiredTraceSegments": 3,
    }
    assert result["metrics"]["cancellation"]["maxObservedSeconds"] == 3
    assert result["metrics"]["evidence"]["recordedRate"] == 1
    assert result["metrics"]["trace"]["completeSegmentRate"] == 1
    assert "p95" not in json.dumps(result).lower()
    assert "p99" not in json.dumps(result).lower()


def test_operational_result_requires_prior_approval() -> None:
    registered = registration()
    registered["dataClass"] = "operational"
    with pytest.raises(collector.InputError, match="operationalApproval"):
        collector.collect(registered, observations())
    registered["operationalApproval"] = {
        "approvalId": "approval-fixture", "approvedAt": "2025-12-31T23:59:00Z",
    }
    result = collector.collect(registered, observations())
    assert result["status"] == "PASS"
    assert result["operationalAcceptanceEligible"] is True


def test_successful_only_denominator_is_rejected() -> None:
    registered = registration()
    registered["denominatorSelection"] = "successful-only"
    with pytest.raises(collector.InputError, match="every eligible target"):
        collector.collect(registered, observations())


@pytest.mark.parametrize("missing", ["actualStopAt", "resourcesReleasedAt"])
def test_cancel_status_is_not_completion_without_stop_and_resource_release(missing: str) -> None:
    observed = observations()
    del observed["ledgers"]["cancellation"]["records"][0][missing]
    result = collector.collect(registration(), observed)
    metric = result["metrics"]["cancellation"]
    assert metric["counts"]["missing"] == 1
    assert metric["withinTarget"] == 1
    assert result["status"] == "SYNTHETIC_FAIL"


def test_cancel_timeout_uses_acceptance_to_actual_release_without_a_new_percentile() -> None:
    observed = observations()
    observed["ledgers"]["cancellation"]["records"][0]["resourcesReleasedAt"] = at(21)
    metric = collector.collect(registration(), observed)["metrics"]["cancellation"]
    assert metric["counts"] == {
        "denominator": 2, "completed": 2, "missing": 0, "failures": 0, "duplicates": 0,
        "timeouts": 1, "emptySegments": 0, "clockSkew": 0,
    }
    assert metric["withinTarget"] == 1
    assert metric["maxObservedSeconds"] == 11
    assert metric["meetsTarget"] is False


def test_failed_and_unobserved_cancellations_remain_in_the_denominator() -> None:
    observed = observations()
    records = observed["ledgers"]["cancellation"]["records"]
    records[1]["status"] = "failed"
    del records[1]["actualStopAt"]
    del records[1]["resourcesReleasedAt"]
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
    assert result["status"] == "SYNTHETIC_UNMEASURED"
    assert result["metrics"]["evidence"]["status"] == "UNMEASURED"
    assert "evidence independent read-only ledger" in result["missingInputs"]


def test_non_independent_ledger_cannot_measure_a_rate() -> None:
    observed = observations()
    observed["ledgers"]["trace"]["independent"] = False
    result = collector.collect(registration(), observed)
    assert result["status"] == "SYNTHETIC_UNMEASURED"
    assert result["metrics"]["trace"]["completeSegmentRate"] is None


def test_no_preregistered_targets_is_unmeasured() -> None:
    registered = registration()
    registered["targets"] = {"cancellations": [], "evidenceEvents": [], "traces": []}
    observed = observations()
    for name in observed["ledgers"].values():
        name["records"] = []
    result = collector.collect(registered, observed)
    assert result["status"] == "SYNTHETIC_UNMEASURED"
    assert all(metric["status"] == "UNMEASURED" for metric in result["metrics"].values())
    assert len(result["missingInputs"]) == 3


def test_evidence_anomalies_have_separate_counts() -> None:
    registered = registration()
    events = registered["targets"]["evidenceEvents"]
    for index in range(3, 7):
        events.append({"eventId": f"event-{index}", "tenantId": "tenant-a", "route": "/v1/evidence",
                       "occurredAt": at(30 + index)})
    observed = observations()
    records = observed["ledgers"]["evidence"]["records"]
    del records[1]
    records.extend([
        {"eventId": "event-3", "status": "failed"},
        {"eventId": "event-4", "status": "timeout"},
        {"eventId": "event-5", "status": "stored", "evidenceId": "evidence-5", "storedAt": at(36)},
        {"eventId": "event-5", "status": "stored", "evidenceId": "evidence-5", "storedAt": at(36)},
        {"eventId": "event-6", "status": "stored", "evidenceId": "evidence-6", "storedAt": at(0)},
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
    observed["ledgers"]["trace"]["records"] = [
        {"traceId": "trace-1", "segment": "good", "status": "complete",
         "startedAt": at(50), "endedAt": at(51)},
        {"traceId": "trace-1", "segment": "failed", "status": "failed"},
        {"traceId": "trace-1", "segment": "timeout", "status": "timeout"},
        {"traceId": "trace-1", "segment": "duplicate", "status": "complete",
         "startedAt": at(51), "endedAt": at(52)},
        {"traceId": "trace-1", "segment": "duplicate", "status": "complete",
         "startedAt": at(51), "endedAt": at(52)},
        {"traceId": "trace-1", "segment": "clock", "status": "complete",
         "startedAt": at(52), "endedAt": at(51)},
    ]
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["counts"] == {
        "denominator": 7, "completed": 1, "missing": 1, "failures": 1, "duplicates": 1,
        "timeouts": 1, "emptySegments": 1, "clockSkew": 1,
    }
    assert metric["completeSegmentRate"] == 1 / 7
    assert metric["meetsTarget"] is False


def test_only_empty_trace_requirements_are_unmeasured() -> None:
    registered = registration()
    registered["targets"]["traces"][0]["requiredSegments"] = []
    observed = observations()
    observed["ledgers"]["trace"]["records"] = []
    metric = collector.collect(registered, observed)["metrics"]["trace"]
    assert metric["status"] == "UNMEASURED"
    assert metric["counts"]["denominator"] == 0
    assert metric["counts"]["emptySegments"] == 1


def test_unregistered_successful_observation_is_rejected() -> None:
    observed = observations()
    observed["ledgers"]["evidence"]["records"].append({
        "eventId": "unregistered-success", "status": "stored", "evidenceId": "extra", "storedAt": at(42),
    })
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
    ]) == 0
    assert before == (registration_path.read_bytes(), observations_path.read_bytes())
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["status"] == "SYNTHETIC_PASS"
    assert result["operationalAcceptanceEligible"] is False
