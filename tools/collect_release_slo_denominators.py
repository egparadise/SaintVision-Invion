"""Evaluate preregistered release-SLO denominators against independent JSON ledgers."""

from __future__ import annotations

import argparse
import base64
import calendar
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
import re
from typing import Any


REGISTRATION_SCHEMA = "release-slo-registration:2"
OBSERVATIONS_SCHEMA = "release-slo-observations:2"
PROVENANCE_SCHEMA = "release-slo-provenance:1"
RESULT_SCHEMA = "release-slo-denominators:2"
CANCEL_LIMIT_SECONDS = Decimal("10")
EVIDENCE_TARGET = 0.9999
TRACE_TARGET = 0.99
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
TIMESTAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})\Z"
)
LEDGER_NAMES = ("occurrence", "cancellation", "evidence", "trace")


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
    routes = _strings(registration.get("routes"), "routes")
    _require(routes and all(route.startswith("/") and "://" not in route for route in routes),
             "routes must be nonempty request paths")
    tenants = _strings(registration.get("tenantIds"), "tenantIds")
    _require(bool(tenants), "tenant scope must not be empty")
    source = _source(registration.get("source"), "source")

    approval = None
    if data_class == "operational":
        approval = _object(registration.get("operationalApproval"), "operationalApproval")
        _text(approval.get("approvalId"), "operationalApproval.approvalId")
        approved_at = _timestamp(approval.get("approvedAt"), "operationalApproval.approvedAt")
        _require(approved_at.value <= registered_at.value, "operational approval must precede registration")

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
        "routes": routes, "tenantIds": tenants, "source": source, "priorEvidenceIds": prior_ids["evidenceIds"],
        "operationalApproval": deepcopy(approval), "rawTargets": raw_targets,
        "cancellations": cancellations, "evidenceEvents": evidence_events, "traces": traces,
    }


def _validate_observations(observations: dict[str, Any], registered: dict[str, Any]) -> bool:
    _require(observations.get("schemaVersion") == OBSERVATIONS_SCHEMA, "observations schema differs")
    _require(observations.get("registrationId") == registered["registrationId"],
             "observations scope differs: registrationId")
    for key in ("commit", "routes", "tenantIds"):
        _require(observations.get(key) == registered[key], f"observations scope differs: {key}")
    _require(_same_window(observations.get("window"), registered), "observations scope differs: window")
    _require(_timestamp(observations.get("registeredAt"), "observations registeredAt").value
             == registered["registeredAt"].value, "observations scope differs: registeredAt")
    _require(_timestamp(observations.get("arrivalDeadline"), "observations arrivalDeadline").value
             == registered["deadline"].value, "observations scope differs: arrivalDeadline")
    observed_class = observations.get("dataClass")
    if observed_class != registered["dataClass"]:
        _require(registered["dataClass"] == "operational" and observed_class == "synthetic",
                 "observations scope differs: dataClass")
        classification_matches = False
    else:
        classification_matches = True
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
    return classification_matches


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


def _validate_occurrences(registered: dict[str, Any], ledger: dict[str, Any] | None) -> None:
    if ledger is None:
        return
    actual = {key: [] for key in registered["rawTargets"]}
    for row in ledger["records"]:
        kind = row.get("kind")
        _require(kind in actual, "occurrence ledger has an unknown target kind")
        actual[kind].append(deepcopy(_object(row.get("target"), "occurrence target")))
    expected_canonical = {key: sorted(canonical_bytes(target) for target in targets)
                          for key, targets in registered["rawTargets"].items()}
    actual_canonical = {key: sorted(canonical_bytes(target) for target in targets)
                        for key, targets in actual.items()}
    _require(actual_canonical == expected_canonical,
             "actual occurrence ledger differs from preregistered targets")


def _source_identities(registered: dict[str, Any], ledgers: dict[str, Any]) -> dict[str, Any]:
    return {"registration": deepcopy(registered["source"])} | {
        name: deepcopy(ledgers[name]["source"]) for name in LEDGER_NAMES if ledgers[name]
    }


