"""Reservation-only S05 driver. Acceptance belongs to the independent AC-11 verifier."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import signal
import threading
import time
from uuid import uuid4

from tools.five_node_http_adapter import ApprovedHttpAdapter, ApiError
from tools.placement_field_probe import FieldProbe, node_hash
from tools import run_five_node_release_load as plan

RESOURCES = dict(cpuMillis=plan.RUN_CPU_MILLIS, memoryBytes=plan.RUN_MEMORY_BYTES, gpuCount=0)
KINDS = {"cpu": "cpuMillis", "memory": "memoryBytes", "gpu": "gpuCount"}
require = plan._require


def now():
    return datetime.now(timezone.utc)


def save(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf8") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def usage(http, nodes):
    workers = {}
    for index, node in enumerate(nodes, 1):
        reply = http.resource_usage(node)
        require(reply["nodeId"] == node and reply["source"] == "execution-kernel", "resource identity")
        capacity = dict.fromkeys(RESOURCES, 0)
        reserved = capacity.copy()
        seen = set()
        for item in reply["resources"]:
            if item["kind"] not in KINDS:
                continue
            name = KINDS[item["kind"]]
            require(item["measured"] is True and item["resourceId"] not in seen, "unknown resource")
            seen.add(item["resourceId"])
            limit, used = item["offered"], item["reserved"]
            require(type(limit) is type(used) is int and 0 <= used <= limit <= item["capacity"],
                    "resource limit")
            capacity[name] += limit
            reserved[name] += used
        require(capacity["cpuMillis"] and capacity["memoryBytes"], "missing capacity")
        workers[f"worker{index}"] = dict(capacity=capacity, reserved=reserved)
    return workers


def payload(manifest, workers):
    scope = manifest["placement"]
    model = scope["model"]
    workload = model["workload"]
    require(set(model) == {"modelId", "modelVersion", "workload"}
            and "targetNodeId" not in workload and workload["tenantId"] == scope["tenantId"]
            and workload["projectId"] == scope["projectId"]
            and workload["resources"] == dict(RESOURCES, minVramBytes=0), "workload differs")
    return dict(model, nodeIds=workers)


def verify(rows, results, events, probe, baseline, active, ceilings):
    counts = Counter()
    fences = set()
    for row, result in zip(rows, results):
        node = result["nodeId"]
        worker = f"worker{probe.workers.index(node) + 1}"
        event = events[result["run"]["runId"]]
        data = event["schedulerInput"]
        row.update(decision=worker, snapshotId=result["snapshotId"], schedulerInput=data,
                   schedulerInputSha256=event["schedulerInputSha256"])
        require(data and event["placement"]["nodeId"] == node
                and event["placement"]["snapshotId"] == result["snapshotId"] == data["snapshot_id"]
                and event["leases"] == result["leases"] and result["leases"], "event mismatch")
        encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        require(sha256(encoded).hexdigest() == row["schedulerInputSha256"], "input digest differs")
        require({c["node_id"] for c in data["candidates"]} == set(probe.workers)
                and len(data["candidates"]) == len(probe.workers), "incomplete candidate pool")
        req = data["request"]
        require((req["cpu_millis"], req["memory_bytes"], req["gpu_count"]) ==
                (RESOURCES["cpuMillis"], RESOURCES["memoryBytes"], 0), "different reservation")
        for lease in result["leases"]:
            token = lease["fencingToken"]
            require(token and token not in fences and lease["runId"] == result["run"]["runId"]
                    and plan._time(lease["expiresAt"]) > now(), "invalid lease")
            fences.add(token)
        counts[worker] += 1
    for i, (worker, before) in enumerate(baseline.items()):
        require(counts[worker] <= ceilings[i], "worker ceiling")
        for name, amount in RESOURCES.items():
            expected = before["reserved"][name] + counts[worker] * amount
            require(expected <= before["capacity"][name] and active[worker]["reserved"][name] == expected,
                    "reservation totals differ")
    require(len(rows) != 50 or len(counts) == 4, "worker missing")
    require(max(r["startUs"] for r in rows) < min(r["endUs"] for r in rows), "not concurrent")
    latencies = sorted(r["endUs"] - r["startUs"] for r in rows)
    require(latencies[(95 * len(rows) - 1) // 100] <= 2_000_000, "P95 exceeded")


def cleanup(http, probe, keys, results, baseline):
    residue = []
    for i, (key, result) in enumerate(zip(keys, results)):
        try:
            record = result if isinstance(result, dict) and "run" in result else probe.lookup(key)
            if not record:
                residue.append(dict(requestIndex=i, reason="unconfirmed"))
                continue
            run = record["run"]
            current = http.run(run["runId"])
            if current["state"] != "cancelled":
                receipt = http.cancel(run["runId"], run["version"], idempotency_key="cancel-" + key)
                require(receipt["resourceReleasePending"] is False, "release pending")
            final = http.run(run["runId"])
            require(final["state"] == "cancelled" and final["resourceReleasePending"] is False,
                    "cancel not confirmed")
        except Exception:
            residue.append(dict(requestIndex=i, reason="cancel_unverified"))
    try:
        probe.idle()
        require(usage(http, probe.workers) == baseline, "baseline differs")
    except Exception:
        residue.append(dict(reason="resources_unverified"))
    return residue


def approved_now(manifest, expires):
    window = manifest["windows"]["evidence"]
    current = now()
    require(plan._time(window["start"]) <= current < min(expires, plan._time(window["end"])),
            "outside approved evidence window")


def failure_class(exc):
    if not isinstance(exc, ApiError):
        return type(exc).__name__
    label = f"HTTP_{exc.status}"
    if isinstance(exc.code, str) and re.fullmatch(r"[A-Z]{2,12}-[0-9]{4}", exc.code):
        label += "_" + exc.code
    return label


def request_keys(manifest, wave_name, size):
    # Signed manifest includes the unique source run ID. An edited journal
    # cannot redirect recovery to a different operator's reservation.
    prefix = f"s05-{plan._digest(manifest)}-{wave_name}-"
    return [prefix + str(index) for index in range(size)]


def wave(http, probe, manifest, size, folder, stop, expires, started, origin):
    approved_now(manifest, expires)
    probe.health()
    baseline = usage(http, probe.workers)
    require(not any(any(w["reserved"].values()) for w in baseline.values()), "active reservations")
    body = payload(manifest, probe.workers)
    keys = request_keys(manifest, folder.name, size)
    probe.unused(keys)
    results = [None] * size
    rows = [dict(requestIndex=i, status="interrupted", startUs=None, endUs=None,
                 decision=None, snapshotId=None, schedulerInput=None, schedulerInputSha256=None,
                 resources=RESOURCES, error="not_started") for i in range(size)]
    raw = dict(sourceHeadSha=manifest["sourceSha"], images=manifest["placement"]["images"],
               workers=baseline, requests=rows, interruptions=[])
    folder.mkdir(mode=0o700)
    save(folder / "intent.json", dict(keys=keys, baseline=baseline, manifest=plan._digest(manifest)))
    save(folder / "backup.json", probe.backup)
    probe.health()
    barrier = threading.Barrier(size)

    def attempt(i):
        row = rows[i]
        try:
            barrier.wait(timeout=30)
            approved_now(manifest, expires)
            require(not stop.is_set(), "stopped")
            row["startUs"] = (time.monotonic_ns() - origin) // 1000
            results[i] = http.prepare_model_run(body, idempotency_key=keys[i])
            row["endUs"] = (time.monotonic_ns() - origin) // 1000
            result = results[i]
            row.update(status="success", error=None, snapshotId=result["snapshotId"],
                       decision=f"worker{probe.workers.index(result['nodeId']) + 1}")
        except Exception as exc:
            stop.set()
            row.update(status="failure" if row["startUs"] is not None else "interrupted",
                       error=failure_class(exc))
        finally:
            if row["endUs"] is None:
                row["endUs"] = (time.monotonic_ns() - origin) // 1000
            save(folder / f"request-{i}.json", row)

    events = {}
    try:
        with ThreadPoolExecutor(max_workers=size) as pool:
            pending = {pool.submit(attempt, i) for i in range(size)}
            while pending:
                done, pending = wait(pending, timeout=0.1)
                for future in done:
                    future.result()
                probe.health()
                approved_now(manifest, expires)
        successful = [v["run"]["runId"] for v in results if isinstance(v, dict) and "run" in v]
        events = probe.events(successful) if successful else {}
        require(not stop.is_set(), "request failed or interrupted")
        limits = {d["deviceId"]: d["maxTestRuns"] for d in manifest["devices"]}
        ceilings = [limits[d] for d in plan.validate_manifest(manifest)[1].timed_worker_ids]
        verify(rows, results, events, probe, baseline, usage(http, probe.workers), ceilings)
    except BaseException as exc:
        stop.set()
        reason = str(exc) if isinstance(exc, plan.ManifestError) else type(exc).__name__
        raw["interruptions"].append(dict(at=now().isoformat(), reason=reason))
    finally:
        try:
            ids = [v["run"]["runId"] for v in results if isinstance(v, dict) and "run" in v]
            if ids:
                records = events or probe.events(ids)
                for row, result in zip(rows, results):
                    if result and "run" in result:
                        record = records[result["run"]["runId"]]
                        row.update(schedulerInput=record.get("schedulerInput"),
                                   schedulerInputSha256=record.get("schedulerInputSha256"))
        except Exception:
            raw["interruptions"].append(dict(at=now().isoformat(), reason="event_unavailable"))
        residue = cleanup(http, probe, keys, results, baseline)
        if stop.is_set() and not raw["interruptions"]:
            raw["interruptions"].append(dict(at=now().isoformat(), reason="signal"))
        save(folder / "measurements.json", dict(startedAt=started, raw=raw, residue=residue))
    return raw, residue


def drive(http, probe, manifest, journal, expires, stop):
    require(len(probe.workers) == len(set(probe.workers)) == 4, "four workers required")
    budget = plan._request_budget(manifest)
    started = now().isoformat()
    origin = time.monotonic_ns()
    approved_now(manifest, expires)
    journal.mkdir(mode=0o700)
    number = 0
    first_backup = None
    for size in budget["rungs"]:
        for _ in range(budget["waves"]):
            tree, images = probe.preflight()
            require(images == manifest["placement"]["images"], "unverified images")
            approved_now(manifest, expires)
            require(not stop.is_set(), "execution stopped")
            if first_backup is None:
                first_backup = probe.backup
            number += 1
            raw, residue = wave(http, probe, manifest, size, journal / str(number),
                                stop, expires, started, origin)
            if residue or raw["interruptions"] or stop.is_set():
                return dict(status="UNMEASURED", reason="STOPPED", wave=number, residue=residue,
                            interruptions=raw["interruptions"])
    probe.health()
    approved_now(manifest, expires)
    require(not stop.is_set(), "execution stopped")
    complete = tuple(budget["rungs"]) == plan.DEFAULT_RUNGS and budget["waves"] == plan.DEFAULT_WAVES
    nodes = {f"worker{i}": node_hash(n) for i, n in enumerate(probe.workers, 1)}
    nodes["colocated"] = node_hash(probe.colocated)
    axis = dict(sourceHeadSha=manifest["sourceSha"], checkoutTreeSha=tree, cleanCheckout=True,
                sourceRunId=manifest["runId"], nodes=nodes, inventoryRevision=manifest["inventoryRevision"],
                environment=dict(topology="physical-five-node", eligibleNodeCount=4, excludedNodeCount=1,
                                 comparableGroup=manifest["inventoryRevision"]),
                startedAt=started, finishedAt=now().isoformat(), residue=residue, raw=raw)
    if complete:
        save(journal / "placement-axis.json", axis)
    return dict(status="COLLECTED" if complete else "UNMEASURED", reason="RESERVATIONS_ONLY",
                waves=number, executionMeasured=False, registeredNodes=5, requestedCandidates=4,
                observedCandidates=4, backup=first_backup, residue=residue)


def recover(http, probe, manifest, journal):
    # Never repeat prepare after a crash. Only resolve pre-journaled keys in this tenant/project.
    folders = [p for p in journal.iterdir() if p.name.isdecimal()]
    require(folders, "missing wave")
    folder = max(folders, key=lambda p: int(p.name))
    intent = plan._read_json(folder / "intent.json")
    require(intent["manifest"] == plan._digest(manifest), "recovery scope differs")
    budget = plan._request_budget(manifest)
    sizes = [size for size in budget["rungs"] for _ in range(budget["waves"])]
    require(1 <= int(folder.name) <= len(sizes), "unknown wave")
    keys = request_keys(manifest, folder.name, sizes[int(folder.name) - 1])
    require(keys == intent["keys"], "recovery keys differ")
    residue = cleanup(http, probe, keys, [None] * len(keys), intent["baseline"])
    report = dict(status="UNMEASURED", reason="RECOVERY_ONLY", residue=residue, at=now().isoformat())
    save(folder / ("recovery-" + uuid4().hex + ".json"), report)
    return report


def run(manifest, args):
    stop = threading.Event()
    handlers = {}
    try:
        _, topology = plan.validate_manifest(manifest)
        require(topology.ready and args.confirm_run == manifest["runId"], "confirmation required")
        approval = plan.load_approval(manifest, args.approval_file, args.approval_public_key)
        scope = manifest["placement"]
        folder = args.placement_field
        http = ApprovedHttpAdapter(base_url=scope["origin"], project_id=scope["projectId"],
                                   tenant_id=scope["tenantId"], source_sha=manifest["sourceSha"],
                                   approval_path=folder / "http-approval.json",
                                   approval_public_key=args.approval_public_key,
                                   token_provider=lambda: plan._read_json(folder / "token.json"))
        http.disable_redirects()
        probe = FieldProbe(manifest, topology, folder)
        payload(manifest, probe.workers)
        if args.recover_only:
            return recover(http, probe, manifest, args.journal)
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, lambda *_: stop.set())
        approved_now(manifest, min(http.expires_at, plan._time(approval["expiresAt"])))
        lock = folder / ("started-" + sha256(manifest["runId"].encode()).hexdigest())
        with lock.open("x", encoding="utf8") as record:
            record.write(plan._digest(manifest))
        return drive(http, probe, manifest, args.journal,
                     min(http.expires_at, plan._time(approval["expiresAt"])), stop)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, plan.ManifestError) else "FIELD_BLOCKED"
        return dict(status="UNMEASURED", reason=reason, failureClass=type(exc).__name__,
                    interruptions=[dict(at=now().isoformat(), reason=reason)])
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
