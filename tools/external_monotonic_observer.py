"""Read-only external monotonic observer (``external-monotonic-v1``) for the AC-11 long-soak window.

The observer runs on a host outside the measured population and outside the Control Plane failure
domain (ADR-100, ``S11_AC11_composite_long_soak_설계.md`` §2.1). On a fixed monotonic cadence it
records one sample: a monotonic offset, the UTC wall time, and for each registered target one TCP
connect-and-close. It opens no session, sends no bytes, and injects no fault.

Coverage is the observer's own continuity over the window: an interval between consecutive samples
counts as covered only when it is at most ``maxGapSeconds``; a longer interval is a
``TELEMETRY_GAP`` and contributes nothing (gaps are never filled). Target reachability is reported
per alias, separately from coverage.

Inputs with host names, addresses and ports live only in the private targets file. Every written
artefact names targets by alias only. ``summarize`` recomputes the public summary from the samples
file, so a reviewer can verify a summary without trusting the run that wrote it.

Exit codes: 0 complete and coverage >= 990000 ppm; 1 complete with lower coverage; 2 refused input;
3 incomplete window (no end record).
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = "external-monotonic-observer:1"
KIND = "external-monotonic-v1"
COVERAGE_THRESHOLD_PPM = 990_000  # registry criterion externalObserverCoveragePpm >= 990000
MAX_CADENCE_SECONDS = 60  # design §2.1: cadence at most 60 s
DEFAULT_CADENCE_SECONDS = 10
DEFAULT_MAX_GAP_SECONDS = 60
DEFAULT_CONNECT_TIMEOUT_SECONDS = 3.0
DEFAULT_DURATION_SECONDS = 86_400
REGISTERED_NODE_COUNT = 5  # ADR-100: registered 5, CP-independent 4, CP-colocated 1
_ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
_REVISION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_NS = 1_000_000_000


class ObserverInputError(ValueError):
    """The observer refuses to start or to summarize."""


@dataclass(frozen=True)
class Target:
    alias: str
    host: str
    port: int
    eligible: bool
    colocated: bool


@dataclass(frozen=True)
class Plan:
    inventory_revision: str
    observer_alias: str
    targets: tuple[Target, ...]
    cadence_seconds: int = DEFAULT_CADENCE_SECONDS
    max_gap_seconds: int = DEFAULT_MAX_GAP_SECONDS
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    duration_seconds: int = DEFAULT_DURATION_SECONDS


def _alias(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _ALIAS.fullmatch(value):
        raise ObserverInputError(f"{what} must be a short alias, not an address")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ObserverInputError(
        f"{what} must be a short alias, not an address"
    )  # parsed as an address


def load_plan(
    payload: dict[str, Any], *, local_addresses: frozenset[str] = frozenset(), **knobs: Any
) -> Plan:
    """Validate the private targets file. Error text never echoes a host or port."""

    if not isinstance(payload, dict) or set(payload) != {
        "inventoryRevision",
        "observerHostAlias",
        "targets",
    }:
        raise ObserverInputError(
            "targets file needs exactly inventoryRevision, observerHostAlias and targets"
        )
    revision = payload["inventoryRevision"]
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ObserverInputError("inventoryRevision is missing or malformed")
    observer = _alias(payload["observerHostAlias"], "observerHostAlias")
    rows = payload["targets"]
    if not isinstance(rows, list) or len(rows) != REGISTERED_NODE_COUNT:
        raise ObserverInputError(
            f"exactly {REGISTERED_NODE_COUNT} registered targets are required (ADR-100)"
        )
    targets = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "alias",
            "host",
            "port",
            "measurementEligible",
            "coLocatedWithControlPlane",
        }:
            raise ObserverInputError(
                "each target needs alias, host, port, measurementEligible, coLocatedWithControlPlane"
            )
        alias = _alias(row["alias"], "target alias")
        host, port = row["host"], row["port"]
        if (
            not isinstance(host, str)
            or not host.strip()
            or type(port) is not int
            or not 0 < port < 65536
        ):
            raise ObserverInputError(f"target {alias} has an invalid endpoint")
        eligible, colocated = row["measurementEligible"], row["coLocatedWithControlPlane"]
        if type(eligible) is not bool or type(colocated) is not bool or (eligible and colocated):
            raise ObserverInputError(f"target {alias} eligibility contradicts ADR-100")
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.lower() in {"localhost", "localhost.localdomain"}
        if loopback:
            raise ObserverInputError(
                f"target {alias} is a loopback endpoint; the observer must be external"
            )
        if host in local_addresses:
            raise ObserverInputError(
                f"target {alias} resolves to this observer host; the observer must be external"
            )
        targets.append(Target(alias, host, port, eligible, colocated))
    aliases = [t.alias for t in targets]
    if len(set(aliases)) != len(aliases) or observer in aliases:
        raise ObserverInputError("aliases must be unique and the observer cannot be a target")
    if (
        sum(t.colocated for t in targets) != 1
        or sum(t.eligible for t in targets) != REGISTERED_NODE_COUNT - 1
    ):
        raise ObserverInputError(
            "ADR-100 requires 4 measurement-eligible targets and 1 CP-colocated excluded target"
        )
    plan = Plan(revision, observer, tuple(targets), **knobs)
    if (
        type(plan.cadence_seconds) is not int
        or not 1 <= plan.cadence_seconds <= MAX_CADENCE_SECONDS
    ):
        raise ObserverInputError(f"cadence must be 1..{MAX_CADENCE_SECONDS} seconds")
    if (
        type(plan.max_gap_seconds) is not int
        or not plan.cadence_seconds <= plan.max_gap_seconds <= MAX_CADENCE_SECONDS
    ):
        raise ObserverInputError(
            f"maxGapSeconds must be between the cadence and {MAX_CADENCE_SECONDS}"
        )
    if not 0 < plan.connect_timeout < plan.cadence_seconds:
        raise ObserverInputError("connect timeout must be positive and shorter than the cadence")
    if type(plan.duration_seconds) is not int or plan.duration_seconds <= 0:
        raise ObserverInputError("duration must be a positive number of seconds")
    return plan


def local_host_addresses() -> frozenset[str]:
    names = {socket.gethostname(), socket.getfqdn()}
    found: set[str] = set(names)
    for name in names:
        try:
            for info in socket.getaddrinfo(name, None):
                found.add(str(info[4][0]))
        except OSError:
            continue
    return frozenset(found)


def _utc(value: float) -> str:
    return (
        datetime.fromtimestamp(value, timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def tcp_probe(host: str, port: int, timeout: float) -> tuple[bool, str | None]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, None
    except socket.timeout:
        return False, "timeout"
    except ConnectionRefusedError:
        return False, "refused"
    except OSError as error:  # unreachable, reset, DNS: only the class leaves the observer
        return False, type(error).__name__


@dataclass
class Clock:
    monotonic_ns: Callable[[], int] = time.monotonic_ns
    wall: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


@dataclass
class Observer:
    plan: Plan
    clock: Clock = field(default_factory=Clock)
    probe: Callable[[str, int, float], tuple[bool, str | None]] = tcp_probe

    def run(self, samples_path: Path) -> None:
        plan, clock = self.plan, self.clock
        start_ns, start_wall = clock.monotonic_ns(), clock.wall()
        header = {
            "schemaVersion": SCHEMA_VERSION,
            "kind": KIND,
            "inventoryRevision": plan.inventory_revision,
            "observerHostAlias": plan.observer_alias,
            "cadenceSeconds": plan.cadence_seconds,
            "maxGapSeconds": plan.max_gap_seconds,
            "durationSeconds": plan.duration_seconds,
            "targets": [
                {
                    "alias": t.alias,
                    "measurementEligible": t.eligible,
                    "coLocatedWithControlPlane": t.colocated,
                }
                for t in plan.targets
            ],
            "startedAt": _utc(start_wall),
            "nonDisruptive": True,
            "faultInjection": False,
        }
        end_ns = start_ns + plan.duration_seconds * _NS
        with (
            samples_path.open("x", encoding="utf-8", newline="\n") as handle,
            ThreadPoolExecutor(max_workers=len(plan.targets)) as pool,
        ):

            def write(record: dict[str, Any]) -> None:
                handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

            write({"header": header})
            seq, tick = 0, 1
            while True:
                due = start_ns + tick * plan.cadence_seconds * _NS
                if due > end_ns:
                    break
                now = clock.monotonic_ns()
                if now < due:
                    clock.sleep((due - now) / _NS)
                    now = clock.monotonic_ns()
                # A tick due at or before the end is taken even if the sleep overshot; the end record then
                # carries the actual length, so an overshoot can lengthen the window but never hide a gap.
                wall = clock.wall()
                # Probes run in parallel so one slow target cannot stretch the tick beyond its timeout.
                results = pool.map(
                    lambda t: self.probe(t.host, t.port, plan.connect_timeout), plan.targets
                )
                probes = {
                    t.alias: {"ok": ok, "error": error}
                    for t, (ok, error) in zip(plan.targets, results)
                }
                seq += 1
                write(
                    {
                        "sample": {
                            "seq": seq,
                            "monoOffsetNs": now - start_ns,
                            "utc": _utc(wall),
                            "wallMinusMonoNs": round((wall - start_wall) * _NS) - (now - start_ns),
                            "probes": probes,
                        }
                    }
                )
                # Overslept ticks are not replayed: the next due tick is after "now", so a stall shows as a gap.
                tick = max(tick + 1, (now - start_ns) // (plan.cadence_seconds * _NS) + 1)
            now = clock.monotonic_ns()
            if now < end_ns:  # close the window at its planned length, not at the last sample
                clock.sleep((end_ns - now) / _NS)
                now = clock.monotonic_ns()
            write({"end": {"monoOffsetNs": now - start_ns, "utc": _utc(clock.wall())}})


def _read_samples(
    path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None, str]:
    raw = path.read_bytes()
    lines = raw.decode("utf-8").splitlines()
    if not lines:
        raise ObserverInputError("samples file is empty")
    records = [json.loads(line) for line in lines]
    if set(records[0]) != {"header"} or records[0]["header"].get("schemaVersion") != SCHEMA_VERSION:
        raise ObserverInputError("samples file does not start with an observer header")
    header, samples, end = records[0]["header"], [], None
    for record in records[1:]:
        if end is not None:
            raise ObserverInputError("records follow the end record")
        if set(record) == {"sample"}:
            samples.append(record["sample"])
        elif set(record) == {"end"}:
            end = record["end"]
        else:
            raise ObserverInputError("unknown record in samples file")
    return header, samples, end, hashlib.sha256(raw).hexdigest()


def summarize(path: Path) -> dict[str, Any]:
    """Recompute the public summary and receipt from a samples file."""

    header, samples, end, digest = _read_samples(path)
    aliases = [t["alias"] for t in header["targets"]]
    max_gap_ns = header["maxGapSeconds"] * _NS
    offsets = [s["monoOffsetNs"] for s in samples]
    if any(b <= a for a, b in zip(offsets, offsets[1:])) or (offsets and offsets[0] <= 0):
        raise ObserverInputError("monotonic offsets must strictly increase from the header")
    if [s["seq"] for s in samples] != list(range(1, len(samples) + 1)):
        raise ObserverInputError("sample sequence is not contiguous")
    complete = end is not None
    window_end = end["monoOffsetNs"] if complete else (offsets[-1] if offsets else 0)
    if offsets and window_end < offsets[-1]:
        raise ObserverInputError("end record precedes the last sample")
    edges = [0, *offsets, window_end]
    covered, gaps = 0, []
    for left, right in zip(edges, edges[1:]):
        if right - left <= max_gap_ns:
            covered += right - left
        else:
            gaps.append(
                {
                    "class": "TELEMETRY_GAP",
                    "startOffsetSeconds": round(left / _NS, 3),
                    "seconds": round((right - left) / _NS, 3),
                }
            )
    coverage_ppm = covered * 1_000_000 // window_end if window_end > 0 else 0
    per_target = {}
    for alias in aliases:
        rows = [s["probes"][alias] for s in samples]
        failures, longest, run_start = 0, 0, None
        for sample, row in zip(samples, rows):
            if not row["ok"]:
                failures += 1
                run_start = sample["monoOffsetNs"] if run_start is None else run_start
                longest = max(longest, sample["monoOffsetNs"] - run_start)
            else:
                run_start = None
        meta = next(t for t in header["targets"] if t["alias"] == alias)
        per_target[alias] = {
            "probes": len(rows),
            "reachable": len(rows) - failures,
            "unreachable": failures,
            "longestUnreachableSeconds": round(longest / _NS, 3),
            "measurementEligible": meta["measurementEligible"],
            "coLocatedWithControlPlane": meta["coLocatedWithControlPlane"],
        }
    divergence = max((abs(s["wallMinusMonoNs"]) for s in samples), default=0)
    summary = {
        "schemaVersion": SCHEMA_VERSION,
        "kind": KIND,
        "inventoryRevision": header["inventoryRevision"],
        "observerHostAlias": header["observerHostAlias"],
        "startedAt": header["startedAt"],
        "finishedAt": end["utc"] if complete else None,
        "complete": complete,
        "windowSeconds": round(window_end / _NS, 3),
        "cadenceSeconds": header["cadenceSeconds"],
        "maxGapSeconds": header["maxGapSeconds"],
        "sampleCount": len(samples),
        "coveredSeconds": round(covered / _NS, 3),
        "coveragePpm": coverage_ppm,
        "gaps": gaps,
        "maxWallMinusMonotonicMillis": round(divergence / 1_000_000, 3),
        "targets": per_target,
        "registeredNodeCount": len(aliases),
        "cpIndependentWorkerHostCount": sum(t["measurementEligible"] for t in header["targets"]),
        "cpColocatedNodeCount": sum(t["coLocatedWithControlPlane"] for t in header["targets"]),
        "samplesSha256": digest,
        "nonDisruptive": True,
        "faultInjection": False,
        "acceptanceClaim": False,
        "redacted": True,
    }
    if complete:
        summary["receipt"] = {
            "kind": KIND,
            "inventoryRevision": header["inventoryRevision"],
            "coveragePpm": coverage_ppm,
            "redacted": True,
        }
    return summary


def exit_code(summary: dict[str, Any]) -> int:
    if not summary["complete"]:
        return 3
    return 0 if summary["coveragePpm"] >= COVERAGE_THRESHOLD_PPM else 1


def _write_new(path: Path, payload: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, indent=1, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="observe for the window and write samples plus summary")
    run.add_argument(
        "--targets", type=Path, required=True, help="private targets JSON (never copied)"
    )
    run.add_argument("--out-dir", type=Path, required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--duration-seconds", type=int, default=DEFAULT_DURATION_SECONDS)
    run.add_argument("--cadence-seconds", type=int, default=DEFAULT_CADENCE_SECONDS)
    run.add_argument("--max-gap-seconds", type=int, default=DEFAULT_MAX_GAP_SECONDS)
    run.add_argument("--connect-timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT_SECONDS)
    check = sub.add_parser("summarize", help="recompute the summary from a samples file")
    check.add_argument("--samples", type=Path, required=True)
    check.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "summarize":
            summary = summarize(args.samples)
            if args.out:
                _write_new(args.out, summary)
        else:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args.label):
                raise ObserverInputError("label must be a safe file name")
            plan = load_plan(
                json.loads(args.targets.read_text(encoding="utf-8")),
                local_addresses=local_host_addresses(),
                cadence_seconds=args.cadence_seconds,
                max_gap_seconds=args.max_gap_seconds,
                connect_timeout=args.connect_timeout,
                duration_seconds=args.duration_seconds,
            )
            args.out_dir.mkdir(parents=True, exist_ok=True)
            samples = args.out_dir / f"{args.label}.samples.jsonl"
            summary_path = args.out_dir / f"{args.label}.summary.json"
            if samples.exists() or summary_path.exists():
                raise ObserverInputError("output paths must not already exist")
            Observer(plan).run(samples)
            summary = summarize(samples)
            _write_new(summary_path, summary)
    except (ObserverInputError, OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, ObserverInputError) else type(error).__name__
        print(f"observer refused: {message}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                key: summary[key]
                for key in ("complete", "windowSeconds", "coveragePpm", "sampleCount")
            }
        )
    )
    return exit_code(summary)


if __name__ == "__main__":
    raise SystemExit(main())
