"""Evaluate preregistered release-SLO denominators against independent JSON ledgers."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any


REGISTRATION_SCHEMA = "release-slo-registration:1"
OBSERVATIONS_SCHEMA = "release-slo-observations:1"
RESULT_SCHEMA = "release-slo-denominators:1"
CANCEL_LIMIT_SECONDS = 10.0
EVIDENCE_TARGET = 0.9999
TRACE_TARGET = 0.99
COMMIT = re.compile(r"[0-9a-f]{40}\Z")


class InputError(ValueError):
    pass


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


def _timestamp(value: Any, name: str) -> datetime:
    text = _text(value, name)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise InputError(f"{name} must be an ISO-8601 timestamp") from error
    _require(parsed.tzinfo is not None, f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _strings(value: Any, name: str) -> list[str]:
    values = _array(value, name)
    result = [_text(item, f"{name} entry") for item in values]
    _require(len(set(result)) == len(result), f"{name} contains duplicates")
    return result


def _scope(target: dict[str, Any], name: str, tenants: set[str], routes: set[str]) -> None:
    _require(target.get("tenantId") in tenants, f"{name} tenant is outside the registered scope")
    _require(target.get("route") in routes, f"{name} route is outside the registered scope")


def _within(value: datetime, start: datetime, end: datetime, name: str) -> None:
    _require(start <= value <= end, f"{name} is outside the registered window")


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
    _require(start < end, "measurement window must not be empty")
    _require(registered_at <= start, "scope and denominators must be registered before the window")
    routes = _strings(registration.get("routes"), "routes")
    _require(routes and all(route.startswith("/") and "://" not in route for route in routes),
             "routes must be nonempty request paths")
    tenants = _strings(registration.get("tenantIds"), "tenantIds")
    _require(bool(tenants), "tenant scope must not be empty")

    if data_class == "operational":
        approval = _object(registration.get("operationalApproval"), "operationalApproval")
        _text(approval.get("approvalId"), "operationalApproval.approvalId")
        approved_at = _timestamp(approval.get("approvedAt"), "operationalApproval.approvedAt")
        _require(approved_at <= registered_at, "operational approval must precede registration")

    targets = _object(registration.get("targets"), "targets")
    cancellations = []
    cancellation_ids = set()
    for index, raw in enumerate(_target_list(targets, "cancellations")):
        target = _object(raw, f"cancellation target {index}")
        request_id = _text(target.get("requestId"), "cancellation requestId")
        _require(request_id not in cancellation_ids, "duplicate preregistered cancellation requestId")
        cancellation_ids.add(request_id)
        _scope(target, "cancellation", set(tenants), set(routes))
        accepted = _timestamp(target.get("acceptedAt"), "cancellation acceptedAt")
        _within(accepted, start, end, "cancellation acceptedAt")
        cancellations.append({"requestId": request_id, "acceptedAt": accepted})

    evidence_events = []
    evidence_ids = set()
    for index, raw in enumerate(_target_list(targets, "evidenceEvents")):
        target = _object(raw, f"evidence target {index}")
        event_id = _text(target.get("eventId"), "evidence eventId")
        _require(event_id not in evidence_ids, "duplicate preregistered evidence eventId")
        evidence_ids.add(event_id)
        _scope(target, "evidence", set(tenants), set(routes))
        occurred = _timestamp(target.get("occurredAt"), "evidence occurredAt")
        _within(occurred, start, end, "evidence occurredAt")
        evidence_events.append({"eventId": event_id, "occurredAt": occurred})

    traces = []
    trace_ids = set()
    for index, raw in enumerate(_target_list(targets, "traces")):
        target = _object(raw, f"trace target {index}")
        trace_id = _text(target.get("traceId"), "trace traceId")
        _require(trace_id not in trace_ids, "duplicate preregistered traceId")
        trace_ids.add(trace_id)
        _scope(target, "trace", set(tenants), set(routes))
        started = _timestamp(target.get("startedAt"), "trace startedAt")
        _within(started, start, end, "trace startedAt")
        segments = _array(target.get("requiredSegments"), "trace requiredSegments")
        _require(all(isinstance(segment, str) for segment in segments),
                 "trace requiredSegments must contain text")
        _require(len(set(segments)) == len(segments), "duplicate preregistered trace segment")
        traces.append({"traceId": trace_id, "startedAt": started, "requiredSegments": segments})

    return {
        "registrationId": registration_id,
        "commit": commit,
        "dataClass": data_class,
        "registeredAt": registered_at,
        "start": start,
        "end": end,
        "routes": routes,
        "tenantIds": tenants,
        "cancellations": cancellations,
        "evidenceEvents": evidence_events,
        "traces": traces,
    }


def _ledger_records(observations: dict[str, Any], name: str) -> list[dict[str, Any]] | None:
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
    return [_object(record, f"{name} ledger record")
            for record in _array(ledger.get("records"), f"ledgers.{name}.records")]


def _counts(denominator: int) -> dict[str, int]:
    return {
        "denominator": denominator,
        "completed": 0,
        "missing": 0,
        "failures": 0,
        "duplicates": 0,
        "timeouts": 0,
        "emptySegments": 0,
        "clockSkew": 0,
    }


def _group(records: list[dict[str, Any]], key: str, name: str) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        identity = _text(record.get(key), f"{name} {key}")
        grouped.setdefault(identity, []).append(record)
    return grouped


def _optional_time(record: dict[str, Any], key: str, name: str) -> datetime | None:
    if key not in record:
        return None
    return _timestamp(record[key], f"{name} {key}")


def _cancellation_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                         end: datetime) -> dict[str, Any]:
    counts = _counts(len(targets))
    durations = []
    within_target = 0
    if records is not None:
        grouped = _group(records, "requestId", "cancellation")
        known = {target["requestId"] for target in targets}
        _require(set(grouped) <= known, "cancellation ledger contains an unregistered request")
        for target in targets:
            matches = grouped.get(target["requestId"], [])
            if not matches:
                counts["missing"] += 1
                continue
            if len(matches) > 1:
                counts["duplicates"] += len(matches) - 1
                continue
            record = matches[0]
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
            if stopped < accepted or released < stopped:
                counts["clockSkew"] += 1
                continue
            duration = (max(stopped, released) - accepted).total_seconds()
            durations.append(duration)
            counts["completed"] += 1
            if stopped > end or released > end or duration > CANCEL_LIMIT_SECONDS:
                counts["timeouts"] += 1
            elif duration <= CANCEL_LIMIT_SECONDS:
                within_target += 1
    ledger_present = records is not None
    measured = ledger_present and counts["denominator"] > 0
    meets = measured and within_target == counts["denominator"] and counts["timeouts"] == 0
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": ledger_present,
        "target": {"latestCompletionSeconds": CANCEL_LIMIT_SECONDS},
        "counts": counts,
        "withinTarget": within_target,
        "maxObservedSeconds": max(durations) if durations else None,
        "meetsTarget": meets,
    }


def _evidence_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                     end: datetime) -> dict[str, Any]:
    counts = _counts(len(targets))
    if records is not None:
        grouped = _group(records, "eventId", "evidence")
        known = {target["eventId"] for target in targets}
        _require(set(grouped) <= known, "evidence ledger contains an unregistered event")
        for target in targets:
            matches = grouped.get(target["eventId"], [])
            if not matches:
                counts["missing"] += 1
                continue
            if len(matches) > 1:
                counts["duplicates"] += len(matches) - 1
                continue
            record = matches[0]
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
            if stored < target["occurredAt"]:
                counts["clockSkew"] += 1
                continue
            if stored > end:
                counts["timeouts"] += 1
                continue
            counts["completed"] += 1
    denominator = counts["denominator"]
    rate = counts["completed"] / denominator if denominator and records is not None else None
    measured = records is not None and denominator > 0
    meets = measured and rate is not None and rate >= EVIDENCE_TARGET
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": records is not None,
        "target": {"recordedRate": EVIDENCE_TARGET},
        "counts": counts,
        "recordedRate": rate,
        "meetsTarget": meets,
    }


def _trace_metric(targets: list[dict[str, Any]], records: list[dict[str, Any]] | None,
                  end: datetime) -> dict[str, Any]:
    denominator = sum(len(target["requiredSegments"]) for target in targets)
    counts = _counts(denominator)
    counts["emptySegments"] = sum(
        not target["requiredSegments"] or any(not segment.strip() for segment in target["requiredSegments"])
        for target in targets
    )
    if records is not None:
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
        expected_pairs = set()
        for target in targets:
            expected_pairs.update((target["traceId"], segment) for segment in target["requiredSegments"])
        for record in records:
            trace_id = _text(record.get("traceId"), "trace ledger traceId")
            _require(isinstance(record.get("segment"), str), "trace ledger segment must be text")
            pair = (trace_id, record["segment"])
            _require(pair in expected_pairs, "trace ledger contains an unregistered segment")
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
                if ended < started or started < target["startedAt"]:
                    counts["clockSkew"] += 1
                    continue
                if ended > end:
                    counts["timeouts"] += 1
                    continue
                counts["completed"] += 1
    rate = counts["completed"] / denominator if denominator and records is not None else None
    measured = records is not None and denominator > 0
    meets = measured and counts["emptySegments"] == 0 and rate is not None and rate >= TRACE_TARGET
    return {
        "status": "UNMEASURED" if not measured else ("PASS" if meets else "FAIL"),
        "ledgerPresent": records is not None,
        "target": {"completeSegmentRate": TRACE_TARGET},
        "counts": counts,
        "completeSegmentRate": rate,
        "meetsTarget": meets,
    }


def collect(registration: dict[str, Any], observations: dict[str, Any]) -> dict[str, Any]:
    registered = _validate_registration(_object(registration, "registration"))
    observations = _object(observations, "observations")
    _require(observations.get("schemaVersion") == OBSERVATIONS_SCHEMA, "observations schema differs")
    _require(observations.get("registrationId") == registered["registrationId"],
             "observations are not bound to the preregistration")

    cancellation = _cancellation_metric(
        registered["cancellations"], _ledger_records(observations, "cancellation"), registered["end"]
    )
    evidence = _evidence_metric(
        registered["evidenceEvents"], _ledger_records(observations, "evidence"), registered["end"]
    )
    trace = _trace_metric(
        registered["traces"], _ledger_records(observations, "trace"), registered["end"]
    )
    metrics = {"cancellation": cancellation, "evidence": evidence, "trace": trace}
    statuses = [metric["status"] for metric in metrics.values()]
    if "UNMEASURED" in statuses:
        verdict = "UNMEASURED"
    elif "FAIL" in statuses:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    missing_inputs = []
    for name, metric in metrics.items():
        if metric["counts"]["denominator"] == 0:
            missing_inputs.append(f"{name} preregistered targets")
        if not metric["ledgerPresent"]:
            missing_inputs.append(f"{name} independent read-only ledger")

    synthetic = registered["dataClass"] == "synthetic"
    status = f"SYNTHETIC_{verdict}" if synthetic else verdict
    return {
        "schemaVersion": RESULT_SCHEMA,
        "status": status,
        "dataClass": registered["dataClass"],
        "operationalAcceptanceEligible": not synthetic and verdict == "PASS",
        "scope": {
            "registrationId": registered["registrationId"],
            "commit": registered["commit"],
            "registeredAt": _iso(registered["registeredAt"]),
            "window": {"start": _iso(registered["start"]), "end": _iso(registered["end"])},
            "routes": registered["routes"],
            "tenantIds": registered["tenantIds"],
            "denominatorSelection": "all-eligible",
        },
        "sampleCounts": {
            "cancellationRequests": len(registered["cancellations"]),
            "evidenceEvents": len(registered["evidenceEvents"]),
            "traces": len(registered["traces"]),
            "requiredTraceSegments": trace["counts"]["denominator"],
        },
        "metrics": metrics,
        "missingInputs": missing_inputs,
        "operationalRequirements": {
            "ledgers": [
                "preregistered all-eligible target ledger",
                "actual stop and resource-release ledger",
                "durable evidence-ID ledger",
                "required trace-segment ledger",
            ],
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
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        _require(output not in {args.registration.resolve(), args.observations.resolve()},
                 "output must not overwrite an input ledger")
        result = collect(_read_json(args.registration), _read_json(args.observations))
        _write_json(args.output, result)
    except (InputError, OSError) as error:
        result = {"schemaVersion": RESULT_SCHEMA, "status": "REJECTED", "reason": str(error)}
        if args.output.resolve() not in {args.registration.resolve(), args.observations.resolve()}:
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
