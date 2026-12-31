"""Private collector and converter for the AC-11 axis actual-pitr-rpo-rto-retention.

It never restores, breaks or accepts anything. Four modes record what a program said, one puts the records together:

  run       run the operator's command and record its exit code (the exit code is also passed on)
  archiver  PC3: how PostgreSQL's own archive command ended since a time (server log and pg_stat_archiver)
  capture   PC3: settings, image, every kept WAL file with closing time and hash, and what prune removed
  copies    recovery PC: the hashes of the WAL that was decrypted there
  digests   the "files" part of the capture catalogue
  convert   the axis. A value that was not recorded is null and is named in missing.json; nothing is filled in.

--in-dir of convert:
  capture.json copies.json
  smoke-1/ smoke-2/ ...                                 one folder for each real restore
  fault-nonzero/ fault-silent-empty/ fault-retention/   the restore after each fault, and source.json verifier.json
Each restore folder holds before.json after.json target.json (tools/on_site_evidence.py snapshot), recover.json
(tools/pitr_archive.py recover) and service.json (the answers of the restored services).

Run with the approved clean checkout as the current directory, under python -B.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tools")]
SEGMENT = re.compile(r"[0-9A-F]{24}")
FAULTS = {"PITR-ARCHIVE-NONZERO/physical/operational": "fault-nonzero",
          "PITR-ARCHIVE-SILENT-EMPTY/physical/operational": "fault-silent-empty",
          "PITR-RETENTION-INTERRUPTION/physical/operational": "fault-retention"}
SERVICE = {"page": 200, "ready": 200, "session-without-token": 401, "session-with-token": 200}


def now():
    return datetime.now(timezone.utc).isoformat()


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, allow_nan=False, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- records

def record_run(command):
    began, code = now(), subprocess.run(command).returncode
    code = 128 - code if code < 0 else code  # ended by a signal: as a shell says it
    return {"startedAt": began, "finishedAt": now(), "exitCode": code}


def site_of(config):
    from tools import pitr_archive
    return pitr_archive.Site(config)


def archiver(config, since):
    site, began = site_of(config), datetime.fromisoformat(since)
    log = subprocess.run(["docker", "logs", "--since", began.isoformat(), site.container], capture_output=True, text=True, timeout=60)
    codes = re.findall(r"archive command failed with exit code (\d+)", log.stdout + log.stderr)
    seen = site.server()["archiver"]
    code = int(codes[-1]) if codes else 0 if (seen["lastAt"] or 0) > began.timestamp() else None
    return {"startedAt": began.isoformat(), "finishedAt": now(), "exitCode": code}


def capture(config):
    site = site_of(config)
    server, container = site.server(), site.inspect()
    pruned = []
    for path in sorted([*site.archive.glob(".pruned-*.json"), *site.archive.glob(".prune-unfinished")]):
        # The list of an unfinished removal is what was to go: only what is gone counts, once.
        pruned += [row for row in json.loads(path.read_text())["wal"] if not (site.archive / row["name"]).exists() and row not in pruned]
    return {"at": now(), "configuration": {
                "serverVersion": server["version"], "settings": server["settings"], "keepDays": site.keep_days, "minFreeBytes": site.floor,
                "imageId": container["Image"], "composeConfigHash": container["Config"]["Labels"].get("com.docker.compose.config-hash"),
                "toolSha256": sha(Path("tools/pitr_archive.py")), "configSha256": sha(config)},
            "segmentBytes": server["segment"], "pruned": pruned, "gaps": site_gaps(site, server["segment"]),
            "wal": [{"name": p.name, "closedAt": stamp(p.stat().st_mtime), "sha256": sha(p)}
                    for p in sorted(site.archive.iterdir()) if SEGMENT.fullmatch(p.name)]}


def site_gaps(site, size):
    from tools import pitr_archive
    return pitr_archive.gaps(site, size)


def copies(folder):
    found = {p.name: sha(p) for p in sorted(folder.iterdir()) if SEGMENT.fullmatch(p.name)}
    if not found:
        raise ValueError("no WAL")
    return {"at": now(), "wal": found}


# ---------------------------------------------------------------- the axis

def content(shot):
    """The restored content. Times, instance and timeline differ by nature and are left out."""
    kept = {name: shot[name] for name in ("systemIdSha256", "revision", "counts", "content", "privileges", "authorisation")}
    return hashlib.sha256(json.dumps(kept, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def convert(load, common, smokes, ready_by):
    """``load(name)`` gives a digest-checked record, or None when it was not made."""
    from tools.ac11_field_input import utc
    missing, notes, failed = [], [], False

    def take(name, get):
        value = load(name)
        if value is None:
            missing.append(name)
            return None
        result = get(value)
        if result is None:
            missing.append(name + ": value")
        return result

    def usable(rows):
        found = {row["check"]: row for row in rows}
        if {name: row["status"] for name, row in found.items()} != SERVICE:
            return None
        return max((row["at"] for row in rows), key=utc)

    def restore(folder):
        nonlocal failed
        ready = take(f"{folder}/service.json", usable) if ready_by == "service" else take(f"{folder}/target.json", lambda shot: shot["takenAt"])
        row = {"restoredThrough": take(f"{folder}/recover.json", lambda r: r["recoveredTo"] or None),
               "incident": take(f"{folder}/after.json", lambda shot: shot["takenAt"]), "ready": ready,
               "expected": take(f"{folder}/before.json", content), "observed": take(f"{folder}/target.json", content)}
        row = {key: value if value is None or key in ("expected", "observed") else utc(value).isoformat() for key, value in row.items()}
        failed |= None not in (row["expected"], row["observed"]) and row["expected"] != row["observed"]
        return row

    raw = {"smokes": [restore(f"smoke-{n}") for n in range(1, smokes + 1)], "faults": {}, "archive": [], "deleted": None, "residue": common["residue"]}
    for name, folder in FAULTS.items():
        raw["faults"][name] = {**restore(folder), "sourceExit": take(f"{folder}/source.json", lambda r: r["exitCode"]),
                               "verifierExit": take(f"{folder}/verifier.json", lambda r: r["exitCode"])}
    kept, there = load("capture.json"), load("copies.json")
    missing.extend(name for name, value in (("capture.json", kept), ("copies.json", there)) if value is None)
    if kept is not None:
        raw["deleted"] = sorted(row["closedAt"] for row in kept["pruned"])
        if kept["gaps"]:
            notes.append("WAL was not kept %d times: the kept days are counted from the last time on" % len(kept["gaps"]))
        raw["archive"] = intervals(kept, (there or {"wal": {}})["wal"], missing, notes)
        # The validator wants the row of WAL to reach the end of the test. It is compared, never moved.
        if not raw["archive"] or utc(raw["archive"][-1]["through"]) != utc(common["finishedAt"]):
            missing.append("capture.json: WAL up to finishedAt")
    return raw, sorted(set(missing)), notes, failed


def intervals(kept, there, missing, notes):
    """The unbroken row of WAL that ends with the newest file. A file's time is when the archive command copied it,
    right after it was closed. A file covers the time since the one before it, so the first file only marks the start. Files closed in the same second make one interval; its hash is taken over their hashes."""
    per_log = 2 ** 32 // kept["segmentBytes"]

    def number(name):
        return int(name[8:16], 16) * per_log + int(name[16:], 16)
    row = sorted(kept["wal"], key=lambda r: r["name"])
    row = [r for r in row if r["name"][:8] == row[-1]["name"][:8]]
    first = len(row) - 1
    while first > 0 and number(row[first - 1]["name"]) == number(row[first]["name"]) - 1:
        first -= 1
    if first > 0:
        notes.append("WAL before a hole is left out: the row starts after it")
    groups = []
    for r in row[max(first, 0):]:
        if groups and groups[-1][0] == r["closedAt"]:
            groups[-1][1].append(r)
        else:
            groups.append((r["closedAt"], [r]))
    if [g[0] for g in groups] != sorted(g[0] for g in groups):
        missing.append("capture.json: closing times are not in order")
        return []

    def joined(hashes):
        return None if None in hashes else hashes[0] if len(hashes) == 1 else hashlib.sha256("\n".join(hashes).encode()).hexdigest()
    result = []
    if any(len(files) > 1 for _, files in groups[1:]):
        notes.append("files copied in the same second are one interval: its hash is the SHA-256 of their hashes, one per line")
    for (before, _), (at, files) in zip(groups, groups[1:]):
        result.append({"from": before, "through": at, "sha256": joined([f["sha256"] for f in files]),
                       "observedSha256": joined([there.get(f["name"]) for f in files])})
    if any(r["observedSha256"] is None for r in result):
        missing.append("copies.json: a WAL file was not read back from the off-site copy")
    return result


def convert_folder(args):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import field_records as records
    field = records.field
    records.require(args.in_dir.is_absolute() and args.in_dir.is_dir() and args.out.is_absolute())
    for path in (args.in_dir, args.out.parent):
        records.require(path.resolve() == path and not path.is_relative_to(field.gate.ROOT))
    git = field.gate.RepositoryGit(field.gate.ROOT)
    records.require(field.gate.SHA1_RE.fullmatch(args.sha) and git._run("rev-parse", "HEAD") == args.sha and not git._run("status", "--porcelain"))
    catalog = records.load_catalog(args.run, args.sha, git, datetime.now(timezone.utc))

    def load(name):
        if name not in catalog["files"] or not (args.in_dir / name).exists():
            return None
        return json.loads(records.source(args.in_dir, catalog, name))
    raw, missing, notes, failed = convert(load, catalog["common"], args.smokes, args.ready)
    # "database" is the time to a restored and compared database, not to a working service. It exists to test the format only.
    only_database = args.ready == "database"
    records.require(not only_database or catalog["common"]["environment"].get("topology") == "disposable-github-runner")
    args.out.mkdir(mode=0o700)
    kept = load("capture.json")
    write(args.out / ("pitr-axis.database-only.json" if only_database else "pitr-axis.json"), {**catalog["common"], "raw": raw})
    write(args.out / "configuration.json", {"capturedAt": kept["at"], "gaps": kept["gaps"], **kept["configuration"]} if kept else None)
    write(args.out / "missing.json", missing)
    failed = bool(failed or catalog["common"]["residue"])
    status = "OBSERVED_FAILURE" if failed else "INCOMPLETE" if missing else "DATABASE_ONLY" if only_database else "COLLECTED"
    write(args.out / "result.json", {"status": status, "observedFailure": failed, "missingCount": len(missing), "readyMeasuredBy": args.ready, "notes": notes, "acceptanceClaim": False})
    print(status, "readyMeasuredBy=" + args.ready, "missing=" + str(len(missing)))
    return 0 if status == "COLLECTED" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    modes = parser.add_subparsers(dest="mode", required=True)
    for name, options in (("run", ()), ("archiver", ("--config",)), ("capture", ("--config",)), ("copies", ("--wal",)), ("digests", ("--in-dir",)),
                          ("convert", ("--in-dir",))):
        mode = modes.add_parser(name)
        mode.add_argument("--out", type=Path, required=True)
        for option in options:
            mode.add_argument(option, type=Path, required=True)
        if name == "archiver":
            mode.add_argument("--since", required=True)
        if name == "convert":
            mode.add_argument("--run", required=True)
            mode.add_argument("--sha", required=True)
            mode.add_argument("--smokes", type=int, required=True)
            mode.add_argument("--ready", choices=("service", "database"), required=True)
        if name == "run":
            mode.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.mode == "convert":
            return convert_folder(args)
        if args.out.exists():
            raise ValueError("the output exists")
        if args.mode == "run":
            value = record_run(args.command[args.command[0] == "--":])
        elif args.mode == "archiver":
            value = archiver(args.config, args.since)
        elif args.mode == "capture":
            value = capture(args.config)
        elif args.mode == "copies":
            value = copies(args.wal)
        else:
            value = {"files": {p.relative_to(args.in_dir).as_posix(): sha(p) for p in sorted(args.in_dir.rglob("*.json"))}}
        write(args.out, value)
        print("RECORDED")
        return value["exitCode"] if args.mode == "run" else 0
    except Exception as error:  # names and paths stay out of the output
        print("REFUSED_INPUT", type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
