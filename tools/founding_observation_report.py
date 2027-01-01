"""Private S16 diagnostics for a finished window. Does not replace the registered verdict."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from uuid import UUID


def require(ok):
    if not ok:
        raise ValueError("incomplete or inconsistent input")


def stamp(s):
    dt = datetime.fromisoformat(s)
    require(dt.utcoffset() == timezone.utc.utcoffset(None))
    return dt


def capture(root):
    # Run locally on each Linux worker; no database or Docker API over the LAN.
    from node_host_boot import pinned
    return boundary(*pinned(root))


def boundary(facts, entry):
    """After pinned on Linux, or the PC5 manager's paused target and clock checks."""
    require(entry["running"] and not entry["restarting"])
    cid = facts["container"]
    require(re.fullmatch("[a-f0-9]{64}", cid))
    started = entry["started"]
    stamp(started)
    return dict(node=facts["node"], tenant=facts["tenant"], epoch=facts["epoch"],
                boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                container=cid, started=started, certificate=facts["certificate"], policy=facts["policy"],
                at=datetime.now(timezone.utc).isoformat())


def validate_boundary(row):
    fields = {"node", "tenant", "epoch", "boot", "container", "started", "certificate", "policy", "at"}
    require(set(row) == fields and re.fullmatch("nod_[0-9A-HJKMNP-TV-Z]{26}", row["node"]))
    for key in ("container", "certificate", "policy"):
        require(re.fullmatch("[a-f0-9]{64}", row[key]))
    for key in ("tenant", "epoch", "boot"):
        require(str(UUID(row[key])) == row[key])
    require(stamp(row["started"]) <= stamp(row["at"]))


def index(rows, expected):
    require(len(rows) == 5 and {r["node"] for r in rows} == expected)
    require(len({(r["tenant"], r["epoch"]) for r in rows}) == 1)
    for row in rows:
        validate_boundary(row)
    return {r["node"]: r for r in rows}


def compare(mapping, before, after, start, end):
    expected = set(mapping.values())
    require(len(expected) == len(mapping) == 5)
    old, new = index(before, expected), index(after, expected)
    result = {}
    for alias, node in mapping.items():
        a, b = old[node], new[node]
        require(a["epoch"] == b["epoch"] and a["tenant"] == b["tenant"])
        require(stamp(a["at"]) <= stamp(start) < stamp(end) <= stamp(b["at"]))
        result[alias] = dict(before=a["at"], after=b["at"], lastStart=b["started"],
                             hostReboot=a["boot"] != b["boot"], containerChanged=a["container"] != b["container"],
                             startedAgain=a["started"] != b["started"], certificateChanged=a["certificate"] != b["certificate"],
                             peerPolicyChanged=a["policy"] != b["policy"])
    return result


def report(args):
    if __package__:
        from . import external_monotonic_observer as obs
    else:
        import external_monotonic_observer as obs
    raw = args.samples.read_bytes()
    parsed = obs._parse(raw)
    summary = obs._summarize(parsed)
    progress = args.progress.read_bytes()
    verified = obs.verify_progress(args.samples, args.progress)
    require(raw == args.samples.read_bytes() and progress == args.progress.read_bytes())
    mapping = json.loads(args.reader.read_text(encoding="utf-8-sig"))["nodes"]
    aliases = {t["alias"] for t in parsed.header["targets"]}
    require(aliases == set(mapping))
    def load(group):
        return [json.loads(p.read_bytes()) for p in group]
    changes = compare(mapping, load(args.before), load(args.after), summary["startedAt"], summary["finishedAt"])
    devices = {}
    for alias in sorted(aliases):
        events = []
        for sample in parsed.samples:
            kinds, _ = obs._abnormal_kinds(parsed.header, sample, alias)
            if kinds:
                events.append(dict(utc=sample["utc"], kinds=sorted(kinds)))
        devices[alias] = dict(abnormalCount=len(events), events=events,
                              unverifiedCount=sum("unverified" in x["kinds"] for x in events),
                              **changes[alias])
    return dict(diagnosticOnly=True, observerExit=obs.final_exit_code(summary, verified),
                independent=summary["independentExternalObservation"],
                samplesSha256=parsed.digest, progressSha256=hashlib.sha256(progress).hexdigest(),
                devices=devices, limitation="Operator-supplied endpoint comparisons, not continuous or signed host telemetry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("capture").add_argument("--worker-root", type=Path, required=True)
    review = commands.add_parser("report")
    for name in ("samples", "progress", "reader", "before", "after"):
        review.add_argument("--" + name, type=Path, required=True, nargs=5 if name in ("before", "after") else None)
    args = parser.parse_args()
    try:
        result = capture(args.worker_root) if args.action == "capture" else report(args)
        print(json.dumps(result, sort_keys=True))
    except Exception as exc:
        sys.exit(f"Observation diagnostics unavailable ({type(exc).__name__})")


if __name__ == "__main__":
    main()