def _verify_provenance(registration: dict[str, Any], observations: dict[str, Any],
                       registered: dict[str, Any], ledgers: dict[str, Any],
                       provenance: dict[str, Any], public_key: bytes) -> str:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    provenance = _object(provenance, "provenance")
    _require(provenance.get("schemaVersion") == PROVENANCE_SCHEMA, "provenance schema differs")
    signature = provenance.get("signature")
    _text(signature, "provenance.signature")
    payload = {key: deepcopy(value) for key, value in provenance.items() if key != "signature"}
    _require(payload.get("registrationSha256") == canonical_sha256(registration),
             "provenance registration digest differs")
    _require(payload.get("observationsSha256") == canonical_sha256(observations),
             "provenance observations digest differs")
    pinned = _timestamp(payload.get("pinnedAt"), "provenance.pinnedAt")
    _require(pinned.value <= registered["registeredAt"].value,
             "registration must be externally pinned before the window")
    _require(_timestamp(payload.get("finalizedAt"), "provenance.finalizedAt").value
             == _timestamp(observations["finalizedAt"], "observations.finalizedAt").value,
             "provenance finalization differs")
    _require(payload.get("operationalApproval") == registered["operationalApproval"],
             "externally verified operational approval differs")
    _require(payload.get("sources") == _source_identities(registered, ledgers),
             "externally verified source identities differ")
    try:
        key = serialization.load_pem_public_key(public_key)
        _require(isinstance(key, Ed25519PublicKey), "trusted public key must be Ed25519")
        key.verify(base64.b64decode(signature, validate=True), canonical_bytes(payload))
    except (InvalidSignature, ValueError, TypeError, base64.binascii.Error) as error:
        raise InputError("provenance signature or trusted public key is invalid") from error
    return hashlib.sha256(public_key).hexdigest()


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
    )
    _require(valid, "observation record scope differs from its registered target")


def _cancellation_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                         registered: dict[str, Any]) -> dict[str, Any]:
    counts = _counts(len(targets))
    durations = []
    clock_errors = []
    within_target = 0
    if records is not None:
        grouped = _group(records, "requestId", "cancellation")
        by_id = {target["requestId"]: target for target in targets}
        _require(set(grouped) <= set(by_id), "cancellation ledger contains an unregistered request")
        for target in targets:
            matches = grouped.get(target["requestId"], [])
            if not matches:
                counts["missing"] += 1
                continue
            if len(matches) > 1:
                counts["duplicates"] += len(matches) - 1
                continue
            record = matches[0]
            _bind_record(record, target, registered)
            status = record.get("status")
            _require(status in {"completed", "failed", "timeout"}, "invalid cancellation status")
            if status == "failed":
                counts["failures"] += 1
                continue
            if status == "timeout":
                counts["timeouts"] += 1
                continue
            stopped = _optional_time(record, "actualStopAt", "cancellation")
            released = _optional_time(record, "resourcesReleasedAt", "cancellation")
            if stopped is None or released is None:
                counts["missing"] += 1
                continue
            accepted = target["acceptedAt"]
            if stopped.value < accepted.value or released.value < stopped.value:
                counts["clockSkew"] += 1
                continue
            try:
                _strings(record.get("clockSources"), "cancellation clockSources")
                error = _decimal(record.get("clockMaxErrorSeconds"), "cancellation clockMaxErrorSeconds")
                sampled = _timestamp(record.get("clockObservedAt"), "cancellation clockObservedAt")
            except InputError:
                counts["clockSkew"] += 1
                continue
            if sampled.value < stopped.value or sampled.value > registered["deadline"].value:
                counts["clockSkew"] += 1
                continue
            duration = max(stopped.value, released.value) - accepted.value
            durations.append(duration)
            clock_errors.append(error)
            counts["completed"] += 1
            if stopped.value > registered["deadline"].value or released.value > registered["deadline"].value:
                counts["timeouts"] += 1
            elif duration > CANCEL_LIMIT_SECONDS + error:
                counts["timeouts"] += 1
            elif duration + error <= CANCEL_LIMIT_SECONDS:
                within_target += 1
            else:
                counts["clockSkew"] += 1
    measured = records is not None and counts["denominator"] > 0
    meets = measured and within_target == counts["denominator"] and counts["timeouts"] == 0 and counts["clockSkew"] == 0
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": records is not None, "target": {"latestCompletionSeconds": 10},
        "counts": counts, "withinTarget": within_target,
        "maxObservedSeconds": _decimal_text(max(durations)) if durations else None,
        "maxClockErrorSeconds": _decimal_text(max(clock_errors)) if clock_errors else None,
        "meetsTarget": meets,
    }


