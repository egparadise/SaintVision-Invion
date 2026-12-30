from __future__ import annotations

import pytest

from tools import long_run_load as load


def renewal(command: str, sequence: int, running: float, start: float, accepted: float | None) -> dict:
    return {
        "commandId": command, "sequence": sequence, "runningAt": running,
        "startedAt": start, "acceptedAt": accepted,
        "result": "accepted" if accepted is not None else "unavailable",
    }


def cancellation(index: int, stop: float | None, release: float | None) -> dict:
    return {
        "commandId": f"command-{index}", "acceptedAt": 100.0,
        "stoppedAt": stop, "leaseReleasedAt": release,
    }


def test_nearest_rank_does_not_interpolate_or_drop_slowest_sample() -> None:
    assert load.nearest_rank([4.0, 1.0, 3.0, 2.0], 0.95) == 4.0
    assert load.nearest_rank([1.0, 2.0], 0.5) == 1.0
    assert load.nearest_rank([], 0.95) is None


def test_thirteen_concurrent_renewals_report_round_trip_and_slowest_interval() -> None:
    samples = [
        renewal(f"command-{index}", sequence, 0.0, sequence * 10.0, sequence * 10.0 + index / 100)
        for index in range(13) for sequence in (1, 2)
    ]
    result = load.renewal_summary(samples)
    assert result["status"] == "MEASURED"
    assert result["commandCount"] == 13 and result["sampleCount"] == 26
    assert result["acceptedCount"] == 26 and result["failureCount"] == 0
    assert result["maxRoundTripSeconds"] == pytest.approx(0.12)
    assert result["maxRenewalIntervalSeconds"] == pytest.approx(10.12)


def test_failed_renewal_remains_visible_and_prevents_measured_status() -> None:
    samples = [renewal(f"command-{index}", 1, 0.0, 1.0, 1.1) for index in range(13)]
    samples[4] = renewal("command-4", 1, 0.0, 1.0, None)
    result = load.renewal_summary(samples)
    assert result["status"] == "UNMEASURED"
    assert result["failureCount"] == 1 and result["acceptedCount"] == 12
    assert result["sampleCount"] == 13


def test_duplicate_renewal_sequence_cannot_be_silently_counted_twice() -> None:
    sample = renewal("command", 1, 0.0, 1.0, 1.1)
    with pytest.raises(load.MeasurementError, match="duplicate renewal"):
        load.renewal_summary([sample, dict(sample)])


def test_fifty_cancellations_require_every_stop_and_lease_release_within_ten_seconds() -> None:
    samples = [cancellation(index, 109.4, 109.5) for index in range(50)]
    result = load.cancellation_summary(samples)
    assert result["status"] == "MEETS_TARGET"
    assert result["allWithinLimit"] is True and result["complete"] is True
    assert result["maxStopSeconds"] == pytest.approx(9.4)
    assert result["p95StopSeconds"] == pytest.approx(9.4)
    assert result["maxLeaseReleaseSeconds"] == pytest.approx(9.5)


def test_one_slow_cancellation_fails_even_when_p95_is_under_target() -> None:
    samples = [cancellation(index, 101.0, 101.1) for index in range(50)]
    samples[-1] = cancellation(49, 111.0, 111.1)
    result = load.cancellation_summary(samples)
    assert result["p95StopSeconds"] == pytest.approx(1.0)
    assert result["maxStopSeconds"] == pytest.approx(11.0)
    assert result["status"] == "BELOW_TARGET" and result["allWithinLimit"] is False


def test_missing_stop_is_failure_and_percentiles_are_not_computed_from_survivors() -> None:
    samples = [cancellation(index, 101.0, 101.1) for index in range(50)]
    samples[0] = cancellation(0, None, None)
    result = load.cancellation_summary(samples)
    assert result["sampleCount"] == 50 and result["missingStopCount"] == 1
    assert result["missingLeaseReleaseCount"] == 1
    assert result["p95StopSeconds"] is None and result["p95LeaseReleaseSeconds"] is None
    assert result["status"] == "BELOW_TARGET" and result["complete"] is False


