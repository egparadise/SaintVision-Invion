"""Private file-only converter. Never executes an action or issues acceptance."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

# Run with the approved clean checkout as cwd, under python -I -B.
sys.path.insert(0, str(Path.cwd()))
from tools import ac11_field_input as field
from tools import external_monotonic_observer as observer
from tools import import_ac11_composite_long_soak as importer
from tools.node_transition_approval import secure

CATALOG = Path("/etc/saintvision/ac11-captures")
require, shape, digest, read, utc = field.require, field.shape, field.digest, field.read, field.utc
COMMON = ("sourceHeadSha checkoutTreeSha cleanCheckout sourceRunId nodes inventoryRevision "
          "environment startedAt finishedAt residue")


def dump(out, name, obj):
    with (out / name).open("xb") as stream:
        stream.write(json.dumps(obj, allow_nan=False, ensure_ascii=False, indent=2).encode() + b"\n")


def source(folder, catalog, name):
    path = folder / name
    require(not path.is_symlink() and path.is_file())
    data = path.read_bytes()
    require(digest(data) == catalog["files"][name])
    return data


def load_catalog(run, sha, git, now):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", run))
    index = read(secure(CATALOG / (run + ".json")).read_bytes())
    shape(index, "common files")
    row = index["common"]
    shape(row, COMMON)
    require(row["sourceRunId"] == run and row["sourceHeadSha"] == sha and row["cleanCheckout"] is True)
    require(row["checkoutTreeSha"] == git.tree(sha) and utc(row["startedAt"]) < utc(row["finishedAt"]) <= now)
    shape(row["nodes"], "worker1 worker2 worker3 worker4 colocated")
    require(len(set(row["nodes"].values())) == 5 and type(row["residue"]) is list)
    require(all(field.gate.SHA256_RE.fullmatch(v) for v in [row["inventoryRevision"], *row["nodes"].values()]))
    require(type(index["files"]) is dict)
    return index


def convert_soak(folder, catalog, out, git, now):
    row = catalog["common"]
    samples = source(folder, catalog, "samples.jsonl")
    progress = source(folder, catalog, "progress.jsonl")
    # Use only immutable copies from the digest-checked reads, never reopen the input.
    with TemporaryDirectory(dir=out) as tmp:
        sample_path, progress_path = Path(tmp) / "samples.jsonl", Path(tmp) / "progress.jsonl"
        sample_path.write_bytes(samples)
        progress_path.write_bytes(progress)
        summary = observer.summarize(sample_path)
        result = observer.verify_progress(sample_path, progress_path, now=now)
        require(summary["inventoryRevision"] == row["inventoryRevision"])
        require(utc(summary["startedAt"]) == utc(row["startedAt"]))
        if summary["finishedAt"] is not None:
            require(utc(summary["finishedAt"]) == utc(row["finishedAt"]) <= now)
        diagnostic = {k: result[k] for k in ("status", "expectedIntervals", "verifiedIntervals",
                      "missingIntervals", "lateIntervals", "unprovenOnTimeIntervals")}
        diagnostic.update(health=result["serviceHealth"]["status"],
                          publishable=summary["publishable"], missingFiles=[])
        required = {"physical.json", "storage.json", "hosted.json"}
        diagnostic["missingFiles"] = sorted(required - catalog["files"].keys())
        diagnostic["missingFiles"] += sorted(n for n in required & catalog["files"].keys() if not (folder / n).is_file())
        diagnostic.update(samplesSha256=digest(samples), progressSha256=digest(progress))
        dump(out, "observation-check.json", diagnostic)
        # Preserve even an incomplete acquisition for inspection; never mark it ready.
        (out / "samples.jsonl").write_bytes(samples)
        (out / "progress.jsonl").write_bytes(progress)
        if not (summary["publishable"] and result["verified"] and not result["missingIntervals"]
                and result["serviceHealth"]["status"] == "HEALTHY" and not summary["selfObserved"]
                and summary["independentExternalObservation"]):
            return "INCOMPLETE_OBSERVATION"
        if diagnostic["missingFiles"]:
            return "BLOCKED_EXTERNAL_G24"
        report, storage, hosted = [read(source(folder, catalog, name))
                                   for name in ("physical.json", "storage.json", "hosted.json")]
        if report.get("runPurpose") != "s11-ac11-composite-long-soak" or set(
                report.get("operatorResources", [])) != {"G-19", "G-24"}:
            return "BLOCKED_EXTERNAL_G24"
        for key in ("sourceHeadSha", "checkoutTreeSha", "cleanCheckout", "sourceRunId", "inventoryRevision",
                    "environment", "startedAt", "finishedAt"):
            require(report[key] == row[key])
        require(report["cleanup"]["residueCount"] == len(row["residue"]))
        require(utc(report["artifactExpiresAt"]) > now and utc(hosted["artifactExpiresAt"]) > now)
        require(report["externalObserverReceipt"] == summary["receipt"])
        try:
            envelope = importer.import_report(report, storage, hosted, git, sample_path, progress_path)
        except importer.EvidenceImportError as error:
            if not str(error).startswith("planned physical fault cases share"):
                raise
            # The existing importer completed the evidence checks but refuses a shared window.
            # Keep only diagnostics. This converter never upgrades that refusal to a pass.
            return "AC11_SOAK_WINDOW_NOT_REGISTERED"
        require(envelope.get("axis") == field.SOAK)
        raw = dict(report=report, storage=storage, hosted=hosted,
                   samplesSha256=digest(samples), progressSha256=digest(progress))
        dump(out, "long-soak-axis.json", dict(row, raw=raw))
        return "COLLECTED" if envelope["verdict"] == "MEASURED_PASS" else "MEASURED_FAIL"



def identity(row):
    require(row["kind"] in ("power", "network", "disk") and row["worker"] in (
        "worker1", "worker2", "worker3", "worker4") and type(row["trial"]) is int and row["trial"] > 0)
    return row["kind"], row["worker"], row["trial"]


def journal(data, role, common, fields):
    doc = read(data)
    shape(doc, "sourceHeadSha sourceRunId inventoryRevision role records")
    require(doc["role"] == role and type(doc["records"]) is list)
    require(all(doc[k] == common[k] for k in ("sourceHeadSha", "sourceRunId", "inventoryRevision")))
    result = {}
    for entry in doc["records"]:
        shape(entry, "kind worker trial " + fields)
        index = identity(entry)
        require(index not in result)
        if role != "actions":
            require(entry["nodeSha256"] == common["nodes"][entry["worker"]])
        result[index] = entry
    return result


def fence(value):
    # inv.leases.fence renders a recovery UUID and a fencing token separated by a colon.
    require(type(value) is str)
    epoch, number = value.split(":")
    require(str(UUID(epoch)) == epoch and re.fullmatch("[1-9][0-9]*", number))
    return epoch, int(number)


def convert_recovery(folder, catalog, out, count, first, last):
    row = catalog["common"]
    require(type(count) is int and count in (12, 60))
    require(utc(first) == utc(row["startedAt"]) < utc(row["finishedAt"]) == utc(last))
    require(row["environment"]["comparableGroup"] == row["inventoryRevision"])
    # The operator can describe an action, never a recovery, decision, checksum or success flag.
    actions = journal(source(folder, catalog, "actions.json"), "actions", row, "actedAt")
    server = journal(source(folder, catalog, "server.json"), "server", row,
                     "nodeSha256 lastSignal detected expected writes auditThrough")
    observer = journal(source(folder, catalog, "observer.json"), "observer", row,
                       "nodeSha256 offlineAt restoredAt observed monitoredThrough")
    expected = {(kind, "worker" + str(worker), trial) for kind in ("power", "network", "disk")
                for worker in range(1, 5) for trial in range(1, count // 12 + 1)}
    if not (actions.keys() == server.keys() == observer.keys() == expected):
        dump(out, "missing.json", {role: sorted(expected - log.keys())
                                  for role, log in (("actions", actions), ("server", server), ("observer", observer))})
        return "INCOMPLETE_TRIALS"
    trials, used, failed = [], set(), False
    for key in sorted(expected):
        action, srv, obs = actions[key], server[key], observer[key]
        acted, down, detected = utc(action["actedAt"]), utc(obs["offlineAt"]), utc(srv["detected"])
        require(utc(first) <= utc(srv["lastSignal"]) <= acted <= down <= utc(last))
        require(acted <= detected <= utc(last))
        require((key[1], detected) not in used)
        used.add((key[1], detected))
        require(utc(srv["auditThrough"]) == utc(obs["monitoredThrough"]) == utc(last))
        require(field.gate.SHA256_RE.fullmatch(srv["expected"]) and type(srv["writes"]) is list)
        stale = 0
        for write in srv["writes"]:
            shape(write, "at accepted presentedFence activeFence")
            require(acted <= utc(write["at"]) <= utc(last) and type(write["accepted"]) is bool)
            presented, active = fence(write["presentedFence"]), fence(write["activeFence"])
            stale += write["accepted"] and presented != active
        when, observed = obs["restoredAt"], obs["observed"]
        if when is None:
            require(observed is None)
        else:
            require(max(detected, down) <= utc(when) <= utc(last) and field.gate.SHA256_RE.fullmatch(observed))
        failed |= observed != srv["expected"] or stale > 0
        trials.append(dict(kind=key[0], worker=key[1], trial=key[2], lastSignal=srv["lastSignal"],
                           detected=srv["detected"], staleWrites=stale, expected=srv["expected"],
                           restoredAt=when, observed=observed))
    dump(out, "recovery-axis.json", dict(row, raw={"trials": trials}))
    # Only the reviewed candidate can decide thresholds, including the meaning of a short run.
    return "OBSERVED_FAILURE" if failed or row["residue"] else "COLLECTED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for kind in ("soak", "recovery"):
        cmd = sub.add_parser(kind)
        cmd.add_argument("--run", required=True)
        cmd.add_argument("--sha", required=True)
        cmd.add_argument("--in-dir", required=True, type=Path)
        cmd.add_argument("--out", required=True, type=Path)
        if kind == "recovery":
            cmd.add_argument("--count", type=int, required=True)
            cmd.add_argument("--from-utc", required=True)
            cmd.add_argument("--through-utc", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        require(args.in_dir.is_absolute() and args.in_dir.is_dir() and args.out.is_absolute())
        for path in (args.in_dir, args.out.parent):
            require(path.resolve() == path and not path.is_relative_to(field.gate.ROOT))
        require(field.gate.SHA1_RE.fullmatch(args.sha))
        git = field.gate.RepositoryGit(field.gate.ROOT)
        require(git._run("rev-parse", "HEAD") == args.sha and not git._run("status", "--porcelain"))
        now = datetime.now(timezone.utc)
        index = load_catalog(args.run, args.sha, git, now)
        args.out.mkdir(mode=0o700)
        if args.mode == "soak":
            status = convert_soak(args.in_dir, index, args.out, git, now)
        else:
            status = convert_recovery(args.in_dir, index, args.out, args.count, args.from_utc, args.through_utc)
        dump(args.out, "result.json", {"status": status, "acceptanceClaim": False})
        print(status)
        return 0 if status == "COLLECTED" else 1
    except Exception:
        print("REFUSED_INPUT", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