def _evidence_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                     registered: dict[str, Any]) -> dict[str, Any]:
    counts = _counts(len(targets))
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
    denominator = counts["denominator"]
    rate = counts["completed"] / denominator if denominator and records is not None else None
    measured = records is not None and denominator > 0
    meets = measured and rate is not None and rate >= EVIDENCE_TARGET
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": records is not None, "target": {"recordedRate": EVIDENCE_TARGET},
        "counts": counts, "recordedRate": rate, "meetsTarget": meets,
    }


def _trace_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                  registered: dict[str, Any]) -> dict[str, Any]:
    denominator = sum(len(target["requiredSegments"]) for target in targets)
    counts = _counts(denominator)
    counts["emptySegments"] = sum(
        not target["requiredSegments"] or any(not segment.strip() for segment in target["requiredSegments"])
        for target in targets
    )
    if records is not None:
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        by_id = {target["traceId"]: target for target in targets}
        expected_pairs = {(target["traceId"], segment) for target in targets
                          for segment in target["requiredSegments"]}
        for record in records:
            trace_id = _text(record.get("traceId"), "trace ledger traceId")
            _text(record.get("spanId"), "trace ledger spanId")
            _require(isinstance(record.get("segment"), str), "trace ledger segment must be text")
            pair = (trace_id, record["segment"])
            _require(pair in expected_pairs, "trace ledger contains an unregistered segment")
            _bind_record(record, by_id[trace_id], registered)
            grouped.setdefault(pair, []).append(record)
        for target in targets:
            for segment in target["requiredSegments"]:
                if not segment.strip():
                    continue
                matches = grouped.get((target["traceId"], segment), [])
                if not matches:
                    counts["missing"] += 1
                    continue
                if len(matches) > 1:
                    counts["duplicates"] += len(matches) - 1
                    continue
                record = matches[0]
                status = record.get("status")
                _require(status in {"complete", "failed", "timeout"}, "invalid trace status")
                if status == "failed":
                    counts["failures"] += 1
                    continue
                if status == "timeout":
                    counts["timeouts"] += 1
                    continue
                started = _optional_time(record, "startedAt", "trace")
                ended = _optional_time(record, "endedAt", "trace")
                if started is None or ended is None:
                    counts["missing"] += 1
                    continue
                if ended.value < started.value or started.value < target["startedAt"].value:
                    counts["clockSkew"] += 1
                    continue
                if ended.value > registered["deadline"].value:
                    counts["timeouts"] += 1
                    continue
                counts["completed"] += 1
    rate = counts["completed"] / denominator if denominator and records is not None else None
    measured = records is not None and denominator > 0
    meets = measured and counts["emptySegments"] == 0 and rate is not None and rate >= TRACE_TARGET
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": records is not None, "target": {"completeSegmentRate": TRACE_TARGET},
        "counts": counts, "completeSegmentRate": rate, "meetsTarget": meets,
    }