def test_lease_release_cannot_precede_physical_stop() -> None:
    samples = [cancellation(index, 105.0, 104.0) for index in range(50)]
    with pytest.raises(load.MeasurementError, match="precedes physical stop"):
        load.cancellation_summary(samples)


def execution(run: str = "run-1", command: str = "command-1", instance: str = "instance-1") -> dict:
    return {
        "runId": run, "commandId": command, "claimId": "claim-1", "instanceId": instance,
        "state": "running", "startedAt": "2026-01-01T00:00:00Z", "attemptCount": 1,
        "connectionState": "connected", "createdNewExecution": False,
    }


def test_reconnect_requires_same_execution_and_one_attempt() -> None:
    before = execution()
    assert load.reconnect_matches(before, execution()) is True
    assert load.reconnect_matches(before, execution(instance="new-instance")) is False
    assert load.reconnect_matches(before, execution(command="new-command")) is False
    assert load.reconnect_matches(before, execution() | {"createdNewExecution": True}) is True
    assert load.reconnect_matches(before, execution() | {"connectionState": "lost"}) is True
    assert load.reconnect_matches(before, execution() | {"attemptCount": 2}) is False
    assert load.reconnect_matches(before, execution() | {"startedAt": "2026-01-01T00:00:01Z"}) is False


def test_missing_renewal_rows_are_counted_and_make_result_unmeasured() -> None:
    samples = [
        renewal(f"command-{index}", sequence, 0.0, sequence * 10.0, sequence * 10.0 + 0.1)
        for index in range(13) for sequence in (1, 2, 3)
    ]
    samples = [sample for sample in samples if (sample["commandId"], sample["sequence"]) not in {
        ("command-1", 2), ("command-4", 3),
    }]
    result = load.renewal_summary(samples, expected_rounds=3)
    assert result["status"] == "UNMEASURED"
    assert result["sampleCount"] == 37 and result["missingSampleCount"] == 2
    assert result["roundSampleCounts"] == {"1": 13, "2": 12, "3": 12}


def test_renewal_sequence_gap_is_not_treated_as_complete_rounds() -> None:
    samples = [
        renewal(f"command-{index}", sequence, 0.0, sequence * 10.0, sequence * 10.0 + 0.1)
        for index in range(13) for sequence in (1, 3)
    ]
    result = load.renewal_summary(samples)
    assert result["status"] == "UNMEASURED"
    assert result["missingSampleCount"] == 13
    assert result["roundSampleCounts"]["2"] == 0


def test_measurement_rounds_accept_server_sequences_that_started_before_the_wave() -> None:
    samples = []
    for index in range(13):
        first_sequence = index + 4
        for round_number in (1, 2, 3):
            sample = renewal(f"command-{index}", first_sequence + round_number - 1,
                             0.0, round_number * 10.0, round_number * 10.0 + 0.1)
            sample["round"] = round_number
            samples.append(sample)
    result = load.renewal_summary(samples, expected_rounds=3)
    assert result["status"] == "MEASURED"
    assert result["missingSampleCount"] == 0 and result["serverSequencesConsecutive"] is True


def test_server_sequence_gap_is_rejected_even_when_every_measurement_round_is_full() -> None:
    samples = []
    for index in range(13):
        for round_number, sequence in enumerate((1, 3, 4), start=1):
            sample = renewal(f"command-{index}", sequence, 0.0,
                             round_number * 10.0, round_number * 10.0 + 0.1)
            sample["round"] = round_number
            samples.append(sample)
    result = load.renewal_summary(samples, expected_rounds=3)
    assert result["status"] == "UNMEASURED"
    assert result["missingSampleCount"] == 0 and result["serverSequencesConsecutive"] is False
