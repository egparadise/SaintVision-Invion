"""Lossless measurements for renewable long-running execution load tests."""

from __future__ import annotations

import math
from typing import Any


class MeasurementError(ValueError):
    pass


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise MeasurementError(message)


def _identifier(value: Any, name: str) -> str:
    _require(isinstance(value, str) and value.strip(), f"{name} is required")
    return value


def _moment(value: Any, name: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    _require(type(value) in {int, float} and math.isfinite(value) and value >= 0,
             f"{name} must be a finite nonnegative monotonic timestamp")
    return float(value)


def nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    _require(0 < percentile <= 1, "percentile must be in (0, 1]")
    ordered = sorted(values)
    return ordered[math.ceil(percentile * len(ordered)) - 1]


def renewal_summary(samples: list[dict[str, Any]], *, expected_per_round: int = 13,
                    expected_rounds: int | None = None) -> dict[str, Any]:
    _require(type(expected_per_round) is int and expected_per_round > 0,
             "expected_per_round must be positive")
    if expected_rounds is not None:
        _require(type(expected_rounds) is int and expected_rounds > 0, "expected_rounds must be positive")
    _require(isinstance(samples, list) and samples, "renewal samples are required")
    round_trips = []
    intervals = []
    accepted_by_command = {}
    failures = 0
    seen = set()
    seen_rounds = set()
    for index, sample in enumerate(samples):
        _require(isinstance(sample, dict), f"renewal sample {index} must be an object")
        command_id = _identifier(sample.get("commandId"), "renewal commandId")
        sequence = sample.get("sequence")
        round_number = sample.get("round", sequence)
        _require(type(sequence) is int and sequence >= 1, "renewal sequence must be positive")
        _require(type(round_number) is int and round_number >= 1, "measurement round must be positive")
        _require((command_id, sequence) not in seen, "duplicate renewal sample")
        _require((command_id, round_number) not in seen_rounds, "duplicate measurement round")
        seen.add((command_id, sequence))
        seen_rounds.add((command_id, round_number))
        running_at = _moment(sample.get("runningAt"), "renewal runningAt")
        started_at = _moment(sample.get("startedAt"), "renewal startedAt")
        accepted_at = _moment(sample.get("acceptedAt"), "renewal acceptedAt", optional=True)
        _require(started_at >= running_at, "renewal started before execution was running")
        result = sample.get("result")
        _require(isinstance(result, str) and result.strip(), "renewal result is required")
        if result == "accepted" and accepted_at is not None:
            _require(accepted_at >= started_at, "renewal acceptance precedes its request")
            round_trips.append(accepted_at - started_at)
            accepted_by_command.setdefault(command_id, []).append((sequence, running_at, accepted_at))
        else:
            failures += 1
            _require(accepted_at is None, "failed renewal cannot have an acceptance timestamp")
    for command_id, rows in accepted_by_command.items():
        rows.sort()
        previous = rows[0][1]
        previous_sequence = 0
        for sequence, _, accepted_at in rows:
            _require(sequence > previous_sequence, "renewal sequence does not increase")
            intervals.append(accepted_at - previous)
            previous = accepted_at
            previous_sequence = sequence
    commands = {sample["commandId"] for sample in samples}
    rounds = expected_rounds or max(round_number for _, round_number in seen_rounds)
    expected_round_numbers = set(range(1, rounds + 1))
    round_sample_counts = {
        str(round_number): sum(round_number == actual for _, actual in seen_rounds)
        for round_number in range(1, rounds + 1)
    }
    missing_samples = max(0, rounds * expected_per_round - len(samples))
    server_sequences_consecutive = all(
        (sequences := sorted(sequence for command, sequence in seen if command == command_id))
        and all(right - left == 1 for left, right in zip(sequences, sequences[1:]))
        for command_id in commands
    )
    complete = (
        failures == 0 and missing_samples == 0 and len(commands) == expected_per_round
        and server_sequences_consecutive
        and all(count == expected_per_round for count in round_sample_counts.values())
        and all({round_number for command, round_number in seen_rounds if command == command_id}
                == expected_round_numbers for command_id in commands)
    )
    return {
        "status": "MEASURED" if complete else "UNMEASURED",
        "expectedPerRound": expected_per_round, "expectedRoundCount": rounds,
        "commandCount": len(commands), "sampleCount": len(samples),
        "missingSampleCount": missing_samples, "roundSampleCounts": round_sample_counts,
        "serverSequencesConsecutive": server_sequences_consecutive,
        "acceptedCount": len(round_trips), "failureCount": failures,
        "maxRoundTripSeconds": max(round_trips, default=None),
        "p95RoundTripSeconds": nearest_rank(round_trips, 0.95),
        "maxRenewalIntervalSeconds": max(intervals, default=None),
        "intervalsIncludeOnlyAcceptedRenewals": True,
        "missingAcceptancesExcludedFromTimingButNotFailures": True,
    }


def cancellation_summary(samples: list[dict[str, Any]], *, expected: int = 50,
                         limit_seconds: float = 10) -> dict[str, Any]:
    _require(type(expected) is int and expected > 0, "expected must be positive")
    _require(type(limit_seconds) in {int, float} and math.isfinite(limit_seconds) and limit_seconds > 0,
             "limit_seconds must be positive")
    _require(isinstance(samples, list) and len(samples) == expected,
             "cancellation denominator must contain every preregistered execution")
    stop_latencies = []
    release_latencies = []
    missing_stop = 0
    missing_release = 0
    seen = set()
    for index, sample in enumerate(samples):
        _require(isinstance(sample, dict), f"cancellation sample {index} must be an object")
        command_id = _identifier(sample.get("commandId"), "cancellation commandId")
        _require(command_id not in seen, "duplicate cancellation commandId")
        seen.add(command_id)
        accepted_at = _moment(sample.get("acceptedAt"), "cancellation acceptedAt")
        stopped_at = _moment(sample.get("stoppedAt"), "cancellation stoppedAt", optional=True)
        released_at = _moment(sample.get("leaseReleasedAt"), "cancellation leaseReleasedAt", optional=True)
        if stopped_at is None:
            missing_stop += 1
        else:
            _require(stopped_at >= accepted_at, "stop precedes cancellation acceptance")
            stop_latencies.append(stopped_at - accepted_at)
        if released_at is None:
            missing_release += 1
        else:
            _require(released_at >= accepted_at, "lease release precedes cancellation acceptance")
            if stopped_at is not None:
                _require(released_at >= stopped_at, "lease release precedes physical stop")
            release_latencies.append(released_at - accepted_at)
    complete = missing_stop == 0 and missing_release == 0
    all_within = complete and max(stop_latencies) <= limit_seconds and max(release_latencies) <= limit_seconds
    return {
        "status": "MEETS_TARGET" if all_within else "BELOW_TARGET",
        "expected": expected, "sampleCount": len(samples), "limitSeconds": limit_seconds,
        "missingStopCount": missing_stop, "missingLeaseReleaseCount": missing_release,
        "stopReceiptCount": len(stop_latencies), "leaseReleaseCount": len(release_latencies),
        "maxStopSeconds": max(stop_latencies, default=None),
        "p95StopSeconds": nearest_rank(stop_latencies, 0.95) if complete else None,
        "maxLeaseReleaseSeconds": max(release_latencies, default=None),
        "p95LeaseReleaseSeconds": nearest_rank(release_latencies, 0.95) if complete else None,
        "allWithinLimit": all_within, "complete": complete,
        "missingSamplesMakePercentilesUnmeasured": True,
    }


def reconnect_matches(before: dict[str, Any], after: dict[str, Any]) -> bool:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    identity = ("runId", "commandId", "claimId", "instanceId")
    if any(not isinstance(before.get(key), str) or before.get(key) != after.get(key) for key in identity):
        return False
    if before.get("startedAt") != after.get("startedAt"):
        return False
    return (
        before.get("state") in {"accepted", "running"}
        and after.get("state") in {"accepted", "running"}
        and after.get("attemptCount") == 1
    )