def collect(registration: dict[str, Any], observations: dict[str, Any], *,
            provenance: dict[str, Any] | None = None, public_key: bytes | None = None) -> dict[str, Any]:
    registered = _validate_registration(_object(registration, "registration"))
    observations = _object(observations, "observations")
    classification_matches = _validate_observations(observations, registered)
    ledgers = {name: _ledger_document(observations, name, registered) for name in LEDGER_NAMES}
    _validate_independent_sources(registered, ledgers)
    _validate_occurrences(registered, ledgers["occurrence"])

    cancellation = _cancellation_metric(
        registered["cancellations"],
        ledgers["cancellation"]["records"] if ledgers["cancellation"] else None, registered,
    )
    evidence = _evidence_metric(
        registered["evidenceEvents"], ledgers["evidence"]["records"] if ledgers["evidence"] else None, registered,
    )
    trace = _trace_metric(
        registered["traces"], ledgers["trace"]["records"] if ledgers["trace"] else None, registered,
    )
    metrics = {"cancellation": cancellation, "evidence": evidence, "trace": trace}

    _require((provenance is None) == (public_key is None),
             "provenance and trusted public key must be supplied together")
    verified = provenance is not None
    trust_root = None
    if verified:
        trust_root = _verify_provenance(
            registration, observations, registered, ledgers, provenance, public_key
        )

    statuses = [metric["status"] for metric in metrics.values()]
    if "UNMEASURED" in statuses or ledgers["occurrence"] is None:
        verdict = "UNMEASURED"
    elif "FAIL" in statuses:
        verdict = "FAIL"
    else:
        verdict = "PASS"
    if registered["dataClass"] == "operational" and (not verified or not classification_matches):
        verdict = "UNMEASURED"

    missing_inputs = []
    for name, metric in metrics.items():
        if metric["counts"]["denominator"] == 0:
            missing_inputs.append(f"{name} preregistered targets")
        if not metric["ledgerPresent"]:
            missing_inputs.append(f"{name} independent read-only ledger")
    if ledgers["occurrence"] is None:
        missing_inputs.append("actual occurrence independent read-only ledger")
    if not verified:
        missing_inputs.append("externally signed preregistration and source provenance")
    if not classification_matches:
        missing_inputs.append("matching operational observation classification")

    synthetic = registered["dataClass"] == "synthetic"
    status = f"SYNTHETIC_{verdict}" if synthetic else verdict
    return {
        "schemaVersion": RESULT_SCHEMA, "status": status, "dataClass": registered["dataClass"],
        "operationalAcceptanceEligible": not synthetic and verdict == "PASS" and verified,
        "longTermPerformance": "NOT_INFERRED",
        "resultRevision": observations["revision"],
        "sourceVerification": {
            "status": "VERIFIED" if verified else "UNVERIFIED",
            "preRegistrationPinned": verified,
            "sourcesIndependent": True,
            "registrationSha256": canonical_sha256(registration),
            "observationsSha256": canonical_sha256(observations),
            "trustRootSha256": trust_root,
        },
        "scope": {
            "registrationId": registered["registrationId"], "commit": registered["commit"],
            "registeredAt": _iso(registered["registeredAt"]),
            "window": {"start": _iso(registered["start"]), "end": _iso(registered["end"]),
                       "ownership": "start-inclusive,end-exclusive"},
            "arrivalDeadline": _iso(registered["deadline"]), "routes": registered["routes"],
            "tenantIds": registered["tenantIds"], "denominatorSelection": "all-eligible",
        },
        "sampleCounts": {
            "cancellationRequests": len(registered["cancellations"]),
            "evidenceEvents": len(registered["evidenceEvents"]), "traces": len(registered["traces"]),
            "requiredTraceSegments": trace["counts"]["denominator"],
        },
        "metrics": metrics, "missingInputs": missing_inputs,
        "operationalRequirements": {
            "ledgers": ["externally pinned preregistered all-eligible target ledger",
                        "independent actual occurrence ledger", "actual stop and resource-release ledger",
                        "durable evidence-ID ledger", "required trace-segment ledger"],
            "permission": "read-only queries limited to the registered commit, window, routes and tenants",
            "samplePolicy": "use every preregistered eligible target; no successful-only sampling or minimum-count substitute",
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", type=Path, required=True)
    parser.add_argument("--observations", type=Path, required=True)
    parser.add_argument("--provenance", type=Path)
    parser.add_argument("--trusted-public-key", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        inputs = {args.registration.resolve(), args.observations.resolve()}
        if args.provenance:
            inputs.add(args.provenance.resolve())
        if args.trusted_public_key:
            inputs.add(args.trusted_public_key.resolve())
        _require(output not in inputs, "output must not overwrite an input ledger")
        _require((args.provenance is None) == (args.trusted_public_key is None),
                 "provenance and trusted public key must be supplied together")
        provenance = _read_json(args.provenance) if args.provenance else None
        try:
            public_key = args.trusted_public_key.read_bytes() if args.trusted_public_key else None
        except OSError as error:
            raise InputError("trusted public key must be readable") from error
        result = collect(_read_json(args.registration), _read_json(args.observations),
                         provenance=provenance, public_key=public_key)
        _write_json(args.output, result)
    except (InputError, OSError) as error:
        result = {"schemaVersion": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)}
        protected = {args.registration.resolve(), args.observations.resolve()}
        if args.provenance:
            protected.add(args.provenance.resolve())
        if args.trusted_public_key:
            protected.add(args.trusted_public_key.resolve())
        if args.output.resolve() not in protected:
            try:
                _write_json(args.output, result)
            except OSError:
                pass
        print(json.dumps(result, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    if result["status"] in {"PASS", "SYNTHETIC_PASS"}:
        return 0
    if result["status"] in {"UNMEASURED", "SYNTHETIC_UNMEASURED"}:
        return 3
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
