"""Private AC-11 input for collect_release_verdict judge. No signing interface."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools import aggregate_ac11_evidence as gate
from tools import import_ac11_composite_long_soak as soak
from tools import run_ac11_exact_sha_aggregate as exact
from tools.node_transition_approval import TRUST, secure

sys.path.insert(0, str(gate.ROOT / "services/control-plane/src"))
if str(gate.ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(gate.ROOT / "tools"))
import import_ac11_accessibility_evidence as access  # noqa: E402

PITR, LOAD, RECOVERY, SOAK = FIELD = gate.REQUIRED_AXES[2:6]
ACCESS = "accessibility-e2e"
RESULT = "ac11-aggregate-result.json"
RECOVERY_TRIALS = None
TARGETS = {**gate.REQUIRED_TARGET_BY_AXIS, LOAD: "s05-physical-five-node-ac05-v0"}
FAULTS = {
    "PITR-ARCHIVE-NONZERO/physical/operational": "WalArchiveFault",
    "PITR-ARCHIVE-SILENT-EMPTY/physical/operational": "SilentArchiveLoss",
    "PITR-RETENTION-INTERRUPTION/physical/operational": "RetentionInterruption",
}


class Pending(ValueError):
    """Fixed public diagnostic only."""


def require(condition):
    if not condition:
        raise ValueError("AC-11 field contract mismatch")


def shape(row, keys):
    require(type(row) is dict and set(row) == set(keys.split()))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(raw):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs))
        return dict(pairs)

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: require(False))


def utc(value):
    return gate._utc(value, "field time")


def approver(person):
    require(str(UUID(person)) == person)
    folder = TRUST / "ac11-approvers" / person
    key = serialization.load_pem_public_key(secure(folder / "approver.pub").read_bytes())
    require(isinstance(key, Ed25519PublicKey))
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    require(digest(spki) == secure(folder / "approver.spki-sha256").read_text("ascii").strip())
    return key


def authenticate(folder, sha, now):
    raw = (folder / "approval.json").read_bytes()
    policy, policy_hash = read(raw), digest(raw)
    shape(policy, "purpose sourceHeadSha inventoryRevision approvedAt expiresAt oidc jwksSha256 "
                  "nodes requester measurementKey images" + (" faultWindow" if "faultWindow" in policy else ""))
    require(policy["purpose"] == "ac11-approval-v1")
    require(str(UUID(policy["requester"])) == policy["requester"])
    signatures = read((folder / "approval.signatures.json").read_bytes())
    require(type(signatures) is dict and len(signatures) == 2)
    require(gate.SHA256_RE.fullmatch(policy["measurementKey"]))
    seen = {bytes.fromhex(policy["measurementKey"])}
    for person, signature in signatures.items():
        require(person != policy["requester"])
        key = approver(person)
        key.verify(bytes.fromhex(signature), b"ac11-approval-v1\0" + raw)
        seen.add(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    require(len(seen) == 3)
    shape(policy["nodes"], "worker1 worker2 worker3 worker4 colocated")
    require(len(set(policy["nodes"].values())) == 5)
    require(all(gate.SHA256_RE.fullmatch(v) for v in policy["nodes"].values()))
    require(policy["sourceHeadSha"] == sha and gate.SHA256_RE.fullmatch(policy["inventoryRevision"]))
    require(utc(policy["approvedAt"]) <= now < utc(policy["expiresAt"]))
    raw = (folder / "measurement.json").read_bytes()
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(policy["measurementKey"]))
    key.verify((folder / "measurement.sig").read_bytes(), b"ac11-measurement-v1\0" + raw)
    bundle, bundle_hash = read(raw), digest(raw)
    shape(bundle, "purpose sourceHeadSha approvalSha256 signedAt expiresAt hosted manual axes")
    require(bundle["purpose"] == "ac11-measurement-v1")
    require(bundle["sourceHeadSha"] == sha and bundle["approvalSha256"] == policy_hash)
    require(utc(policy["approvedAt"]) <= utc(bundle["signedAt"]) <= now < utc(bundle["expiresAt"]))
    require(utc(bundle["expiresAt"]) <= utc(policy["expiresAt"]))
    require(utc(policy["approvedAt"]) <= utc(bundle["manual"]["startedAt"])
            <= utc(bundle["manual"]["finishedAt"]) <= utc(bundle["signedAt"]))
    return policy, bundle, bundle_hash


def natural(value):
    require(type(value) is int and value >= 0)
    return value


def replay(row, nodes, started):
    # Preserve real node IDs for tie-breaking. Only the private designation maps them to roles.
    from inv import scheduler

    require(Path(scheduler.__file__).resolve() == gate.ROOT / "services/control-plane/src/inv/scheduler.py")
    data = row["schedulerInput"]
    shape(data, "request candidates now snapshot_id policy_version")
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    require(digest(encoded) == row["schedulerInputSha256"])
    require(gate.SHA256_RE.fullmatch(row["snapshotId"]) and row["snapshotId"] == data["snapshot_id"])
    require(type(data["policy_version"]) is str and data["policy_version"])
    now = utc(data["now"])
    require(row["startUs"] <= (now - started) // timedelta(microseconds=1) <= row["endUs"])
    request = data["request"].copy()
    require(set(request) == set(scheduler.Request.__dataclass_fields__))
    require(type(request["max_host_load"]) is str)
    request["max_host_load"] = Decimal(request["max_host_load"])
    request = scheduler.Request(**request)
    require(row["resources"] == {"cpuMillis": request.cpu_millis, "memoryBytes": request.memory_bytes,
                                 "gpuCount": request.gpu_count})
    candidates = []
    approved = {nodes[f"worker{i}"] for i in range(1, 5)}
    require(type(data["candidates"]) is list and data["candidates"])
    for raw in data["candidates"]:
        require(set(raw) == set(scheduler.Candidate.__dataclass_fields__))
        candidate = raw.copy()
        require(digest(candidate["node_id"].encode()) in approved and type(candidate["allowed"]) is bool)
        candidate["observed_at"] = utc(candidate["observed_at"])
        for key in ("host_load", "cache", "reliability", "thermal", "cost", "clock_skew_seconds"):
            if key == "clock_skew_seconds" and candidate[key] is None:
                continue
            require(type(candidate[key]) is str)
            candidate[key] = Decimal(candidate[key])
        candidate["gpu_devices"] = tuple(tuple(d) for d in candidate["gpu_devices"])
        candidates.append(scheduler.Candidate(**candidate))
    result = scheduler.place(request, candidates, now=now, snapshot_id=data["snapshot_id"],
                             policy_version=data["policy_version"])
    return digest(result["nodeId"].encode()) == nodes[row["decision"]]


def placement(raw, duration, nodes, started):
    shape(raw, "sourceHeadSha images workers interruptions requests")
    require(raw["interruptions"] == [])
    workers = raw["workers"]
    shape(workers, "worker1 worker2 worker3 worker4")
    reserved = {}
    for worker, limits in workers.items():
        shape(limits, "capacity reserved")
        capacity, baseline = limits["capacity"], limits["reserved"]
        shape(capacity, "cpuMillis memoryBytes gpuCount")
        require(type(capacity) is dict and capacity and type(baseline) is dict and baseline.keys() == capacity.keys())
        require(all(natural(baseline[k]) <= natural(capacity[k]) for k in capacity))
        reserved[worker] = baseline.copy()
    rows = raw["requests"]
    require(type(rows) is list and rows)
    durations, ids, starts, ends = [], set(), [], []
    mismatch = overflow = 0
    for row in rows:
        shape(row, "requestIndex status startUs endUs decision snapshotId schedulerInput schedulerInputSha256 resources error")
        require(row["status"] == "success" and row["error"] is None)
        ids.add(natural(row["requestIndex"]))
        start, end = natural(row["startUs"]), natural(row["endUs"])
        require(start < end <= duration)
        starts.append(start)
        ends.append(end)
        durations.append(end - start)
        worker = row["decision"]
        require(worker in workers)
        mismatch += not replay(row, nodes, started)
        amounts = row["resources"]
        require(type(amounts) is dict and amounts.keys() == reserved[worker].keys() and any(amounts.values()))
        for resource, value in amounts.items():
            reserved[worker][resource] += natural(value)
        overflow += any(v > workers[worker]["capacity"][k] for k, v in reserved[worker].items())
    require(ids == set(range(len(rows))) and max(starts) < min(ends))
    return {"concurrency": len(ids), "determinismMismatchCount": mismatch,
            "reservationOverflowCount": overflow,
            "requestP95Ms": sorted(durations)[(95 * len(rows) - 1) // 100] / 1000}


def pitr(raw, start, end):
    shape(raw, "smokes faults archive deleted residue")
    require(type(raw["smokes"]) is list and len(raw["smokes"]) >= 2)
    times, rpo, rto = [], [], []

    def restore(row):
        point, incident, ready = map(utc, (row["restoredThrough"], row["incident"], row["ready"]))
        require(start <= incident <= ready <= end and point <= incident)
        require(gate.SHA256_RE.fullmatch(row["expected"]) and row["expected"] == row["observed"])
        rpo.append((incident - point).total_seconds())
        rto.append((ready - incident).total_seconds())
        return incident

    for row in raw["smokes"]:
        shape(row, "restoredThrough incident ready expected observed")
        times.append(restore(row))
    require(times == sorted(set(times)))
    archive = raw["archive"]
    require(type(archive) is list and archive)
    seen, cursor = set(), None
    for item in archive:
        shape(item, "from through sha256 observedSha256")
        require(gate.SHA256_RE.fullmatch(item["sha256"]) and item["sha256"] == item["observedSha256"])
        require(item["sha256"] not in seen)
        seen.add(item["sha256"])
        first, last = utc(item["from"]), utc(item["through"])
        require(first < last and (cursor is None or first <= cursor < last))
        cursor = last
    require(cursor == end)
    boundary = utc(archive[0]["from"])
    require(boundary <= end and type(raw["deleted"]) is list and type(raw["residue"]) is list)
    values = {
        "consecutiveWeeklyRestoreSmokeWeeks": 1 + (times[-1] - times[0]).days // 7,
        "maxRestoreSmokeGapDays": max((b - a).total_seconds() for a, b in zip(times, times[1:])) / 86400,
        "retentionDays": (end - boundary).total_seconds() / 86400,
        "retainedBoundaryDeletionCount": sum(utc(t) >= boundary for t in raw["deleted"]),
        "cleanupResidueCount": len(raw["residue"]), "falsePitrPassCount": 0,
    }
    require(type(raw["faults"]) is dict and set(raw["faults"]) == set(FAULTS))
    for name, metric in FAULTS.items():
        row = raw["faults"][name]
        shape(row, "restoredThrough incident ready expected observed sourceExit verifierExit")
        require((natural(row["sourceExit"]) == 0) == (metric == "SilentArchiveLoss"))
        values["falsePitrPassCount"] += natural(row["verifierExit"]) == 0
        times.append(restore(row))
        values[metric[0].lower() + metric[1:] + "CaseCount"] = 1
        values["recoveryAfter" + metric + "PassCount"] = 1
    require(len(set(times)) == len(times))
    return dict(values, rpoSeconds=max(rpo), rtoSeconds=max(rto))


def recovery(raw, start, end):
    shape(raw, "trials")
    require(RECOVERY_TRIALS in (12, 60) and type(raw["trials"]) is list)
    kinds = ("power", "network", "disk")
    required = {(kind, "worker" + str(n), i) for kind in kinds for n in range(1, 5)
                for i in range(1, RECOVERY_TRIALS // 12 + 1)}
    delays, stale, counts = [], 0, dict.fromkeys(kinds, 0)
    for row in raw["trials"]:
        shape(row, "kind worker trial lastSignal detected staleWrites expected observed restoredAt")
        identity = row["kind"], row["worker"], natural(row["trial"])
        require(identity in required)
        required.remove(identity)
        last, detected = utc(row["lastSignal"]), utc(row["detected"])
        require(start <= last <= detected <= end)
        delays.append((detected - last).total_seconds())
        stale += natural(row["staleWrites"])
        require(gate.SHA256_RE.fullmatch(row["expected"]))
        if row["restoredAt"] is not None:
            require(detected <= utc(row["restoredAt"]) <= end and gate.SHA256_RE.fullmatch(row["observed"]))
            counts[row["kind"]] += row["expected"] == row["observed"]
        else:
            require(row["observed"] is None)
    require(not required)
    values = {"maxDetectionSeconds": max(delays), "staleWriteCount": stale, "trialCount": len(delays)}
    if RECOVERY_TRIALS == 60:
        values.update({k + "RecoveryCount": v for k, v in counts.items()})
    return values


def physical(axis, row, sha, git, target, expires, bundle_hash):
    env = row["environment"]
    require(type(env) is dict and env["comparableGroup"] == row["inventoryRevision"])
    for key, expected in target["requiredEnvironment"].items():
        require(type(env[key]) is type(expected) and env[key] == expected)
    start, end = utc(row["startedAt"]), utc(row["finishedAt"])
    if axis == LOAD:
        values = placement(row["raw"], (end - start) // timedelta(microseconds=1), row["nodes"], start)
    elif axis == PITR:
        require(row["raw"]["residue"] == row["residue"])
        values = pitr(row["raw"], start, end)
    else:
        values = recovery(row["raw"], start, end)
    rules = target["criteria"]
    require(values and set(values) == set(rules))
    observations = [soak._observation(k, v, rules[k] == {"operator": "eq", "value": 0})
                    for k, v in values.items()]
    for obs in observations:
        for suffix, unit in (("Days", "days"), ("Weeks", "weeks"), ("Seconds", "seconds")):
            if obs["metric"].endswith(suffix):
                obs["unit"] = unit
        if "p95" in obs["metric"].lower():
            obs.update(population="all", unit="ms", n=values["concurrency"], successCount=values["concurrency"])
    envelope = {
        "axis": axis, "schemaVersion": gate.SCHEMA_VERSION, "runPurpose": gate.AXIS_PURPOSE,
        "sourceRunId": row["sourceRunId"], "sourceHeadSha": sha, "checkoutTreeSha": git.tree(sha),
        "cleanCheckout": True, "artifactAvailable": True, "artifactExpiresAt": expires,
        "artifactSha256": bundle_hash, "artifactObservedSha256": bundle_hash,
        "runConclusion": "success", "environment": env, "startedAt": row["startedAt"],
        "finishedAt": row["finishedAt"], "cleanup": {"residueCount": len(row["residue"])},
        "targetRef": {"commit": sha, "path": gate.TARGET_REGISTRY_PATH, "blob": gate.TARGET_REGISTRY_BLOB,
                      "targetId": target["targetId"], "criteria": rules},
        "observations": observations,
    }
    envelope["verdict"] = (gate.Verdict.MEASURED_FAIL if row["residue"] else
                           gate._generic_observations(envelope, rules)).value
    return envelope


def field_rows(folder, policy, bundle, sha, git, bundle_hash, now):
    axes = bundle["axes"]
    require(type(axes) is dict and set(axes) == set(FIELD))
    registry = read(git.show(sha, gate.TARGET_REGISTRY_PATH).encode())["targets"]
    seen, result = set(), []
    for axis in FIELD:
        row = axes[axis]
        shape(row, "sourceHeadSha checkoutTreeSha cleanCheckout sourceRunId nodes inventoryRevision "
                   "environment startedAt finishedAt residue raw")
        require(row["sourceHeadSha"] == sha and row["checkoutTreeSha"] == git.tree(sha)
                and row["cleanCheckout"] is True and type(row["residue"]) is list)
        require(row["nodes"] == policy["nodes"] and row["inventoryRevision"] == policy["inventoryRevision"])
        require(utc(policy["approvedAt"]) <= utc(row["startedAt"]) < utc(row["finishedAt"])
                <= utc(bundle["signedAt"]))
        run = row["sourceRunId"]
        require(type(run) is str and run.strip() and run not in seen)
        seen.add(run)
        if axis == RECOVERY and (not RECOVERY_TRIALS or axis not in TARGETS):
            raise Pending("AC11_RECOVERY_NOT_REGISTERED")
        target, = [t for t in registry if t["axis"] == axis and t["targetId"] == TARGETS[axis]]
        if axis == LOAD:
            images = row["raw"]["images"]
            require(row["raw"]["sourceHeadSha"] == sha and type(images) is dict and images
                    and images == policy["images"] and all(k and gate.SHA256_RE.fullmatch(v) for k, v in images.items()))
        if axis != SOAK:
            result.append(physical(axis, row, sha, git, target, bundle["expiresAt"], bundle_hash))
            continue
        raw = row["raw"]
        window = policy.get("faultWindow")
        shape(raw, "report storage hosted samplesSha256 progressSha256" + (" faultEvents" if window else ""))
        if window:
            shape(window, "from through")
            require(utc(policy["approvedAt"]) <= utc(window["from"]) < utc(window["through"])
                    <= utc(bundle["signedAt"]))
        report = raw["report"]
        require(report["runPurpose"] == "s11-ac11-composite-long-soak")
        for key in ("sourceHeadSha", "sourceRunId", "inventoryRevision", "startedAt", "finishedAt",
                    "environment", "checkoutTreeSha"):
            require(report[key] == row[key])
        require(report["cleanup"]["residueCount"] == len(row["residue"]))
        require(utc(raw["hosted"]["artifactExpiresAt"]) > now and utc(report["artifactExpiresAt"]) > now)
        with TemporaryDirectory() as tmp:
            paths = []
            for name in ("samples", "progress"):
                data = (folder / (name + ".jsonl")).read_bytes()
                require(digest(data) == raw[name + "Sha256"])
                path = Path(tmp) / name
                path.write_bytes(data)
                paths.append(path)
            try:
                imported = soak.import_report(
                    report, raw["storage"], raw["hosted"], git, *paths,
                    approved_fault_window=window, fault_events=raw.get("faultEvents"))
            except soak.EvidenceImportError as exc:
                if str(exc).startswith("planned physical fault cases share"):
                    raise Pending("AC11_SOAK_WINDOW_NOT_REGISTERED") from None
                raise
        require(imported["axis"] == SOAK)
        result.append(imported)
    return result


def hosted(folder, sha, runs, refs, now):
    producers = exact.load_producers()
    aggregate = exact.Producer(exact.AGGREGATE_WORKFLOW, exact.AGGREGATE_ARTIFACT_PREFIX, (), True)
    require(type(refs) is dict and set(refs) == {Path(p.workflow).name for p in (*producers, aggregate)})
    bound, ids = [], set()
    for producer in (*producers, aggregate):
        workflow = Path(producer.workflow).name
        run, = [r for r in runs if r["workflow"] == workflow]
        require(run["repository"] == access.REPOSITORY and run["path"].split("@")[0] == producer.workflow)
        require(run["sha"] == sha and run["status"] == "completed" and run["conclusion"] == "success"
                and run["attempt"] == 1 and run["event"] == "workflow_dispatch")
        name = producer.artifact_prefix + sha
        item, = [a for a in run["artifacts"] if a["name"] == name]
        require(item["expired"] is False and utc(item["expiresAt"]) > now and item["id"] not in ids)
        ids.add(item["id"])
        require(refs[workflow]["artifact"] == item["id"] and refs[workflow]["run"] == run["id"])
        archive = (folder / "archives" / f"{natural(item['id'])}.zip").read_bytes()
        checksum = "sha256:" + digest(archive)
        require(item["digest"] == checksum and refs[workflow] == {
            "run": run["id"], "artifact": item["id"], "digest": checksum, "expiresAt": item["expiresAt"]})
        artifact = exact.Artifact(item["id"], name, checksum, item["expiresAt"], archive)
        if ACCESS in producer.axes:
            automatic = artifact, run
        if producer != aggregate:
            bound.append(exact.BoundRun(producer, {"databaseId": run["id"]}, artifact, True))
    docs = exact._zip_documents(archive)
    checkout = read(docs["ac11-checkout.json"])
    exact.recompute(archive, sha, {"databaseId": run["id"]}, checkout["correlationId"],
                    tuple(bound), now_utc=lambda: now)
    manifest = read(docs["ac11-aggregate-manifest.json"])
    require(sorted(r["axis"] for r in manifest["axes"]) == sorted(set(gate.REQUIRED_AXES) - set(FIELD)))
    return manifest, automatic, docs[RESULT], run["id"]


def manual(folder, sha, policy, session, automatic, now):
    artifact, run = automatic
    metadata = {"id": run["id"], "head_sha": sha, "event": run["event"], "status": run["status"],
                "conclusion": run["conclusion"], "repository": {"full_name": run["repository"]},
                "path": run["path"]}
    item = {"id": artifact.artifact_id, "workflow_run": metadata, "name": artifact.name,
            "expired": False, "expires_at": artifact.expires_at, "digest": artifact.digest}
    members = access._archive_members(artifact.archive)
    original = read(members[access.REPORT_MEMBER])
    shape(policy["oidc"], "tenant_id issuer audience client_id")
    jwks = folder / "jwks.json"
    require(digest(jwks.read_bytes()) == policy["jwksSha256"])
    with TemporaryDirectory() as tmp:
        generated = Path(tmp) / "automatic.xml"
        access.collector.write_junit(original, generated)
        require(generated.read_bytes() == members[access.JUNIT_MEMBER])
    receipt = access.verify_human_token(access._token_from_stdin(), jwks_file=jwks, now=now, **policy["oidc"])
    require(access._verified_receipt_value(receipt, now)["jwksSha256"] == policy["jwksSha256"])
    row = access.import_evidence(artifact.archive, metadata, item, manual_session=session,
                                 performer_receipt=receipt, now=now)
    combined = access.collector.bind_verified_manual_acceptance(original, row["manualAcceptance"])
    return row, combined, members


def finish(manifest, rows, accessibility, git, allowlist, now):
    axes = [a for a in manifest["axes"] if a["axis"] != ACCESS]
    return gate.aggregate(dict(manifest, axes=axes + [accessibility] + rows), git, allowlist, now)


def evaluate(folder, saved, sha, runs, files):
    require(sys.version_info >= (3, 11))
    git = gate.RepositoryGit(gate.ROOT)
    require(git._run("rev-parse", "HEAD") == sha and not git._run("status", "--porcelain"))
    now = datetime.now(timezone.utc)
    policy, bundle, checksum = authenticate(folder, sha, now)
    manifest, automatic, raw_result, aggregate_id = hosted(saved, sha, runs, bundle["hosted"], now)
    rows = field_rows(folder, policy, bundle, sha, git, checksum, now)
    axis, combined, members = manual(folder, sha, policy, bundle["manual"], automatic, now)
    allowlist = read(git.show(sha, gate.ALLOWLIST_REPO_PATH).encode())
    result = finish(manifest, rows, axis, git, allowlist, now)
    require(result["verdict"] != "INVALID_RUN")
    replacements = {}
    for run_id, name, raw, replacement in (
        (aggregate_id, RESULT, raw_result, result),
        (automatic[1]["id"], access.REPORT_MEMBER, members[access.REPORT_MEMBER], combined),
        (automatic[1]["id"], access.JUNIT_MEMBER, members[access.JUNIT_MEMBER], None),
    ):
        path, = [p for _, p in files[run_id] if p.name == name]
        require(path.read_bytes() == raw)
        replacements[path] = (digest(raw), replacement)
    return replacements
