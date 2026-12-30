"""Evaluate preregistered release-SLO denominators against independent JSON ledgers."""

from __future__ import annotations

import argparse
import calendar
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


REGISTRATION_SCHEMA = "release-slo-registration:2"
OBSERVATIONS_SCHEMA = "release-slo-observations:2"
RESULT_SCHEMA = "release-slo-denominators:2"
CANCEL_LIMIT_SECONDS = Decimal("10")
EVIDENCE_TARGET = 0.9999
EVIDENCE_TARGET_NUMERATOR = 9999
EVIDENCE_TARGET_DENOMINATOR = 10000
TRACE_TARGET = 0.99
TRACE_TARGET_NUMERATOR = 99
TRACE_TARGET_DENOMINATOR = 100
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
TRACE_ID = re.compile(r"[0-9a-f]{32}\Z")
DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
TIMESTAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})\Z"
)
LEDGER_NAMES = ("occurrence", "device", "cancellation", "evidence", "trace")
METRIC_NAMES = ("cancellation", "evidence", "trace")


class InputError(ValueError):
    pass


@dataclass(frozen=True)
class ExactTime:
    value: Decimal
    text: str


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise InputError(message)


def _object(value: Any, name: str) -> dict[str, Any]:
    _require(isinstance(value, dict), f"{name} must be an object")
    return value


def _array(value: Any, name: str) -> list[Any]:
    _require(isinstance(value, list), f"{name} must be an array")
    return value


def _text(value: Any, name: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), f"{name} must be nonempty text")
    return value


def _valid_trace_id(value: Any) -> bool:
    return isinstance(value, str) and TRACE_ID.fullmatch(value) is not None and value != "0" * 32


def _timestamp(value: Any, name: str) -> ExactTime:
    text = _text(value, name)
    match = TIMESTAMP.fullmatch(text)
    _require(match is not None, f"{name} must be an ISO-8601 timestamp with seconds and timezone")
    fraction = match.group(2) or ""
    _require(len(fraction) <= 30, f"{name} exceeds the supported exact fractional-second precision")
    try:
        parsed = datetime.fromisoformat(match.group(1) + match.group(3).replace("Z", "+00:00"))
    except ValueError as error:
        raise InputError(f"{name} must be an ISO-8601 timestamp") from error
    _require(parsed.tzinfo is not None, f"{name} must include a timezone")
    utc = parsed.astimezone(timezone.utc)
    seconds = calendar.timegm(utc.timetuple())
    with localcontext() as context:
        context.prec = 64
        exact = Decimal(seconds) + (Decimal("0." + fraction) if fraction else Decimal(0))
    return ExactTime(exact, text)


def _decimal(value: Any, name: str) -> Decimal:
    text = _text(value, name)
    try:
        result = Decimal(text)
    except Exception as error:
        raise InputError(f"{name} must be an exact decimal") from error
    _require(result.is_finite() and result >= 0, f"{name} must be a finite nonnegative decimal")
    return result


def _decimal_text(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _iso(value: ExactTime) -> str:
    return value.text


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _strings(value: Any, name: str) -> list[str]:
    values = _array(value, name)
    result = [_text(item, f"{name} entry") for item in values]
    _require(len(set(result)) == len(result), f"{name} contains duplicates")
    return result


def _device_ids(value: Any, name: str) -> list[str]:
    result = _strings(value, name)
    _require(all(DEVICE_ID.fullmatch(item) for item in result),
             f"{name} must contain ASCII letters, digits, underscore or hyphen only")
    folded = [item.casefold() for item in result]
    _require(len(set(folded)) == len(folded), f"{name} contains case-insensitive duplicates")
    return result


def _source(value: Any, name: str) -> dict[str, str]:
    source = _object(value, name)
    return {key: _text(source.get(key), f"{name}.{key}")
            for key in ("sourceId", "collectorId", "sourceFile")}


def _scope(target: dict[str, Any], name: str, tenants: set[str], routes: set[str]) -> None:
    _require(target.get("tenantId") in tenants, f"{name} tenant is outside the registered scope")
    _require(target.get("route") in routes, f"{name} route is outside the registered scope")


def _within(value: ExactTime, start: ExactTime, end: ExactTime, name: str) -> None:
    _require(start.value <= value.value < end.value, f"{name} is outside the registered window")


def _same_window(value: Any, registered: dict[str, Any]) -> bool:
    try:
        window = _object(value, "window")
        return (
            _timestamp(window.get("start"), "window.start").value == registered["start"].value
            and _timestamp(window.get("end"), "window.end").value == registered["end"].value
        )
    except InputError:
        return False


def _target_list(targets: dict[str, Any], key: str) -> list[Any]:
    return _array(targets.get(key, []), f"targets.{key}")


def _validate_registration(registration: dict[str, Any]) -> dict[str, Any]:
    _require(registration.get("schemaVersion") == REGISTRATION_SCHEMA, "registration schema differs")
    registration_id = _text(registration.get("registrationId"), "registrationId")
    commit = _text(registration.get("commit"), "commit")
    _require(COMMIT.fullmatch(commit) is not None, "commit must be a full lowercase Git SHA")
    data_class = registration.get("dataClass")
    _require(data_class in {"synthetic", "operational"}, "dataClass must be synthetic or operational")
    _require(
        registration.get("denominatorSelection") == "all-eligible",
        "denominator must preregister every eligible target, not successful requests only",
    )
    registered_at = _timestamp(registration.get("registeredAt"), "registeredAt")
    window = _object(registration.get("window"), "window")
    start = _timestamp(window.get("start"), "window.start")
    end = _timestamp(window.get("end"), "window.end")
    deadline = _timestamp(registration.get("arrivalDeadline"), "arrivalDeadline")
    _require(start.value < end.value, "measurement window must not be empty")
    _require(registered_at.value <= start.value, "scope and denominators must be registered before the window")
    _require(deadline.value >= end.value, "arrival deadline must not precede the window end")
    judged_metrics = _strings(registration.get("judgedMetrics"), "judgedMetrics")
    _require(judged_metrics and set(judged_metrics) <= set(METRIC_NAMES),
             "judgedMetrics must contain cancellation, evidence or trace")
    routes = _strings(registration.get("routes"), "routes")
    _require(routes and all(route.startswith("/") and "://" not in route for route in routes),
             "routes must be nonempty request paths")
    tenants = _strings(registration.get("tenantIds"), "tenantIds")
    _require(bool(tenants), "tenant scope must not be empty")
    device_ids = _device_ids(registration.get("deviceIds", []), "deviceIds")
    load_device_ids = _device_ids(registration.get("loadDeviceIds", []), "loadDeviceIds")
    excluded_device_ids = _device_ids(registration.get("excludedDeviceIds", []), "excludedDeviceIds")
    _require(not {item.casefold() for item in load_device_ids}.intersection(
        item.casefold() for item in excluded_device_ids
    ), "loadDeviceIds and excludedDeviceIds overlap")
    _require(set(load_device_ids + excluded_device_ids) == set(device_ids),
             "loadDeviceIds plus excludedDeviceIds must exactly equal deviceIds")
    excluded_reasons = _object(registration.get("excludedDeviceReasons"), "excludedDeviceReasons")
    _require(set(excluded_reasons) == set(excluded_device_ids),
             "every excluded device requires exactly one registered reason")
    for device_id, reason in excluded_reasons.items():
        _text(reason, f"excludedDeviceReasons.{device_id}")
    source = _source(registration.get("source"), "source")

    prior = _object(registration.get("priorWindows"), "priorWindows")
    prior_ids = {key: set(_strings(prior.get(key, []), f"priorWindows.{key}"))
                 for key in ("requestIds", "eventIds", "traceIds", "evidenceIds")}

    targets = _object(registration.get("targets"), "targets")
    raw_targets = {key: deepcopy(_target_list(targets, key))
                   for key in ("cancellations", "evidenceEvents", "traces")}
    cancellations = []
    cancellation_ids = set()
    for index, raw in enumerate(raw_targets["cancellations"]):
        target = _object(raw, f"cancellation target {index}")
        request_id = _text(target.get("requestId"), "cancellation requestId")
        _require(request_id not in cancellation_ids, "duplicate preregistered cancellation requestId")
        _require(request_id not in prior_ids["requestIds"], "cancellation requestId occurs in a prior window")
        cancellation_ids.add(request_id)
        _scope(target, "cancellation", set(tenants), set(routes))
        accepted = _timestamp(target.get("acceptedAt"), "cancellation acceptedAt")
        _within(accepted, start, end, "cancellation acceptedAt")
        cancellations.append({"requestId": request_id, "acceptedAt": accepted,
                              "tenantId": target["tenantId"], "route": target["route"]})

    evidence_events = []
    evidence_ids = set()
    for index, raw in enumerate(raw_targets["evidenceEvents"]):
        target = _object(raw, f"evidence target {index}")
        event_id = _text(target.get("eventId"), "evidence eventId")
        _require(event_id not in evidence_ids, "duplicate preregistered evidence eventId")
        _require(event_id not in prior_ids["eventIds"], "evidence eventId occurs in a prior window")
        evidence_ids.add(event_id)
        _scope(target, "evidence", set(tenants), set(routes))
        occurred = _timestamp(target.get("occurredAt"), "evidence occurredAt")
        _within(occurred, start, end, "evidence occurredAt")
        evidence_events.append({"eventId": event_id, "occurredAt": occurred,
                                "tenantId": target["tenantId"], "route": target["route"]})

    traces = []
    trace_ids = set()
    for index, raw in enumerate(raw_targets["traces"]):
        target = _object(raw, f"trace target {index}")
        trace_id = _text(target.get("traceId"), "trace traceId")
        if _valid_trace_id(trace_id):
            _require(trace_id not in trace_ids, "duplicate preregistered traceId")
            _require(trace_id not in prior_ids["traceIds"], "traceId occurs in a prior window")
            trace_ids.add(trace_id)
        _scope(target, "trace", set(tenants), set(routes))
        started = _timestamp(target.get("startedAt"), "trace startedAt")
        _within(started, start, end, "trace startedAt")
        segments = _array(target.get("requiredSegments"), "trace requiredSegments")
        _require(all(isinstance(segment, str) for segment in segments),
                 "trace requiredSegments must contain text")
        _require(len(set(segments)) == len(segments), "duplicate preregistered trace segment")
        traces.append({"traceId": trace_id, "startedAt": started, "requiredSegments": segments,
                       "tenantId": target["tenantId"], "route": target["route"]})

    return {
        "registrationId": registration_id, "commit": commit, "dataClass": data_class,
        "registeredAt": registered_at, "start": start, "end": end, "deadline": deadline,
        "judgedMetrics": judged_metrics,
        "routes": routes, "tenantIds": tenants, "deviceIds": device_ids,
        "loadDeviceIds": load_device_ids, "excludedDeviceIds": excluded_device_ids,
        "excludedDeviceReasons": excluded_reasons,
        "source": source, "priorEvidenceIds": prior_ids["evidenceIds"],
        "rawTargets": raw_targets,
        "cancellations": cancellations, "evidenceEvents": evidence_events, "traces": traces,
    }


def _validate_observations(observations: dict[str, Any], registered: dict[str, Any]) -> bool:
    _require(observations.get("schemaVersion") == OBSERVATIONS_SCHEMA, "observations schema differs")
    _require(observations.get("registrationId") == registered["registrationId"],
             "observations scope differs: registrationId")
    for key in ("commit", "routes", "tenantIds", "judgedMetrics"):
        _require(observations.get(key) == registered[key], f"observations scope differs: {key}")
    for key in ("deviceIds", "loadDeviceIds", "excludedDeviceIds"):
        _require(observations.get(key, []) == registered[key], f"observations scope differs: {key}")
    _require(observations.get("excludedDeviceReasons") == registered["excludedDeviceReasons"],
             "observations scope differs: excludedDeviceReasons")
    _require(_same_window(observations.get("window"), registered), "observations scope differs: window")
    _require(_timestamp(observations.get("registeredAt"), "observations registeredAt").value
             == registered["registeredAt"].value, "observations scope differs: registeredAt")
    _require(_timestamp(observations.get("arrivalDeadline"), "observations arrivalDeadline").value
             == registered["deadline"].value, "observations scope differs: arrivalDeadline")
    _require(observations.get("dataClass") == registered["dataClass"],
             "observations scope differs: dataClass")
    ingested = _timestamp(observations.get("ingestedAt"), "observations ingestedAt")
    finalized = _timestamp(observations.get("finalizedAt"), "observations finalizedAt")
    _require(ingested.value <= registered["deadline"].value, "observations ingested after arrival deadline")
    _require(ingested.value <= finalized.value <= registered["deadline"].value,
             "observations finalization is outside the arrival deadline")
    revision = observations.get("revision")
    _require(type(revision) is int and revision >= 1, "revision must be a positive integer")
    chain = _strings(observations.get("revisionChain"), "revisionChain")
    _require(len(chain) == revision - 1 and all(SHA256.fullmatch(item) for item in chain),
             "revision history chain does not match the result revision")
    return True


def _ledger_document(observations: dict[str, Any], name: str, registered: dict[str, Any]) -> dict[str, Any] | None:
    ledgers = observations.get("ledgers")
    if ledgers is None:
        return None
    ledgers = _object(ledgers, "ledgers")
    if name not in ledgers:
        return None
    ledger = _object(ledgers[name], f"ledgers.{name}")
    if ledger.get("independent") is not True:
        return None
    _require(ledger.get("access") == "read-only", f"{name} ledger access must be read-only")
    _text(ledger.get("ledgerId"), f"ledgers.{name}.ledgerId")
    source = _source(ledger, f"ledgers.{name}")
    ingested = _timestamp(ledger.get("ingestedAt"), f"ledgers.{name}.ingestedAt")
    _require(ingested.value <= registered["deadline"].value, f"{name} ledger ingested after arrival deadline")
    records = [_object(record, f"{name} ledger record")
               for record in _array(ledger.get("records"), f"ledgers.{name}.records")]
    return {"source": source, "records": records}


def _validate_independent_sources(registered: dict[str, Any], ledgers: dict[str, Any]) -> None:
    sources = [registered["source"]] + [ledgers[name]["source"] for name in LEDGER_NAMES if ledgers[name]]
    for key in ("sourceId", "collectorId", "sourceFile"):
        values = [source[key] for source in sources]
        _require(len(set(values)) == len(values), f"ledgers must use independent sources: duplicate {key}")


def _row_device_bound(row: dict[str, Any], registered: dict[str, Any]) -> bool:
    if row.get("dataClass") != registered["dataClass"]:
        return False
    if registered["deviceIds"]:
        return row.get("deviceId") in registered["deviceIds"]
    return row.get("deviceId") is None


def _unjudged_row_in_scope(row: dict[str, Any], registered: dict[str, Any]) -> bool:
    return (
        row.get("commit") == registered["commit"]
        and row.get("tenantId") in registered["tenantIds"]
        and row.get("route") in registered["routes"]
        and _same_window(row.get("window"), registered)
        and _row_device_bound(row, registered)
        and row.get("deviceId") not in registered["excludedDeviceIds"]
    )


def _validate_occurrences(registered: dict[str, Any], ledger: dict[str, Any] | None) -> None:
    if ledger is None:
        return
    actual = {key: [] for key in registered["rawTargets"]}
    for row in ledger["records"]:
        _require(_row_device_bound(row, registered), "occurrence record dataClass or device differs")
        kind = row.get("kind")
        _require(kind in actual, "occurrence ledger has an unknown target kind")
        actual[kind].append(deepcopy(_object(row.get("target"), "occurrence target")))
    expected_canonical = {key: sorted(canonical_bytes(target) for target in targets)
                          for key, targets in registered["rawTargets"].items()}
    actual_canonical = {key: sorted(canonical_bytes(target) for target in targets)
                        for key, targets in actual.items()}
    _require(actual_canonical == expected_canonical,
             "actual occurrence ledger differs from preregistered targets")


def _counts(denominator: int) -> dict[str, int]:
    return {"denominator": denominator, "completed": 0, "missing": 0, "failures": 0,
            "duplicates": 0, "timeouts": 0, "emptySegments": 0, "clockSkew": 0}


def _group(records: list[dict[str, Any]], key: str, name: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        identity = _text(record.get(key), f"{name} {key}")
        grouped.setdefault(identity, []).append(record)
    return grouped


def _optional_time(record: dict[str, Any], key: str, name: str) -> ExactTime | None:
    return _timestamp(record[key], f"{name} {key}") if key in record else None


def _bind_record(record: dict[str, Any], target: dict[str, Any], registered: dict[str, Any]) -> None:
    valid = (
        record.get("commit") == registered["commit"]
        and record.get("tenantId") == target["tenantId"]
        and record.get("route") == target["route"]
        and _same_window(record.get("window"), registered)
        and _row_device_bound(record, registered)
        and record.get("deviceId") not in registered["excludedDeviceIds"]
    )
    _require(valid, "observation record scope differs from its registered target")


def _observed_devices(ledgers: dict[str, Any], registered: dict[str, Any]) -> set[str]:
    device_ledger = ledgers["device"]
    if device_ledger is None:
        return set()
    observed = set()
    folded = set()
    for record in device_ledger["records"]:
        _require(record.get("status") == "observed", "device observation status differs")
        _require(_row_device_bound(record, registered), "device observation dataClass or device differs")
        _require(record.get("commit") == registered["commit"]
                 and record.get("tenantId") in registered["tenantIds"]
                 and record.get("route") in registered["routes"]
                 and _same_window(record.get("window"), registered),
                 "device observation scope differs")
        observed_at = _timestamp(record.get("observedAt"), "device observedAt")
        _require(registered["start"].value <= observed_at.value <= registered["deadline"].value,
                 "device observation time differs")
        device_id = record["deviceId"]
        _require(device_id.casefold() not in folded, "duplicate device observation")
        folded.add(device_id.casefold())
        observed.add(device_id)
    return observed


def _load_device_counts(ledgers: dict[str, Any], registered: dict[str, Any]) -> dict[str, int]:
    counts = {device_id: 0 for device_id in registered["loadDeviceIds"]}
    for name in registered["judgedMetrics"]:
        ledger = ledgers[name]
        if ledger is None:
            continue
        for record in ledger["records"]:
            device_id = record.get("deviceId")
            if device_id in counts:
                counts[device_id] += 1
    return counts


def _cancellation_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                         registered: dict[str, Any]) -> dict[str, Any]:
    counts = _counts(len(targets))
    duration_entries: list[Decimal | None] = []
    executing_entries: list[Decimal | None] = []
    stage_counts = {name: 0 for name in ("executing", "reserved", "unreserved", "unknown")}
    finite_durations = []
    clock_errors = []
    within_target = 0
    unconfirmed = 0

    def append_duration(value: Decimal | None, stage: str) -> None:
        duration_entries.append(value)
        if stage == "executing":
            executing_entries.append(value)

    if records is not None:
        grouped = _group(records, "requestId", "cancellation")
        by_id = {target["requestId"]: target for target in targets}
        _require(set(grouped) <= set(by_id), "cancellation ledger contains an unregistered request")
        for target in targets:
            matches = grouped.get(target["requestId"], [])
            if not matches:
                stage_counts["unknown"] += 1
                counts["missing"] += 1
                unconfirmed += 1
                append_duration(None, "unknown")
                continue
            if len(matches) > 1:
                stage_counts["unknown"] += 1
                counts["duplicates"] += 1
                unconfirmed += 1
                append_duration(None, "unknown")
                continue
            record = matches[0]
            _bind_record(record, target, registered)
            stage = record.get("cancelStage", "unknown")
            _require(isinstance(stage, str) and stage in stage_counts, "invalid cancellation stage")
            stage_counts[stage] += 1
            status = record.get("status")
            _require(status in {"completed", "failed", "timeout"}, "invalid cancellation status")
            if status == "failed":
                counts["failures"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            if status == "timeout":
                counts["timeouts"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            stopped = _optional_time(record, "actualStopAt", "cancellation")
            released = _optional_time(record, "resourcesReleasedAt", "cancellation")
            if stopped is None or released is None:
                counts["missing"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            accepted = target["acceptedAt"]
            if stopped.value < accepted.value or released.value < stopped.value:
                counts["clockSkew"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            try:
                _strings(record.get("clockSources"), "cancellation clockSources")
                error = _decimal(record.get("clockMaxErrorSeconds"), "cancellation clockMaxErrorSeconds")
                sampled = _timestamp(record.get("clockObservedAt"), "cancellation clockObservedAt")
            except InputError:
                counts["clockSkew"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            if sampled.value < stopped.value or sampled.value > registered["deadline"].value:
                counts["clockSkew"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            if stopped.value > registered["deadline"].value or released.value > registered["deadline"].value:
                counts["timeouts"] += 1
                unconfirmed += 1
                append_duration(None, stage)
                continue
            duration = max(stopped.value, released.value) - accepted.value
            finite_durations.append(duration)
            clock_errors.append(error)
            counts["completed"] += 1
            if duration > CANCEL_LIMIT_SECONDS + error:
                append_duration(duration, stage)
            elif duration + error <= CANCEL_LIMIT_SECONDS:
                within_target += 1
                append_duration(duration, stage)
            else:
                counts["clockSkew"] += 1
                unconfirmed += 1
                append_duration(None, stage)
    else:
        stage_counts["unknown"] = len(targets)
    denominator = counts["denominator"]
    rank = (95 * denominator + 99) // 100 if denominator else 0
    finite = sorted(value for value in duration_entries if value is not None)
    p95 = finite[rank - 1] if rank and rank <= len(finite) else None
    executing_denominator = stage_counts["executing"]
    executing_rank = (95 * executing_denominator + 99) // 100 if executing_denominator else 0
    executing_finite = sorted(value for value in executing_entries if value is not None)
    executing_p95 = (
        executing_finite[executing_rank - 1]
        if executing_rank and executing_rank <= len(executing_finite) else None
    )
    confirmed_over = sum(value is not None and value > CANCEL_LIMIT_SECONDS for value in duration_entries)
    over_target = sum(value is None or value > CANCEL_LIMIT_SECONDS for value in duration_entries)
    measured = records is not None and denominator > 0
    meets = measured and p95 is not None and p95 <= CANCEL_LIMIT_SECONDS
    return {
        "status": "UNMEASURED" if not measured else ("MEETS_TARGET" if meets else "BELOW_TARGET"),
        "ledgerPresent": records is not None,
        "target": {"p95Seconds": 10, "rankMethod": "nearest-rank"},
        "counts": counts, "sampleCount": denominator, "nearestRank": rank,
        "cancelStageCounts": stage_counts,
        "stageDiagnosticsUsedForVerdict": False,
        "executingSampleCount": executing_denominator,
        "executingNearestRank": executing_rank,
        "executingP95Seconds": (
            _decimal_text(executing_p95) if executing_p95 is not None
            else "INFINITY" if executing_denominator else None
        ),
        "withinTarget": within_target,
        "confirmedOverTenSecondCount": confirmed_over,
        "overTenSecondOrUnconfirmedCount": over_target,
        "unconfirmedCount": unconfirmed,
        "timeoutCountSemantics": (
            "counts.timeouts=unconfirmed timeout/deadline; "
            "confirmedOverTenSecondCount=completed requests over 10 seconds"
        ),
        "p95Seconds": _decimal_text(p95) if p95 is not None else "INFINITY",
        "maxObservedSeconds": _decimal_text(max(finite_durations)) if finite_durations else None,
        "maxIncludingUnconfirmed": (
            "INFINITY" if unconfirmed else
            (_decimal_text(max(finite_durations)) if finite_durations else None)
        ),
        "maxClockErrorSeconds": _decimal_text(max(clock_errors)) if clock_errors else None,
        "meetsTarget": meets,
    }


def _evidence_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                     registered: dict[str, Any]) -> dict[str, Any]:
    counts = _counts(len(targets))
    successful_denominator = 0
    successful_completed = 0
    decision_evidence_count = 0
    before_execution_decision_count = 0
    execution_outcomes = {"succeeded": 0, "failed": 0, "cancelled": 0, "otherOrUnknown": 0}
    if records is not None:
        grouped = _group(records, "eventId", "evidence")
        by_id = {target["eventId"]: target for target in targets}
        _require(set(grouped) <= set(by_id), "evidence ledger contains an unregistered event")
        owners = {}
        for record in records:
            evidence_id = record.get("evidenceId")
            if record.get("status") == "stored" and isinstance(evidence_id, str) and evidence_id.strip():
                _require(evidence_id not in registered["priorEvidenceIds"],
                         "evidenceId was already used in a prior window")
                prior_owner = owners.setdefault(evidence_id, record.get("eventId"))
                _require(prior_owner == record.get("eventId"), "evidenceId reused for another event")
        for target in targets:
            matches = grouped.get(target["eventId"], [])
            if not matches:
                counts["missing"] += 1
                continue
            if len(matches) > 1:
                counts["duplicates"] += len(matches) - 1
                continue
            record = matches[0]
            _bind_record(record, target, registered)
            status = record.get("status")
            _require(status in {"stored", "failed", "timeout"}, "invalid evidence status")
            decision = record.get("evidenceDecision")
            _require(decision is None or (isinstance(decision, str) and decision.strip()),
                     "evidenceDecision must be nonempty text or null")
            successful = decision is None and record.get("runState") == "succeeded"
            successful_denominator += int(successful)
            if status == "failed":
                counts["failures"] += 1
                continue
            if status == "timeout":
                counts["timeouts"] += 1
                continue
            evidence_id = record.get("evidenceId")
            stored = _optional_time(record, "storedAt", "evidence")
            if not isinstance(evidence_id, str) or not evidence_id.strip() or stored is None:
                counts["missing"] += 1
                continue
            if stored.value < target["occurredAt"].value:
                counts["clockSkew"] += 1
                continue
            if stored.value > registered["deadline"].value:
                counts["timeouts"] += 1
                continue
            counts["completed"] += 1
            successful_completed += int(successful)
            if decision is not None:
                decision_evidence_count += 1
                before_execution_decision_count += int(decision.startswith("before-execution."))
            else:
                run_state = record.get("runState")
                outcome = run_state if run_state in {"succeeded", "failed", "cancelled"} else "otherOrUnknown"
                execution_outcomes[outcome] += 1
    denominator = counts["denominator"]
    rate = counts["completed"] / denominator if denominator and records is not None else None
    successful_rate = successful_completed / successful_denominator if successful_denominator else None
    measured = records is not None and denominator > 0
    meets = measured and counts["completed"] * EVIDENCE_TARGET_DENOMINATOR >= denominator * EVIDENCE_TARGET_NUMERATOR
    return {
        "status": "UNMEASURED" if not measured else ("MEETS_TARGET" if meets else "BELOW_TARGET"),
        "ledgerPresent": records is not None, "target": {"recordedRate": EVIDENCE_TARGET},
        "counts": counts, "recordedRate": rate,
        "recordedRatio": {"numerator": counts["completed"], "denominator": denominator},
        "decisionEvidenceCount": decision_evidence_count,
        "beforeExecutionDecisionCount": before_execution_decision_count,
        "executionOutcomeCounts": execution_outcomes,
        "evidenceDecisionSemantics": {
            "field": "evidenceDecision",
            "absentMeans": "0072_EXECUTION_RESULT_EVIDENCE",
            "decisionEvidenceExcludedFromExecutionOutcomes": True,
        },
        "successfulExecutionReference": {
            "recordedRate": successful_rate,
            "recordedRatio": {"numerator": successful_completed, "denominator": successful_denominator},
            "basis": "KNOWN_RUN_STATE_ONLY", "usedForVerdict": False,
        },
        "comparison": "integer-cross-multiplication", "meetsTarget": meets,
    }


def _trace_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                  registered: dict[str, Any]) -> dict[str, Any]:
    denominator = len(targets)
    required_segment_count = sum(len(target["requiredSegments"]) for target in targets)
    counts = _counts(denominator)
    unregistered_invalid_rows = 0
    if records is not None:
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        valid_targets = [target for target in targets if _valid_trace_id(target["traceId"])]
        invalid_target_ids = {target["traceId"] for target in targets if not _valid_trace_id(target["traceId"])}
        by_id = {target["traceId"]: target for target in valid_targets}
        expected_pairs = {(target["traceId"], segment) for target in valid_targets
                          for segment in target["requiredSegments"]}
        for record in records:
            trace_id = _text(record.get("traceId"), "trace ledger traceId")
            _text(record.get("spanId"), "trace ledger spanId")
            _require(isinstance(record.get("segment"), str), "trace ledger segment must be text")
            if not _valid_trace_id(trace_id):
                unregistered_invalid_rows += int(trace_id not in invalid_target_ids)
                continue
            pair = (trace_id, record["segment"])
            _require(pair in expected_pairs, "trace ledger contains an unregistered segment")
            _bind_record(record, by_id[trace_id], registered)
            grouped.setdefault(pair, []).append(record)
        for target in targets:
            problems = set()
            trace_id = target["traceId"]
            if not _valid_trace_id(trace_id):
                counts["missing"] += 1
                continue
            if not target["requiredSegments"] or any(
                not segment.strip() for segment in target["requiredSegments"]
            ):
                problems.add("emptySegments")
            for segment in target["requiredSegments"]:
                if not segment.strip():
                    continue
                matches = grouped.get((target["traceId"], segment), [])
                if not matches:
                    problems.add("missing")
                    continue
                if len(matches) > 1:
                    problems.add("duplicates")
                    continue
                record = matches[0]
                status = record.get("status")
                _require(status in {"complete", "failed", "timeout"}, "invalid trace status")
                if status == "failed":
                    problems.add("failures")
                    continue
                if status == "timeout":
                    problems.add("timeouts")
                    continue
                started = _optional_time(record, "startedAt", "trace")
                ended = _optional_time(record, "endedAt", "trace")
                if started is None or ended is None:
                    problems.add("missing")
                    continue
                if ended.value < started.value or started.value < target["startedAt"].value:
                    problems.add("clockSkew")
                    continue
                if ended.value > registered["deadline"].value:
                    problems.add("timeouts")
                    continue
            if problems:
                for problem in problems:
                    counts[problem] += 1
            else:
                counts["completed"] += 1
    else:
        counts["emptySegments"] = sum(
            not target["requiredSegments"] or any(not segment.strip() for segment in target["requiredSegments"])
            for target in targets
        )
    rate = counts["completed"] / denominator if denominator and records is not None else None
    measured = records is not None and denominator > 0 and required_segment_count > 0
    meets = (measured and counts["emptySegments"] == 0
             and counts["completed"] * TRACE_TARGET_DENOMINATOR >= denominator * TRACE_TARGET_NUMERATOR)
    return {
        "status": "UNMEASURED" if not measured else ("MEETS_TARGET" if meets else "BELOW_TARGET"),
        "ledgerPresent": records is not None, "target": {"completeRunRate": TRACE_TARGET},
        "counts": counts, "requiredSegmentCount": required_segment_count,
        "unregisteredInvalidTraceRowCount": unregistered_invalid_rows,
        "completeRunRate": rate,
        "completeRunRatio": {"numerator": counts["completed"], "denominator": denominator},
        "comparison": "integer-cross-multiplication", "meetsTarget": meets,
    }


def collect(registration: dict[str, Any], observations: dict[str, Any]) -> dict[str, Any]:
    registered = _validate_registration(_object(registration, "registration"))
    observations = _object(observations, "observations")
    _validate_observations(observations, registered)
    ledgers = {name: _ledger_document(observations, name, registered) for name in LEDGER_NAMES}
    _validate_independent_sources(registered, ledgers)
    _validate_occurrences(registered, ledgers["occurrence"])

    metrics = {}
    metric_functions = {
        "cancellation": _cancellation_metric, "evidence": _evidence_metric, "trace": _trace_metric,
    }
    metric_targets = {
        "cancellation": registered["cancellations"], "evidence": registered["evidenceEvents"],
        "trace": registered["traces"],
    }
    for name in METRIC_NAMES:
        records = ledgers[name]["records"] if ledgers[name] else None
        if name in registered["judgedMetrics"]:
            metrics[name] = metric_functions[name](metric_targets[name], records, registered)
        else:
            scoped_records = [record for record in records or [] if _unjudged_row_in_scope(record, registered)]
            metrics[name] = {
                "status": "NOT_JUDGED", "ledgerPresent": records is not None,
                "counts": _counts(len(metric_targets[name])), "meetsTarget": None,
                "recordCount": len(scoped_records),
                "outOfScopeRecordCount": len(records or []) - len(scoped_records),
                "runStateCounts": dict(Counter(
                    record.get("runState") if isinstance(record.get("runState"), str) else "unknown"
                    for record in scoped_records
                )),
            }
            if name == "trace":
                metrics[name]["requiredSegmentCount"] = sum(
                    len(target["requiredSegments"]) for target in registered["traces"]
                )
    observed_devices = _observed_devices(ledgers, registered)
    synthetic = registered["dataClass"] == "synthetic"
    registered_devices = set(registered["deviceIds"])
    load_device_counts = _load_device_counts(ledgers, registered)
    every_load_device_observed = bool(load_device_counts) and all(
        count > 0 for count in load_device_counts.values()
    )
    five_node_load_test = (
        synthetic and ledgers["device"] is not None and len(registered_devices) == 5
        and len(registered["loadDeviceIds"]) == 4 and len(registered["excludedDeviceIds"]) == 1
        and set(registered["excludedDeviceReasons"].values()) == {"control-plane-colocated"}
        and observed_devices == registered_devices and every_load_device_observed
    )
    statuses = [metrics[name]["status"] for name in registered["judgedMetrics"]]
    if "UNMEASURED" in statuses or ledgers["occurrence"] is None or (synthetic and not five_node_load_test):
        verdict = "UNMEASURED"
    elif "BELOW_TARGET" in statuses:
        verdict = "BELOW_TARGET"
    else:
        verdict = "MEETS_TARGET"

    missing_inputs = []
    for name in registered["judgedMetrics"]:
        metric = metrics[name]
        if metric["counts"]["denominator"] == 0:
            missing_inputs.append(f"{name} preregistered targets")
        if not metric["ledgerPresent"]:
            missing_inputs.append(f"{name} independent read-only ledger")
    if ledgers["occurrence"] is None:
        missing_inputs.append("actual occurrence independent read-only ledger")
    if ledgers["device"] is None:
        missing_inputs.append("independent device observation ledger")
    if synthetic and observed_devices != registered_devices:
        missing_inputs.append("five registered devices in the independent device ledger")
    if synthetic and not every_load_device_observed:
        missing_inputs.append("actual load record for every registered loadDeviceIds entry")

    sample_counts = {
        "cancellationRequests": len(registered["cancellations"]),
        "evidenceEvents": len(registered["evidenceEvents"]), "traces": len(registered["traces"]),
        "requiredTraceSegments": metrics["trace"]["requiredSegmentCount"],
    }
    period = {"start": _iso(registered["start"]), "end": _iso(registered["end"])}
    load_test = None
    if synthetic:
        load_test = {
            "kind": ("FIVE_NODE_LOAD_TEST" if five_node_load_test else
                     "SYNTHETIC_LOAD_TEST" if registered_devices else "SYNTHETIC_FIXTURE"),
            "fiveNodeLoadTest": five_node_load_test,
            "deviceIdentityBasis": "DECLARED_IDS_ONLY",
            "registeredDeviceCount": len(registered_devices),
            "observedDeviceCount": len(observed_devices),
            "observedDeviceIds": sorted(observed_devices),
            "loadDeviceSampleCounts": load_device_counts,
            "excludedDeviceIds": registered["excludedDeviceIds"],
            "excludedDeviceReasons": registered["excludedDeviceReasons"],
            "period": period, "sampleCounts": deepcopy(sample_counts),
        }
        if five_node_load_test:
            load_test["nodeCount"] = 5
    output_metrics = metrics
    if not synthetic:
        output_metrics = deepcopy(metrics)
        for metric in output_metrics.values():
            metric.pop("status", None)
            metric.pop("meetsTarget", None)
    return {
        "schemaVersion": RESULT_SCHEMA,
        "status": verdict if synthetic else "OPERATIONAL_OBSERVED_UNVERIFIED",
        "releaseAcceptanceStatus": "NOT_JUDGED",
        "dataClass": registered["dataClass"],
        "resultScope": "SYNTHETIC_ONLY" if synthetic else "OPERATIONAL_OBSERVATION_ONLY",
        "operationalAcceptanceEligible": False,
        "longTermPerformance": "NOT_INFERRED",
        "resultRevision": observations["revision"],
        "observationAnomalies": {
            "unregisteredInvalidTraceRows": metrics["trace"]["unregisteredInvalidTraceRowCount"],
            "statusImpact": "NONE_REPORT_ONLY",
            "meaning": "Well-formed ledger rows with invalid, unregistered trace IDs were excluded from trace evidence but remain visible.",
        },
        "measurement": {
            "contextsSeparated": True,
            "loadTest": load_test,
            "operationalWindow": (None if synthetic else {
                "kind": "OPERATIONAL_WINDOW", "period": period,
                "sampleCounts": deepcopy(sample_counts),
                "registeredDeviceCount": len(registered_devices),
                "observedDeviceCount": len(observed_devices),
                "loadDeviceSampleCounts": load_device_counts,
            }),
        },
        "sourceVerification": {
            "status": "UNVERIFIED",
            "preRegistrationPinned": False,
            "sourceSeparation": "DISTINCT_IDENTIFIERS_ONLY",
            "registrationSha256": canonical_sha256(registration),
            "observationsSha256": canonical_sha256(observations),
            "limitation": "External source verification is not implemented; this is not operational acceptance.",
        },
        "scope": {
            "registrationId": registered["registrationId"], "commit": registered["commit"],
            "registeredAt": _iso(registered["registeredAt"]),
            "judgedMetrics": registered["judgedMetrics"],
            "window": {"start": _iso(registered["start"]), "end": _iso(registered["end"]),
                       "ownership": "start-inclusive,end-exclusive"},
            "arrivalDeadline": _iso(registered["deadline"]), "routes": registered["routes"],
            "tenantIds": registered["tenantIds"], "deviceIds": registered["deviceIds"],
            "loadDeviceIds": registered["loadDeviceIds"],
            "excludedDeviceIds": registered["excludedDeviceIds"],
            "excludedDeviceReasons": registered["excludedDeviceReasons"],
            "denominatorSelection": "all-eligible",
        },
        "sampleCounts": sample_counts,
        "metrics": output_metrics, "missingInputs": missing_inputs,
        "operationalRequirements": {
            "ledgers": ["preregistered all-eligible target ledger",
                        "independent actual occurrence ledger", "independent device observation ledger",
                        "actual stop and resource-release ledger",
                        "durable evidence-ID ledger", "required trace-segment ledger"],
            "permission": "read-only queries limited to the registered commit, window, routes and tenants",
            "samplePolicy": "use every preregistered eligible target; no successful-only sampling or minimum-count substitute",
        },
    }


def combine_window_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    _require(isinstance(results, list) and len(results) == 2,
             "exactly two preregistered measurement windows are required")
    scopes = []
    anomaly_counts = []
    for index, result in enumerate(results):
        result = _object(result, f"window result {index}")
        _require(result.get("schemaVersion") == RESULT_SCHEMA and result.get("dataClass") == "synthetic",
                 "window results must be synthetic collector outputs")
        scope = _object(result.get("scope"), f"window result {index} scope")
        judged = _strings(scope.get("judgedMetrics"), f"window result {index} judgedMetrics")
        _require(set(judged) in ({"evidence", "trace"}, {"cancellation", "trace"}),
                 "each window must judge exactly evidence+trace or cancellation+trace")
        metrics = _object(result.get("metrics"), f"window result {index} metrics")
        trace = _object(metrics.get("trace"), f"window result {index} trace metric")
        count = trace.get("unregisteredInvalidTraceRowCount")
        _require(type(count) is int and count >= 0,
                 f"window result {index} trace anomaly count must be a nonnegative integer")
        anomalies = result.get("observationAnomalies")
        if anomalies is not None:
            anomalies = _object(anomalies, f"window result {index} observation anomalies")
            _require(anomalies.get("unregisteredInvalidTraceRows") == count,
                     f"window result {index} trace anomaly counts differ")
        anomaly_counts.append(count)
        _require(result.get("releaseAcceptanceStatus") == "NOT_JUDGED",
                 "a single window cannot carry release acceptance")
        scopes.append(scope)
    identity_keys = (
        "commit", "routes", "tenantIds", "deviceIds", "loadDeviceIds", "excludedDeviceIds",
        "excludedDeviceReasons", "denominatorSelection",
    )
    for key in identity_keys:
        _require(scopes[0].get(key) == scopes[1].get(key), f"window scope differs: {key}")
    judged_lists = [scope["judgedMetrics"] for scope in scopes]
    _require({tuple(sorted(judged)) for judged in judged_lists} == {
        tuple(sorted(("evidence", "trace"))), tuple(sorted(("cancellation", "trace"))),
    }, "evidence and cancellation must be judged in different windows")
    def window_facts(scope):
        window = _object(scope.get("window"), "result window")
        start = _timestamp(window.get("start"), "window.start")
        end = _timestamp(window.get("end"), "window.end")
        registered_at = _timestamp(scope.get("registeredAt"), "registeredAt")
        deadline = _timestamp(scope.get("arrivalDeadline"), "arrivalDeadline")
        _require(registered_at.value <= start.value < end.value <= deadline.value,
                 "window registration or arrival deadline is inconsistent")
        return start, end, registered_at, deadline

    facts = [window_facts(scope) for scope in scopes]
    first = 0 if facts[0][0].value <= facts[1][0].value else 1
    second = 1 - first
    _require(facts[second][2].value <= facts[first][0].value,
             "both windows must be registered before the first window starts")
    _require(facts[second][0].value >= facts[first][3].value,
             "later window starts before the earlier arrival deadline")
    five_node_values = [
        result.get("measurement", {}).get("loadTest", {}).get("fiveNodeLoadTest") is True
        for result in results
    ]
    for result, judged, five_node in zip(results, judged_lists, five_node_values):
        statuses = [result["metrics"][name]["status"] for name in judged]
        expected = "UNMEASURED" if (
            not five_node or bool(result.get("missingInputs")) or "UNMEASURED" in statuses
        ) else ("BELOW_TARGET" if "BELOW_TARGET" in statuses else "MEETS_TARGET")
        _require(result.get("status") == expected, "window result status is inconsistent with its metrics")
    judged_statuses = [
        result["metrics"][name]["status"]
        for result, judged in zip(results, judged_lists) for name in judged
    ]
    five_node = all(five_node_values)
    if not five_node or "UNMEASURED" in judged_statuses or any(
        result.get("status") == "UNMEASURED" for result in results
    ):
        verdict = "UNMEASURED"
    elif "BELOW_TARGET" in judged_statuses:
        verdict = "BELOW_TARGET"
    else:
        verdict = "MEETS_TARGET"
    return {
        "schemaVersion": "release-slo-window-combination:1", "status": verdict,
        "releaseAcceptanceStatus": verdict, "dataClass": "synthetic",
        "operationalAcceptanceEligible": False, "longTermPerformance": "NOT_INFERRED",
        "fiveNodeLoadTest": five_node,
        "judgedMetrics": list(METRIC_NAMES),
        "windowResults": [canonical_sha256(result) for result in results],
        "observationAnomalies": {
            "unregisteredInvalidTraceRows": sum(anomaly_counts),
            "statusImpact": "NONE_REPORT_ONLY",
        },
        "metricStatuses": {
            name: [result["metrics"][name]["status"] for result in results if name in result["metrics"]]
            for name in METRIC_NAMES
        },
        "sourceVerification": {
            "status": "UNVERIFIED", "preRegistrationPinned": False,
            "limitation": "Window combination does not verify external sources or operational acceptance.",
        },
    }


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise InputError("input must be readable UTF-8 JSON") from error
    return _object(value, "input")


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _github_summary(result: dict[str, Any]) -> None:
    count = result.get("observationAnomalies", {}).get("unregisteredInvalidTraceRows", 0)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not count or not summary:
        return
    try:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(
                f"**Observation anomaly: {count} unregistered invalid trace ledger row(s).** "
                "These rows were excluded from trace evidence; the verdict and denominator are unchanged.\n"
            )
    except OSError:
        print("could not write GitHub step summary; verdict and denominator are unchanged", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path)
    parser.add_argument("--observations", type=Path)
    parser.add_argument("--combine-windows", type=Path, nargs=2)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    protected = set()
    try:
        output = args.output.resolve()
        if args.combine_windows is not None:
            _require(args.registration is None and args.observations is None,
                     "combine mode cannot also take registration or observations")
            protected = {path.resolve() for path in args.combine_windows}
            result = combine_window_results([_read_json(path) for path in args.combine_windows])
        else:
            _require(args.registration is not None and args.observations is not None,
                     "registration and observations are required outside combine mode")
            protected = {args.registration.resolve(), args.observations.resolve()}
            result = collect(_read_json(args.registration), _read_json(args.observations))
        _require(output not in protected, "output must not overwrite an input ledger")
        _write_json(args.output, result)
        _github_summary(result)
    except (InputError, OSError) as error:
        result = {"schemaVersion": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)}
        if args.output.resolve() not in protected:
            try:
                _write_json(args.output, result)
            except OSError:
                pass
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    if result["status"] == "MEETS_TARGET":
        return 0 if result.get("releaseAcceptanceStatus") == "MEETS_TARGET" else 5
    if result["status"] == "UNMEASURED":
        return 3
    if result["status"] == "OPERATIONAL_OBSERVED_UNVERIFIED":
        return 4
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
